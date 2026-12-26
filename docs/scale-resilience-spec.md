# Спека: масштабируемость, параллельность и устойчивость Voice Defence

**Статус:** черновик на реализацию (для кодеров `deepseek-flash`).  
**База:** ветка `fix/db-concurrency-resilience` (от `loadtest/70`).  
**Контекст:** [Отчёт о нагрузочном тесте 70 сессий](../loadtest-70-report.md).

## 1. Проблема и цель

Нагрузочный тест показал, что сервис не готов к одновременной работе десятков/сотен сессий:

1. WebSocket-обработчик удерживает SQLAlchemy-сессию через `await`, из-за чего при 30 одновременных подключениях исчерпывается пул соединений (`QueuePool size 5 overflow 10`), и новые сессии не создаются.
2. Синхронные вызовы PostgreSQL и работа с файлами выполняются прямо в event loop: event loop блокируется, растут задержки готовности/первого звука и `/healthz`.
3. Проверяющий worker — один последовательный процесс: очередь из завершённых сессий обрабатывается медленно.
4. Реестр активных сессий (`ACTIVE_SESSIONS`, `ACTIVE_LINKS`, `ACTIVE_STATES`) живёт только в памяти одного процесса — горизонтальное масштабирование невозможно.
5. При обрыве/падении процесса часть сессий может остаться в статусе `in_progress` навсегда, а оборванные сессии могут терять аудио/метрики.

**Цель.** Сделать сервис таким, чтобы:

- БД корректно обрабатывала высокую параллельность без исчерпания пула;
- event loop оставался отзывчивым при 70 и более одновременных сессиях;
- архитектура допускала горизонтальное масштабирование (несколько процессов/ВМ);
- сервис не падал и не терял записи оборванных сессий;
- проверяющий контур мог обрабатывать очередь параллельно.

## 2. Термины

| Термин | Определение |
|---|---|
| **Сессия** | Одна защита: строка `Session` в БД, `status ∈ {in_progress, completed, failed}`. |
| **Ссылка** | `Link` — персональный bearer-токен на пару «студент × пайплайн». |
| **Активная ссылка** | Ссылка, для которой открыт WebSocket и существует `Session.in_progress`. |
| **Coordinator** | Компонент, хранящий «какая ссылка активна в каком процессе/сокете» и разрешающий/закрывающий конфликтующие подключения. |
| **Reaper** | Фоновый/стартовый процесс, который финализирует зависшие `in_progress` сессии. |
| **Worker** | Процесс `app.verifier_worker`, обрабатывающий очередь проверяющих задач. |
| **Грейс-окно** | Время после обрыва сокета, в течение которого сессия остаётся доступной для продолжения. |

## 3. Принципы решения

1. **БД — источник правды.** Любая запись о состоянии сессии сначала фиксируется в БД; in-memory структуры — только кеш/ускорение.
2. **Не держим соединение через `await`.** Соединение пула берём на время одной синхронной операции, затем сразу возвращаем.
3. **Блокирующее — в threadpool.** Любой синхронный вызов БД/файлов/CPU из `async`-контекста оборачивается в `asyncio.to_thread` (или выделенный executor).
4. **Идемпотентность.** Финализация, планирование проверки и обработка задач должны быть безопасны при повторном вызове и при параллельных процессах.
5. **Границы по конфигурации.** Размеры пула, параллельность worker, грейс-окно и таймауты задаются через окружение/`Settings`.

## 4. Функциональные требования

### 4.1 Жизненный цикл DB-соединения

- **FR-DB1.** В `student_call_ws` не допускается открытая SQLAlchemy-сессия между `await`-точками (`receive_json`, `send_json`, `websocket.close`, любые `await`).
- **FR-DB2.** Каждая DB-операция выполняется короткоживущим `SessionLocal()` внутри вспомогательной функции; сессия гарантированно закрывается (`try/finally`).
- **FR-DB3.** Настройки пула задаются переменными окружения и полями `Settings`:
  - `DB_POOL_SIZE` (int, default `20`);
  - `DB_MAX_OVERFLOW` (int, default `30`);
  - `DB_POOL_TIMEOUT` (seconds, default `5`);
  - `DB_POOL_PRE_PING` (bool, default `true`).
- **FR-DB4.** `create_engine` использует эти настройки один раз при импорте `app.db`. Не создавать новый engine на каждый запрос.
- **FR-DB5.** `/healthz` и `/readyz` не должны блокироваться при исчерпании основного пула. Использовать отдельный быстрый check: отдельный engine с маленьким пулом/таймаутом или кеш последнего удачного пинга с TTL ≤ 5 с. Ответ `/healthz` при недоступности БД — `503` не дольше 1 с.

### 4.2 Разгрузка event loop

- **FR-EL1.** Добавить модуль `app/async_db.py` с функциями:
  - `async def db_run(fn, *args, **kwargs)`: исполняет `fn` в `asyncio.to_thread`, где `fn` сама открывает/закрывает `SessionLocal`;
  - `async def db_query(...)`, `async def db_commit(...)` — удобные обёртки для чтения и записи одной строки/списка.
- **FR-EL2.** В `student_ws.py` все операции, которые сейчас вызывают БД синхронно (`resolve_link`, `_build_session_config`, создание `Session`, `_add_student_turn`, `_start_agent_turn`, `_update_current_agent_text`, `_finish_agent_turn`, `_mark_barge_in`, `_accumulate_usage`, `_persist_user_audio`, `_persist_pause_metrics`, `_finalize_state`, `_finalize_stale_session`), должны вызываться только через `db_run`/`asyncio.to_thread`, а не напрямую в корутине.
- **FR-EL3.** Кодирование WAV (`_wav_bytes`) и запись в object store (`store.put`) для пользовательского аудио и аудио агента тоже исполняются в threadpool.
- **FR-EL4.** Запрещается использовать `SessionLocal()` без `with`/`try-finally` в `async`-коде.

### 4.3 Coordinator активных ссылок

- **FR-CO1.** Ввести абстракцию `SessionCoordinator` (модуль `app/session_coordinator.py`) с методами:
  - `acquire(link_id, session_id, ws_id) -> AcquireResult` (успех/конфликт/перехват);
  - `release(link_id, session_id)`;
  - `takeover(link_id, session_id)` — сигнализировать другим процессам закрыть старый сокет;
  - `active_session(link_id) -> str | None`.
- **FR-CO2.** Реализация `InProcessCoordinator` для одного процесса (по умолчанию) и `PostgresCoordinator` для нескольких процессов, выбираемая через `SESSION_COORDINATOR_BACKEND` (`in_process` | `postgres`).
- **FR-CO3.** `PostgresCoordinator` использует таблицу `active_links(link_id uuid PK, session_id uuid, ws_id uuid, updated_at)` с атомарным `INSERT ... ON CONFLICT (link_id) DO UPDATE` и `DELETE`, а также `LISTEN/NOTIFY` на канал `voice_link:<link_id>` для перехвата старого сокета в другом процессе.
- **FR-CO4.** Инвариант «одна активная сессия на ссылку» дополнительно гарантируется в БД частичным уникальным индексом: `CREATE UNIQUE INDEX ... ON sessions(link_id) WHERE status = 'in_progress'`. Миграция обязательна.
- **FR-CO5.** Убрать/изолировать модульные глобалы `ACTIVE_SESSIONS/ACTIVE_LINKS/ACTIVE_STATES` в `InProcessCoordinator`; код WebSocket не обращается к глобалам напрямую.

### 4.4 Устойчивость сессий и восстановление

- **FR-RS1.** При обрыве WebSocket частичный транскрипт, пользовательское аудио и паузы сохраняются до завершения/перехвата (уже частично реализовано). Сессия остаётся `in_progress` на `max_duration_s + grace`.
- **FR-RS2.** Ввести `Reaper` (модуль `app/recovery.py`):
  - при старте приложения и раз в `REAPER_INTERVAL_S` (default 60) находить `Session.in_progress`, у которых `started_at + max_duration_s + grace < now`;
  - финализировать их: `completed`, если есть студенческая реплика, иначе `failed` с `error='client_disconnected'`; освобождать ссылку; планировать проверку при `completed`.
- **FR-RS3.** При старте worker находить `Job.status='running'` с `locked_at` старше `JOB_LEASE_S` (default 600) и переводить в `pending` (если `attempts < JOB_MAX_ATTEMPTS`) или `failed`; это защищает от «зависших» задач после падения worker.
- **FR-RS4.** Graceful shutdown:
  - API: при `SIGTERM/SIGINT` перестать принимать новые WebSocket/HTTP, закрыть активные WebSocket (сработает штатный disconnect-путь), дождаться финализации (лимит `SHUTDOWN_TIMEOUT_S`, default 15), выйти.
  - Worker: при сигнале не брать новые задачи, дождаться текущих, выйти. `running`-задачи не переводить в `failed` при штатной остановке.
- **FR-RS5.** Повторное подключение по той же ссылке не создаёт новую сессию: переиспользуется существующая `in_progress`, клиент получает `history` и `session_created` с `resumed=true`.

### 4.5 Параллельность проверяющего worker

- **FR-WK1.** Worker забирает задачи атомарно: `SELECT ... WHERE status='pending' ORDER BY created_at LIMIT n FOR UPDATE SKIP LOCKED`.
- **FR-WK2.** `VERIFIER_CONCURRENCY` (default 2, min 1, max 16) — число одновременно обрабатываемых задач в одном процессе (через `ThreadPoolExecutor` или несколько процессов; допустимо `ThreadPoolExecutor`, т.к. вызов LLM I/O-bound).
- **FR-WK3.** Каждая задача обрабатывается ровно один раз; `process_job` остаётся идемпотентной и по `job.status`, и по существующему `Assessment`.
- **FR-WK4.** Retry/backoff уже реализован в `call_llm`; `JOB_MAX_ATTEMPTS` (default 3) ограничивает число попыток, после чего `status='failed'`, `last_error` заполнен.
- **FR-WK5.** `schedule_verification` идемпотентна и потокобезопасна. Ввести поле `Job.job_key` (или эквивалент) с уникальным индексом, чтобы `INSERT` с `ON CONFLICT DO NOTHING` не создавал дубли при параллельном вызове.

### 4.6 Обработка ошибок провайдера

- **FR-PV1.** Ошибка подключения/сбоя провайдера финализирует сессию в `failed` с `error='provider_error'`, не теряя уже записанные реплики/аудио.
- **FR-PV2.** Повторное подключение к провайдеру (текущая логика `retry_used`) сохраняется, но не более одного ретрая на сессию.
- **FR-PV3.** При исчерпании квоты провайдера (`provider_error`/HTTP 429) сервис возвращает клиенту ошибку и освобождает ссылку; задача проверки не планируется для `failed`.

## 5. Инварианты (проверяемые требования)

Формат: `ID` — утверждение; ниже указан способ проверки.

| ID | Инвариант | Проверка |
|---|---|---|
| **I1** | В `async`-обработчике нет открытой SQLAlchemy-сессии, удерживаемой через `await`. | Юнит: monkeypatch `SessionLocal` и `websocket.receive_json`, проверяем, что при ожидании `receive_json` нет незакрытых сессий; интеграционно при 70 подключениях `pg_stat_activity` не содержит долгих `idle in transaction`. |
| **I2** | Пул использует `DB_POOL_SIZE`/`DB_MAX_OVERFLOW` из окружения. | Юнит: поднять engine с `DB_POOL_SIZE=7, DB_MAX_OVERFLOW=3`, проверить `engine.pool.size()/overflow()`. |
| **I3** | `/healthz` возвращается ≤ 1 с при исчерпании пула. | Тест: исчерпать пул открытыми соединениями, вызвать `/healthz`, измерить задержку и статус. |
| **I4** | На одну ссылку существует не более одной `in_progress` сессии. | Миграция/юнит: два конкурентных вызова создания сессии для одной ссылки → вторая получает существующую, в БД одна строка; частичный уникальный индекс. |
| **I5** | Перехват закрывает старый сокет. | Юнит/интеграция: два WebSocket к одной ссылке; второй получает `resumed=true`, первый получает close code `4009`, не создаётся вторая сессия. |
| **I6** | Reaper финализирует зависшие сессии. | Юнит: создать `in_progress` с `started_at` в прошлом за грейс; вызвать reaper; статус изменился, ссылка освобождена, проверка запланирована только при наличии реплик. |
| **I7** | Worker обрабатывает каждую задачу ровно один раз. | Юнит: N задач, M конкурентных потоков → `jobs.done == N`, `assessments == N`, нет дублей/ошибок `assessment_finalized`. |
| **I8** | Зависшая `running`-задача переоткрывается после рестарта. | Юнит: задача `running` со старым `locked_at`; запустить recovery → статус `pending`/`failed` по attempts; повторная обработка не дублирует. |
| **I9** | Обрыв сокета сохраняет частичные данные. | Юнит/интеграция: отправить аудио, оборвать без `finish`; в БД `user_audio_storage_key`, `user_audio_duration_s`, реплики; статус остаётся `in_progress` до грейса. |
| **I10** | Повторное подключение продолжает ту же сессию. | Юнит/интеграция: reconnect → тот же `session.id`, история реплик передана, новая сессия не создана. |
| **I11** | Блокирующие DB-операции не выполняются синхронно в event loop. | Статическая проверка + юнит: monkeypatch `asyncio.to_thread`/`run_in_executor`, убедиться, что обращения к БД из корутин идут через него. |
| **I12** | Graceful shutdown не оставляет зависших `running` задач. | Юнит: послать SIGTERM, worker/API выходят, `jobs.running` не остаётся (или переоткрываются на старте). |
| **I13** | `schedule_verification` идемпотентна. | Юнит: вызвать дважды/параллельно → одна `pending` задача на сессию. |

## 6. Приёмочные (performance) критерии

Прогоны выполняются на изолированной тестовой БД и mock-голосе (см. [скрипт](../scripts/loadtest_ws.py)). Критерии действуют для конфигурации целевой ВМ, не для локальной Windows.

| ID | Критерий | Порог |
|---|---|---|
| **P1** | 70 mock-сессий, 10 с | `ready p95 ≤ 2,0 с`; `first audio p95 ≤ 3,0 с`; `health p95 ≤ 1,0 с`; 0 таймаутов; 70/70 завершены событием `finished` ≤ 5 с после `finish`. |
| **P2** | 70 mock-сессий, 30 с | как P1; средняя длительность серверной сессии ≤ 35 с; RSS растёт < 15% за прогон. |
| **P3** | 100 mock-сессий, 10 с | без падения; все подключения созданы; нет `TimeoutError` пула; health не зависает. |

P3 — smoke на масштабируемость выше 70. Полноценные сотни сессий проверяются на целевой ВМ.

## 7. Файлы и ожидаемые изменения

| Файл | Изменение |
|---|---|
| `app/config.py` | Добавить `db_pool_size`, `db_max_overflow`, `db_pool_timeout`, `db_pool_pre_ping`, `session_coordinator_backend`, `reaper_interval_s`, `job_lease_s`, `job_max_attempts`, `verifier_concurrency`, `shutdown_timeout_s`, `grace_seconds`. |
| `app/db.py` | Создавать engine с параметрами пула из `Settings`; отдельный health-engine; экспорт `run_db`/executor-helper (или в `app/async_db.py`). |
| `app/async_db.py` (новый) | `db_run`, `db_query_one`, `db_commit` через `asyncio.to_thread`. |
| `app/session_coordinator.py` (новый) | `SessionCoordinator`, `InProcessCoordinator`, `PostgresCoordinator`, `AcquireResult`. |
| `app/routers/student_ws.py` | Убрать длинноживущую сессию; перевести DB/файловые операции на `async_db`/threadpool; использовать coordinator; подключить reaper. |
| `app/factory.py` | Инициализировать coordinator и reaper из `Settings`, закрывать их на shutdown; graceful shutdown через lifespan. |
| `app/verifier_worker.py` | Параллельная обработка (`ThreadPoolExecutor`), `FOR UPDATE SKIP LOCKED`, recovery `running`-задач, graceful shutdown. |
| `app/verification.py` | Идемпотентная `schedule_verification` через уникальный `job_key`/`ON CONFLICT`. |
| `app/models.py` | `Job.job_key` (или аналог), при необходимости `active_links` модель. |
| `app/recovery.py` (новый) | Reaper для сессий; helper recovery для `running`-задач. |
| `alembic/versions/xxxx_*.py` (новая) | Частичный уникальный индекс `sessions(link_id) WHERE status='in_progress'`; `jobs.job_key` unique; таблица `active_links` для PostgresCoordinator. |
| `tests/*` | Юниты/интеграции для I1–I13 и P1–P3. |

## 8. Требования к тестерам

1. Прогнать существующий набор `pytest -q` (ожидаемо 133 passed) на изолированной БД.
2. Добавить/выполнить тесты для каждого инварианта I1–I13; фиксировать PASS/FAIL и логи.
3. Запустить `scripts/loadtest_ws.py` для P1, P2, P3 (mock, тестовая БД) и зафиксировать метрики.
4. Проверить миграцию `alembic upgrade head` на чистой БД и idempotentность.
5. Проверить `docker compose config` и что образы/команды запускаются (при наличии Docker).
6. Отчёт оформить в `docs/test-reports/scale-resilience-<date>.md` с таблицей инвариант → статус → доказательство.

## 9. Definition of Done

- Все требования FR-* реализованы.
- Все инварианты I1–I13 имеют тесты и проходят.
- P1/P2 проходят; P3 не падает.
- Существующие 133 теста проходят.
- Миграция применяется и идемпотентна.
- Нет синхронных DB-вызовов в корутинах (I11).
- Graceful shutdown и recovery проверены (I6, I8, I12).
- Ветка `fix/db-concurrency-resilience` отдельным коммитом; `main` не меняется.

## 10. Не входит в эту спеку

- Реальный провайдер (Yandex/Qwen) и его квоты — решается на стороне инфраструктуры/аккаунта.
- UI/админка.
- Прокси/балансировщик за пределами приложения.
- Полноценная замена синхронного SQLAlchemy на async ORM (это отдельная, более крупная задача); здесь — разгрузка event loop через threadpool.
