# Отчёт о миграциях и статических проверках (tester-3-static)

- **Дата:** 2026-12-26 (Europe/Moscow)
- **Ветка:** `fix/db-concurrency-resilience`
- **Коммит:** `f3ef360` — «Реализация масштабируемости и устойчивости по спеке»
  (`f3ef360937538b6f2bc03442b8af9eb8abcb84b167affab8164901ba2c946ddd`)
- **Worktree:** `C:\Users\Ivano\Desktop\voice-defence-fix`
- **Спека:** `docs/scale-resilience-spec.md`
- **Область:** только миграции, статика и запуск проверок из задания. Полный `pytest`, запуск API и нагрузочные прогоны **не выполнялись** (задание других тестеров).

## Окружение

| Компонент | Значение |
|---|---|
| ОС | Windows 11 Home, build 10.0.26200 |
| Python | 3.13.3, venv `C:\Users\Ivano\Desktop\voice-defence\.venv\Scripts\python.exe` |
| PostgreSQL | 16.15 (Debian 16.15-1.pgdg13+2), Docker-контейнер `vd-postgres`, `localhost:55432` |
| Тестовая БД | `voice_defense_test_t3` (owner `vd`); предварительно `DROP DATABASE IF EXISTS ... WITH (FORCE)` + `CREATE DATABASE`, exit 0 |
| Docker / Compose | Docker 29.9.2, Docker Compose v5.6.1 |
| `.env` в worktree | отсутствует (`Test-Path .env` → False); переменные задавались процессу явно |

Переменные окружения для `alembic` (на процесс; файлы worktree не менялись):

```text
DATABASE_URL=postgresql+psycopg://vd:vd@localhost:55432/voice_defense_test_t3
OBJECT_STORE_BACKEND=local
LOCAL_OBJECT_STORE_PATH=data/test_t3_objects
JWT_SECRET=test
ADMIN_EMAIL=a@b.c
ADMIN_PASSWORD=x
S3_ENDPOINT=http://localhost:59000
S3_ACCESS_KEY=x
S3_SECRET_KEY=x
S3_BUCKET=b
LLM_PROVIDERS={"deepseek":{"base_url":"http://localhost/v1","api_key":"k","default_model":"m"}}
COST_RATES={}
```

## Итог

| № | Проверка | Статус | Кратко |
|---|---|---|---|
| 1 | `python -m py_compile` для `app/**` и `alembic/versions/*.py` | **PASS** | 45 файлов, exit 0, ошибок 0 |
| 2 | `git diff --check` | **PASS** | exit 0, вывода нет; worktree чист |
| 3 | Миграции на чистой БД: upgrade → check → downgrade → upgrade → check; схема; поведение partial index | **PASS** | все exit 0, `alembic check` clean, индекс работает |
| 4 | `docker compose config` в worktree | **FAIL** | exit 1: нет локального `.env`; на временной копии с `.env.example` → `.env` exit 0 (синтаксис валиден) |
| 5 | I11: нет прямых `SessionLocal()` в `async def` в `student_ws.py` | **PASS** | AST: 11 вызовов, все в sync-хелперах; в async — 0 |
| 6 | `check_db_fast` для `/healthz` и `/readyz` в `factory.py` | **PASS** | строки 229 и 240 |

**Главная проблема:** в worktree нет `.env` (он в `.gitignore`), поэтому буквальный запуск `docker compose config` завершается ошибкой. Это проблема локального окружения, не синтаксиса compose: с плейсхолдерами из `.env.example` конфиг проходит. Код, миграции и инвариант I11 в проверенном объёме замечаний не дали.

## 1. `py_compile` — PASS

Команда (для каждого файла отдельно):

```powershell
& $py -m py_compile <file>
```

Результат:

- `app/**/*.py` (без `__pycache__`): **41** файл;
- `alembic/versions/*.py`: **4** файла;
- всего **45** файлов; `FAILED_COUNT=0`, итоговый `PY_COMPILE_EXIT=0`;
- stdout/stderr пустые (успешный `py_compile` ничего не печатает).

## 2. `git diff --check` — PASS

```text
$ git diff --check
(нет вывода)
GIT_DIFF_CHECK_EXIT=0

$ git diff --check HEAD~1 HEAD
(нет вывода)
GIT_DIFF_CHECK_HEAD_EXIT=0

$ git show --check --oneline HEAD
f3ef360 Реализация масштабируемости и устойчивости по спеке
GIT_SHOW_CHECK_EXIT=0

$ git status --porcelain
(пусто)
```

Дополнительно проверены whitespace-ошибки в самом коммите `f3ef360` (diff `HEAD~1..HEAD`) — чисто. На момент проверок worktree был чист, кроме создаваемого этим отчётом файла.

## 3. Миграции на чистой БД `voice_defense_test_t3` — PASS

### 3.1. Прогон Alembic

| Шаг | Команда | Exit | Результат |
|---|---|---|---|
| 1 | `alembic upgrade head` | 0 | пустой вывод |
| 2 | `alembic current` | 0 | `0004_db_scale_resilience (head)` |
| 3 | `alembic check` | 0 | `No new upgrade operations detected.` |
| 4 | `alembic downgrade 0003_student_texts` | 0 | пустой вывод |
| 5 | `alembic current` | 0 | `0003_student_texts` |
| 6 | `alembic upgrade head` | 0 | пустой вывод |
| 7 | `alembic current` | 0 | `0004_db_scale_resilience (head)` |
| 8 | `alembic check` | 0 | `No new upgrade operations detected.` |

`alembic history`:

```text
0003_student_texts -> 0004_db_scale_resilience (head), db scale resilience: job_key, active_links and one in-progress session per link
0002_timing_pauses -> 0003_student_texts, editable student texts per pipeline
0001_initial -> 0002_timing_pauses, timing and pause metrics
<base> -> 0001_initial, initial schema
```

После повторного `upgrade head`: `alembic_version.version_num = 0004_db_scale_resilience`.

### 3.2. Схема после финального `upgrade head` (psql)

Индексы (`pg_indexes`):

```text
active_links | active_links_pkey                    | CREATE UNIQUE INDEX active_links_pkey ON public.active_links USING btree (link_id)
jobs         | ix_jobs_status                      | CREATE INDEX ix_jobs_status ON public.jobs USING btree (status)
jobs         | jobs_pkey                           | CREATE UNIQUE INDEX jobs_pkey ON public.jobs USING btree (id)
jobs         | uq_jobs_job_key                     | CREATE UNIQUE INDEX uq_jobs_job_key ON public.jobs USING btree (job_key)
sessions     | ix_sessions_link_id                 | CREATE INDEX ix_sessions_link_id ON public.sessions USING btree (link_id)
sessions     | ix_sessions_pipeline_id             | CREATE INDEX ix_sessions_pipeline_id ON public.sessions USING btree (pipeline_id)
sessions     | sessions_pkey                       | CREATE UNIQUE INDEX sessions_pkey ON public.sessions USING btree (id)
sessions     | uq_sessions_one_in_progress_per_link| CREATE UNIQUE INDEX uq_sessions_one_in_progress_per_link ON public.sessions USING btree (link_id) WHERE ((status)::text = 'in_progress'::text)
```

Требуемое присутствует:

- partial unique index **`uq_sessions_one_in_progress_per_link`** на `sessions(link_id) WHERE status = 'in_progress'` — **PASS**;
- unique index **`uq_jobs_job_key`** на `jobs(job_key)` — **PASS** (это индекс, не unique-constraint);
- таблица **`active_links`** — **PASS**:

  | Колонка | Тип | NULL | Ограничение |
  |---|---|---|---|
  | `link_id` | `uuid` | NO | PK (`active_links_pkey`) |
  | `session_id` | `uuid` | NO | — |
  | `ws_id` | `uuid` | NO | — |
  | `updated_at` | `timestamp with time zone` | NO | — |

- дублирующий auto-constraint **`jobs_job_key_key` отсутствует** — **PASS**:
  - `SELECT count(*) FROM pg_constraint WHERE conrelid='jobs'::regclass AND conname='jobs_job_key_key'` → `0`;
  - `SELECT ... FROM pg_constraint WHERE conrelid='jobs'::regclass AND pg_get_constraintdef(oid) ILIKE '%job_key%'` → `0 rows`;
  - у `jobs` только `jobs_pkey` (PK) и FK-ограничения у `sessions`/`active_links`, без второго уникального ограничения на `job_key`.

### 3.3. Поведение partial unique index — PASS

Проверка выполнена одноразовым скриптом вне worktree (SQLAlchemy ORM + PostgreSQL, внешняя транзакция с SAVEPOINT, в конце `ROLLBACK`; тестовые фикстуры в БД не остались). В рамках одной транзакции:

1. вставлена первая сессия `in_progress` для ссылки;
2. вставка второй `in_progress` для **той же** ссылки → `sqlalchemy.exc.IntegrityError`;
3. вставка `completed` для той же ссылки рядом с `in_progress` → разрешена;
4. итог по статусам в транзакции — `completed: 1`, `in_progress: 1`.

Фактический вывод:

```text
STEP1 first in_progress inserted: PASS
STEP2 second in_progress -> IntegrityError: PASS
  sqlstate: 23505
  constraint: uq_sessions_one_in_progress_per_link
  message: duplicate key value violates unique constraint "uq_sessions_one_in_progress_per_link"
STEP3 completed alongside in_progress: PASS
STEP4 same-link statuses in current transaction: [('completed', 1), ('in_progress', 1)]
POST-ROLLBACK sessions total: 0
ALL BEHAVIOR CHECKS PASSED
BEHAVIOR_TEST_EXIT=0
```

Итог: partial index действительно запрещает вторую `in_progress` и не мешает `completed` рядом с ней.

## 4. `docker compose config` — FAIL по окружению (синтаксис compose валиден)

Буквальный запуск в worktree:

```text
$ docker compose config
DOCKER_COMPOSE_CONFIG_EXIT=1
env file C:\Users\Ivano\Desktop\voice-defence-fix\.env not found: GetFileAttributesEx C:\Users\Ivano\Desktop\voice-defence-fix\.env: The system cannot find the file specified.
```

`.env` в worktree отсутствует; он указан в `.gitignore` (`.env`, `.env.*`, `!.env.example`). `docker-compose.yml` коммитом `f3ef360` не изменялся (изменён только `.env.example`), поэтому это не регрессия данного коммита.

Дополнительная безопасная проверка синтаксиса: временная папка вне worktree, в неё скопированы `docker-compose.yml` и `.env.example` → `.env` (только плейсхолдеры, без реальных секретов):

```text
DOCKER_COMPOSE_CONFIG_TEMP_ENV_EXIT=0
SERVICES_EXIT=0
services: postgres, api, worker
TEMP_REMOVED=True
WORKTREE_ENV_EXISTS=False
```

То есть compose-файл и значения примера валидны; для буквального `docker compose config` в worktree нужно локально создать `.env` (например, из `.env.example`). В рамках проверки `.env` не создавался, worktree не менялся.

## 5. Инвариант I11: `SessionLocal()` в `student_ws.py` — PASS

`app/routers/student_ws.py`: 25 совпадений по grep `SessionLocal|async_db|db_run|to_thread|run_in_executor`; `SessionLocal` импортируется в строке 18. Все **11** вызовов `SessionLocal()` классифицированы по объемлющей функции через AST (`async def` vs sync):

```text
FILE: C:\Users\Ivano\Desktop\voice-defence-fix\app\routers\student_ws.py
SessionLocal() call sites: 11
  line 141: _persist_pause_metrics_sync() [sync]
  line 166: _persist_user_audio_sync() [sync]
  line 238: _add_student_turn_sync() [sync]
  line 302: _start_agent_turn_sync() [sync]
  line 329: _update_current_agent_text_sync() [sync]
  line 361: _finish_agent_turn_sync() [sync]
  line 388: _mark_barge_in_sync() [sync]
  line 410: _accumulate_usage_sync() [sync]
  line 456: _finalize_state_sync() [sync]
  line 616: _resolve_token_brief_sync() [sync]
  line 627: _prepare_call_sync() [sync]
Direct SessionLocal() calls inside async def: 0
SessionLocal() calls in sync/thread helper functions: 11
AST_SESSIONLOCAL_CHECK_EXIT=0
```

Дополнительно grep подтверждает, что async-обёртки вызывают DB/файловые операции через `await db_run(...)` / `await asyncio.to_thread(...)`:

```text
151  await db_run(                              # _persist_pause_metrics
178  await asyncio.to_thread(                  # _persist_user_audio
285  created = await db_run(                   # _add_student_turn
318  result = await db_run(_start_agent_turn_sync, ...)
341  await db_run(_update_current_agent_text_sync, ...)
379  await asyncio.to_thread(                  # _finish_agent_turn
400  await db_run(_mark_barge_in_sync, ...)
429  await db_run(                              # _accumulate_usage
512  await asyncio.to_thread(                  # _finalize_state
932  brief = await db_run(_resolve_token_brief_sync, token)
962  prepared = await db_run(_prepare_call_sync, token, app_state.object_store)
```

`app/async_db.py`: `db_run` — это `await asyncio.to_thread(fn, *args, **kwargs)` (строка 26); `db_query_one`, `db_query_all`, `db_commit` открывают `SessionLocal()` внутри вложенной sync-функции и закрывают сессию в `finally`. Единственный вызов sync-хелпера `_load_user_audio_sync` (строка 685) находится внутри sync-функции `_prepare_call_sync`, не в корутине.

**Вывод:** прямых `SessionLocal()`-вызовов внутри `async def` в `student_ws.py` нет; все 11 — в sync-хелперах (`_..._sync` / `_prepare_call_sync` / `_resolve_token_brief_sync`), вызываемых через `db_run`/`asyncio.to_thread`. (Это статическая проверка; динамические тесты I11 — в зоне других тестеров.)

## 6. `check_db_fast` для `/healthz` и `/readyz` — PASS

Grep по `app/factory.py`:

```text
15:  from app.db import SessionLocal, check_db_fast, engine
227: @app.get("/healthz")
228: def healthz():
229:     db_ok = check_db_fast()
238: @app.get("/readyz")
239: def readyz():
240:     if check_db_fast() and bool(object_store.health()):
```

Оба маршрута используют `check_db_fast()`; это sync-обработчики (`def`, не `async def`), поэтому FastAPI выполняет их в threadpool. Для контекста: `app/db.py:42-48` определяет `check_db_fast()` на отдельном `health_engine` с маленьким пулом (`pool_size=1`, `max_overflow=1`, `pool_timeout=1`, `connect_timeout=1`), а не через основной `engine`.

## Проблемы и замечания

1. **[окружение, не код] Нет `.env` в worktree → `docker compose config` exit 1** с ошибкой `env file ...\.env not found`. Обход для локального запуска: создать `.env` из `.env.example` (файл gitignored). Отдельно проверено на временной копии: compose-файл валиден, сервисы `postgres`, `api`, `worker` рендерятся, exit 0. Секреты не добавлялись, worktree не изменялся.
2. Иных проблем в проверяемом объёме (py_compile, whitespace, миграции, схема, partial index, I11, healthz/readyz) не выявлено.

## Ограничения проверки

- Полный `pytest -q`, запуск API/worker и нагрузочные сценарии не запускались — по условиям задания это делают другие тестеры.
- Миграции проверены только на **чистой** БД `voice_defense_test_t3`; поведение `upgrade head` на существующей БД с уже имеющимися дублями `in_progress` (создание partial unique index может упасть) отдельно не проверялось.
- `docker compose config` с реальным `.env` не проверялся; использован только `.env.example` на временной копии вне worktree.
