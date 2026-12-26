# Отчёт тестера: инварианты I1–I13 (масштабируемость и устойчивость)

- **Дата:** 2026-12-26 (Europe/Moscow)
- **Ветка:** `fix/db-concurrency-resilience`
- **Коммит:** `f3ef360937538b6f2bc03442b8af9eb8abcb84b167affab8164901ba2c946ddd` — «Реализация масштабируемости и устойчивости по спеке»
- **Worktree:** `C:\Users\Ivano\Desktop\voice-defence-fix`
- **Спека:** [docs/scale-resilience-spec.md](../scale-resilience-spec.md), §5 (I1–I13)
- **Роль:** tester-субагент (`tester-1-invariants`). App-код не менялся: добавлены только `tests/test_scale_invariants.py`, этот отчёт и логи в `docs/test-reports/logs/`. `git add`/`commit`/`push` не выполнялись.

## 1. Окружение

| Компонент | Значение |
|---|---|
| ОС | Windows (PowerShell 5.1.26100.9818), хост тот же, что у остальных тестеров |
| Python | 3.13.3, venv `C:\Users\Ivano\Desktop\voice-defence\.venv\Scripts\python.exe` |
| pytest | 9.2.0, pluggy 1.7.0; плагины anyio 4.16.0, asyncio 1.5.0 (mode strict) |
| PostgreSQL | 16.15 (Debian 16.15-1.pgdg13+2), контейнер `vd-postgres`, `localhost:55432` |
| Тестовая БД | `voice_defense_test_t1` (owner `vd`), создана через `DROP DATABASE IF EXISTS ... WITH (FORCE)` + `CREATE DATABASE`; другие БД не трогались |
| Объекты | `OBJECT_STORE_BACKEND=local`, `LOCAL_OBJECT_STORE_PATH=data/test_t1_objects` (gitignored `data/`) |
| Миграции | `python -m alembic upgrade head` → exit 0; `alembic current` → `0004_db_scale_resilience (head)`; повторный `upgrade head` → exit 0 (no-op) |

Переменные окружения, заданные процессу pytest (не файлом в worktree):

```text
DATABASE_URL=postgresql+psycopg://vd:vd@localhost:55432/voice_defense_test_t1
OBJECT_STORE_BACKEND=local
LOCAL_OBJECT_STORE_PATH=data/test_t1_objects
SESSION_COORDINATOR_BACKEND=in_process
DEMO_MODE=false
DEMO_VOICE=false
DEMO_VERIFIER=false
JWT_SECRET=test-secret
ADMIN_EMAIL=admin@example.com
ADMIN_PASSWORD=admin-pass
S3_ENDPOINT=http://localhost:59000
S3_ACCESS_KEY=minioadmin
S3_SECRET_KEY=minioadmin
S3_BUCKET=voice-defense
RATE_LIMIT_ENABLED=false
COST_RATES={}
LLM_PROVIDERS={"test": {"base_url": "http://localhost:9999/v1", "api_key": "test-key", "default_model": "test-model"}}
```

Для `SessionCoordinator` бэкенд `postgres` проверялся параметризованным тестом: `Settings.model_copy(update={"session_coordinator_backend": "postgres"})` → `build_coordinator` → `PostgresCoordinator`; бэкенд `in_process` — штатный. Оба реально исполнялись (см. I5).

## 2. Таблица инвариантов

| ID | Тест(ы) в `tests/test_scale_invariants.py` | Результат | Доказательство |
|---|---|---|---|
| **I1** | `test_i1_no_session_held_across_await` | **PASS** | Патчен `student_ws.SessionLocal` (подсчёт живых `Session` через subclass с `close()`), патчен `StarletteWebSocket.receive_json`: на каждом `await receive_json` `live == 0` и `engine.pool.checkedout() == 0`; трекер видел ≥3 созданных и закрытых сессий; после `finish` живых 0, пул 0. |
| **I2** | `test_i2_pool_settings_from_env` | **PASS** | Subprocess с `DB_POOL_SIZE=7, DB_MAX_OVERFLOW=3, DB_POOL_TIMEOUT=2, DB_POOL_PRE_PING=true`: `QueuePool`, `size()==7`, `_max_overflow==3`, после 8 одновременных `engine.connect()` → `checkedout()==8`, `overflow()==1`, `_timeout==2`, `_pre_ping is True`. |
| **I3** | `test_i3_health_fast_when_main_pool_exhausted` | **PASS** | Основной пул 20+30=50 занят целиком (`checkedout()==50`, `overflow()==30`); `check_db_fast()` → `True` за 0.0195 / 0.0027 / 0.0023 с; `GET /healthz` (TestClient) → `200 {"status":"ok","db":true,"object_store":true}` за 0.1071 / 0.0117 / 0.0145 с; всё ≤ 1 с; после освобождения `checkedout()==0`. Полные замеры — `logs/i3-measurements.txt`. |
| **I4** | `test_i4_one_in_progress_session_per_link` | **PASS** | Два потока за барьером одновременно вызывают `student_ws._prepare_call_sync`: одинаковый `session_id`, флаги `resumed` = `[False, True]`, в БД одна строка `sessions` (in_progress). Вставка второй `in_progress`-строки для той же ссылки → `IntegrityError`. В `pg_indexes` есть `uq_sessions_one_in_progress_per_link`: `CREATE UNIQUE INDEX ... WHERE ... status = 'in_progress'`. |
| **I5** | `test_i5_takeover_closes_old_socket[in_process]`, `test_i5_takeover_closes_old_socket[postgres]` | **PASS** (оба бэкенда) | Второй WebSocket к той же ссылке получает `{"type":"session_created","session_id":<тот же>,"resumed":true}`; первому `ws1.receive_json()` бросает `WebSocketDisconnect` с `code == 4009`; в БД одна строка `sessions` (тот же id), статус `completed` после `finish` второго. Типы координаторов проверены: `InProcessCoordinator` и `PostgresCoordinator` соответственно. |
| **I6** | `test_i6_reaper_finalizes_stale_sessions` | **PASS** | `finalize_stale_sessions(now=..., grace_seconds=60)`: сессия с истёкшим `started_at + max_duration_s + grace` и студенческой репликой → `completed`, `error is None`, `ended_at` заполнен, ссылка `completed`, создана одна `Job` `pending` с `job_key="verifier:<id>"`. Сессия без реплик → `failed`, `error="client_disconnected"`, ссылка `opened`, задачи нет. Свежая сессия осталась `in_progress`. Строки `active_links` для обеих зависших сессий удалены. Повторный проход: статусы те же, дублей задач нет. |
| **I7** | `test_i7_worker_processes_each_job_exactly_once` | **PASS** | 6 pending-задач (по одной на сессию), 4 конкурирующих потока `run_pending_jobs(limit=6, concurrency=1, llm_call=...)`: у каждой из 6 задач `status=="done"`, `attempts==1`, `last_error is None`; по каждому `session_id` ровно один `Assessment` (`draft`); счётчик вызовов LLM по каждому `session_id` == 1; `assessment_finalized` в ошибках нет; по одной `Job` на `session_id`. |
| **I8** | `test_i8_stale_running_job_recovered` | **PASS** | `recover_stale_jobs(now=..., lease_s=600, max_attempts=3)`: `running` c `locked_at` −3600 c и `attempts=1` → `pending`, `locked_at is None`; `attempts=3` → `failed`, `last_error=="lease_expired"`; свежий `locked_at=now` остался `running`. Затем `process_job(job, demo_mode=True)` → `done`, `attempts==2`, ровно один `Assessment`; повторный `process_job` — no-op (статус/attempts/число Assessment не изменились), `Job` по-прежнему одна. |
| **I9** | `test_i9_disconnect_preserves_partial_data` | **PASS** | WebSocket: `start`, аудио-PCM, текст, затем выход из контекста без `finish`. После обрыва в БД: `session.user_audio_storage_key == "audio/sessions/<id>/user.wav"`, `user_audio_duration_s > 0`, студенческая реплика «частичный ответ», `status=="in_progress"`, `ended_at is None`; объект в `store.exists(key)`; verifier-задачи нет. Вызов reaper с текущим `now` сессию не трогает (грейс впереди). |
| **I10** | `test_i10_reconnect_continues_same_session` | **PASS** | После обрыва reconnect: `session_created` с тем же `session_id` и `resumed is True`; приходит `history` с репликой «первая реплика»; `finish` → `completed`. В БД по ссылке ровно одна `Session` с тем же id; студенческая реплика одна. |
| **I11** | `test_i11_static_no_sync_db_calls_in_async_handlers`, `test_i11_db_calls_run_in_threadpool` | **PASS** | **Статика (AST + tokenize):** все вызовы `SessionLocal(...)` в `app/routers/student_ws.py` находятся внутри синхронных `def` (11 функций; число токенов `SessionLocal(` == числу AST-вызовов); в `async def` нет прямых вызовов sync DB-хелперов вне `db_run` / `asyncio.to_thread` / `run_in_executor`; нет `db.query/db.execute/db.commit/...` в async-функциях. **Юнит:** в отдельном потоке-event loop `CallState` прогоняет `_persist_user_audio`, `_persist_pause_metrics`, `_add_student_turn`, `_start_agent_turn`, `_finalize_state`; guard на `SessionLocal` падает, если его вызвать в потоке loop → нарушений 0; перехваченный `asyncio.to_thread` зафиксировал ≥5 вызовов, среди них `_persist_user_audio_sync`, `_add_student_turn_sync`, `_finalize_state_sync`; `store.put` выполнялся только в worker-потоке (не в loop); в БД `completed`, аудио-ключ/длительность, реплики, 1 задача. |
| **I12** | `test_i12_api_graceful_shutdown_closes_sockets`, `test_i12_worker_graceful_shutdown_does_not_leave_running` | **PASS** | **API:** выход из `app.router.lifespan_context(app)` → `app.state.shutting_down is True`, фейковый активный сокет закрыт с `code=1012`, после симуляции disconnect-пути `active_socket_count()==0`, `reaper._task is None`. **Worker:** `_install_signal_handlers(stop_event)` ставит реальный обработчик; прямой вызов обработчика с `SIGTERM` выставляет `stop_event`; при заранее выставленном событии `run_pending_jobs(...)` вернул 0, обе задачи остались `pending`; при событии, выставленном во время обработки, `processed==1`: первая задача `done` (`attempts==1`), вторая осталась `pending` (`attempts==0`), `Job.status=="running"` среди них нет. |
| **I13** | `test_i13_schedule_verification_idempotent` | **PASS** | Последовательно: первый `schedule_verification` → `True`, второй → `False`; одна `pending`-задача с `job_key="verifier:<id>"`. Параллельно: 8 потоков за барьером на новой сессии → ровно один `True`, ровно одна `Job` `pending`. После перевода задачи в `failed` повторный вызов → `True`, та же строка `Job.id` стала `pending`, `attempts==0`, `last_error is None`, дубля нет. |

## 3. Результаты pytest

### 3.1 Существующий набор ДО добавления нового файла

Команда (cwd = worktree, env — см. §1):

```text
python -m pytest -q
...
133 passed, 421 warnings in 117.59s (0:01:57)
```

Упавших/ошибок нет. Полный лог: [logs/pytest-existing-before-new-tests.txt](logs/pytest-existing-before-new-tests.txt).

### 3.2 Новый файл отдельно (`-v`)

```text
collected 16 items

tests/test_scale_invariants.py::test_i1_no_session_held_across_await PASSED [  6%]
tests/test_scale_invariants.py::test_i2_pool_settings_from_env PASSED    [ 12%]
tests/test_scale_invariants.py::test_i3_health_fast_when_main_pool_exhausted PASSED [ 18%]
tests/test_scale_invariants.py::test_i4_one_in_progress_session_per_link PASSED [ 25%]
tests/test_scale_invariants.py::test_i5_takeover_closes_old_socket[in_process] PASSED [ 31%]
tests/test_scale_invariants.py::test_i5_takeover_closes_old_socket[postgres] PASSED [ 37%]
tests/test_scale_invariants.py::test_i6_reaper_finalizes_stale_sessions PASSED [ 43%]
tests/test_scale_invariants.py::test_i7_worker_processes_each_job_exactly_once PASSED [ 50%]
tests/test_scale_invariants.py::test_i8_stale_running_job_recovered PASSED [ 56%]
tests/test_scale_invariants.py::test_i9_disconnect_preserves_partial_data PASSED [ 62%]
tests/test_scale_invariants.py::test_i10_reconnect_continues_same_session PASSED [ 68%]
tests/test_scale_invariants.py::test_i11_static_no_sync_db_calls_in_async_handlers PASSED [ 75%]
tests/test_scale_invariants.py::test_i11_db_calls_run_in_threadpool PASSED [ 81%]
tests/test_scale_invariants.py::test_i12_api_graceful_shutdown_closes_sockets PASSED [ 87%]
tests/test_scale_invariants.py::test_i12_worker_graceful_shutdown_does_not_leave_running PASSED [ 93%]
tests/test_scale_invariants.py::test_i13_schedule_verification_idempotent PASSED [100%]

====================== 16 passed, 67 warnings in 14.47s =======================
```

Полный лог: [logs/pytest-invariants-verbose.txt](logs/pytest-invariants-verbose.txt).

### 3.3 Совместный прогон на чистой БД (существующие + новые)

БД пересоздана (`DROP`/`CREATE`), `alembic upgrade head` выполнен дважды подряд (exit 0 оба раза), затем:

```text
python -m pytest -q
...
149 passed, 487 warnings in 101.52s (0:01:41)
```

149 = 133 существующих + 16 новых. Упавших/ошибок нет. Полный лог: [logs/pytest-full.txt](logs/pytest-full.txt).
Логи alembic: [logs/alembic-upgrade-1.txt](logs/alembic-upgrade-1.txt), [logs/alembic-upgrade-2.txt](logs/alembic-upgrade-2.txt) (оба пустые, exit 0).

### 3.4 I3 — замеры под исчерпанным пулом (отдельный прогон)

| Вызов | Результат | Задержка |
|---|---|---|
| `check_db_fast()` #1 | `True` | 0.0195 с |
| `check_db_fast()` #2 | `True` | 0.0027 с |
| `check_db_fast()` #3 | `True` | 0.0023 с |
| `GET /healthz` #1 | `200`, `{"status":"ok","db":true,"object_store":true}` | 0.1071 с |
| `GET /healthz` #2 | `200` | 0.0117 с |
| `GET /healthz` #3 | `200` | 0.0145 с |

До/во время: `pool size=20 max_overflow=30 capacity=50`, `checkedout=50 overflow=30`; после освобождения `checkedout=0`. Полный вывод: [logs/i3-measurements.txt](logs/i3-measurements.txt).

## 4. Список проблем

**Блокирующих проблем (FAIL инвариантов, падений pytest, ошибок миграции) не обнаружено.** Все I1–I13 — PASS; 133/133 существовавших + 16/16 новых тестов зелёные.

Ограничения покрытия и замечания (не FAIL):

1. **I1:** проверка юнит-уровня (0 живых `SessionLocal` и `checkedout()==0` на каждом `await receive_json`). Нагрузочная интеграция «70 подключений → в `pg_stat_activity` нет долгих `idle in transaction`» в этом отчёте не выполнялась — это зона load-теста P1–P3 (другой отчёт).
2. **I3:** ≤ 1 с доказано при исчерпанном основном пуле и живом PostgreSQL + `InMemoryObjectStore`. Сценарий реальной недоступности БД (connect timeout) и health реального MinIO не измерялись; `/healthz` также вызывает `object_store.health()` синхронно, это вне FR-DB5.
3. **I5 / PostgresCoordinator:** проверены два WebSocket-подключения на одном хосте с реальным PostgreSQL (`active_links`, `LISTEN/NOTIFY`, отдельный listener-поток). Реальная доставка takeover между двумя разными процессами ОС не запускалась (в тесте два portal-цикла в одном процессе).
4. **I12:** на Windows реальная доставка `SIGTERM` отдельному процессу worker/API не выполнялась. Проверены: установка обработчика `_install_signal_handlers` + прямой вызов обработчика с `SIGTERM`, поведение `run_pending_jobs` с `stop_event` (до захвата и во время обработки), а также выход из lifespan API. Бесконечный `verifier_worker.main()` end-to-end не стартовал.
5. **I7:** в общем тестовом прогоне воркер мог обрабатывать и pending-задачи, оставшиеся от предыдущих тестов; утверждения относятся только к 6 новым сессиям теста (для них — ровно один вызов LLM, один `Assessment`, `attempts==1`). Это не влияет на вывод «каждая задача ровно один раз».
6. **Предупреждения (не ошибки, не связаны с изменениями):** 421 warning до / 487 после — `StarletteDeprecationWarning` (httpx вместо httpx2), `InsecureKeyLengthWarning` из-за короткого тестового `JWT_SECRET`, `PytestDeprecationWarning` про `asyncio_default_fixture_loop_scope`, `DeprecationWarning` alembic про `path_separator`.
7. **Наблюдение по спеке (вне инвариантов):** в `app/async_db.py` хелперы называются `db_query_one`/`db_query_all`, тогда как §4 FR-EL1 упоминает `db_query(...)`. На инварианты I1–I13 не влияет; app-код тестер не менял.
8. **Порядок полного прогона:** `tests/test_migration.py::test_migration_creates_all_tables` сносит и заново поднимает схему; новый файл идёт после него по алфавиту и на чистой БД после миграций проходит. При изолированном запуске `tests/test_scale_invariants.py` после миграций — 16 passed (см. §3.2).

## 5. Файлы, добавленные тестером

- `tests/test_scale_invariants.py` — 16 тестов на I1–I13 (только тесты, app-код не тронут).
- `docs/test-reports/invariants.md` — этот отчёт.
- `docs/test-reports/logs/pytest-existing-before-new-tests.txt`, `logs/pytest-invariants-verbose.txt`, `logs/pytest-full.txt`, `logs/i3-measurements.txt`, `logs/alembic-upgrade-1.txt`, `logs/alembic-upgrade-2.txt` — логи прогонов.

`git status --short` (после работы): только `?? tests/test_scale_invariants.py` и `?? docs/test-reports/` (там же лежат отчёты других тестеров — их не трогал). Коммиты не создавались.
