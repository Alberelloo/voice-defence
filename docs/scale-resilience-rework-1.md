# Rework 1: производительность под нагрузкой

**Статус:** к реализации (`coder-d-perf`).  
**Причина:** инварианты I1–I13 проходят, но нагрузочные критерии P1–P3 не проходят.  
**Контекст:** [Отчёт P1–P3](test-reports/load-p1-p3.md) и [основная спека](scale-resilience-spec.md).

## Наблюдения (из теста P1–P3)

- При 70–100 mock-сессиях нет потерь записей и ошибок, но:
  - `ready p95` и `first audio p95` выше порогов;
  - `/healthz` p95 ≈ 4–5 с (порог ≤ 1 с) и есть таймауты;
  - RSS растёт +58% на 30-секундном прогоне из-за накопления PCM в памяти.
- `asyncio.to_thread` использует дефолтный executor Starlette. В тот же executor попадают и синхронные endpoint'ы (`/healthz`), поэтому под нагрузкой health-запросы ждут свободный поток, а DB-операции конкурируют с ними.
- `state.user_pcm` и `state.current_agent_audio` накапливают аудио в RAM всю сессию.

## Требования к доработке

### RW-1. Выделенный executor для DB/файловой работы

- В `app/config.py` добавь `db_executor_max_workers: int = 64`.
- В `app/async_db.py` создай модульный (lazy) `concurrent.futures.ThreadPoolExecutor` с `max_workers=db_executor_max_workers`. Все `db_run`/`db_query_one`/`db_query_all`/`db_commit` выполняются через `asyncio.get_running_loop().run_in_executor(DB_EXECUTOR, ...)`, а НЕ через `asyncio.to_thread`.
- Тот же выделенный executor используй в `student_ws.py` для WAV-кодирования и `store.put` (через helper из `async_db` или явный `run_in_executor`).
- Не увеличивай количество работ в дефолтном executor Starlette.

### RW-2. Health-эндпоинты, независимые от общего executor

- `/healthz` и `/readyz` в `app/factory.py` сделай `async def`.
- Используй отдельный маленький executor (`HEALTH_EXECUTOR` с 2 workers, тоже lazy) для `check_db_fast()` и `object_store.health()`, чтобы health не ждал DB-executor. Возврат должен быть ≤ 1 с даже при 70 сессиях.
- Сохрани формат ответов (status/db/object_store и статусы 200/503).

### RW-3. Потоковая запись аудио на диск вместо накопления в RAM

- Создай `app/audio_spool.py` с классом `AudioSpool`:
  - `append(pcm: bytes) -> None` — дописывает PCM в spool-файл (без роста RAM);
  - `duration_s(sample_rate) -> float`;
  - `flush_wav(sample_rate) -> bytes` — закрывает/читает WAV (или отдаёт путь);
  - `load_wav_bytes(wav_bytes, sample_rate)` — для resume, чтобы продолжить запись после ранее сохранённого аудио;
  - `close()` — удаляет временный файл.
- В `app/routers/student_ws.py`:
  - Замени `state.user_pcm: bytearray` на `AudioSpool` (16 кГц, mono).
  - Замени `state.current_agent_audio: bytearray` на `AudioSpool` (24 кГц, mono), пересоздавая его на каждую реплику агента (`agent_turn_start`/`agent_audio`).
  - При поступлении аудио делай `spool.append(...)`, не держи байты целиком.
  - При финализации/перехвате/обрыве `_persist_user_audio` и `_finish_agent_turn` читают WAV из spool и пишут в object store; после — `close()`.
  - При resume (`_load_user_audio`) загружай существующий WAV и переноси в spool через `load_wav_bytes`, чтобы продолжать ту же запись.
  - Убедись, что `user_audio_duration_s` и `audio_duration_s` считаются по spool корректно.
  - Временные файлы — в каталог `settings.local_object_store_path` или `data/spool`, удаляются после использования; добавь `try/finally close`.

## Критерии приёмки rework

- Повторный прогон P1/P2/P3 (mock) по порогам основной спеки:
  - P1: `ready p95 ≤ 2,0 с`, `first audio p95 ≤ 3,0 с`, `health p95 ≤ 1,0 с`, 0 таймаутов, 70/70 finished ≤ 5 с.
  - P2: то же + RSS-рост < 15% за 30 с.
  - P3: 100 сессий без падения и без health-зависаний.
- Инварианты I1–I13 продолжают проходить.
- Существующие 149 тестов (133 + 16) проходят.

## Файлы

- `app/config.py` (добавить `db_executor_max_workers`).
- `app/async_db.py` (выделенный executor).
- `app/factory.py` (async health + HEALTH_EXECUTOR).
- `app/routers/student_ws.py` (AudioSpool вместо bytearray).
- `app/audio_spool.py` (новый).

Не трогай `verifier_worker.py`, `verification.py`, `session_coordinator.py`, `recovery.py`, `models.py`, миграции, `.env.example`.
