# Voice Defence

Мини-сервис **голосовой защиты кейсов**: студент по индивидуальной ссылке загружает материалы и защищается голосом перед AI-агентом, агент задаёт вопросы и отвечает голосом, сервис записывает транскрипт, затем проверяющая модель разбирает ответ по критериям, а финальное решение остаётся за человеком.

## Статус

- **Стадия:** MVP, T15, переработанный веб-интерфейс, rate limiting и демо-режим реализованы; 124 теста зелёные.
- **Готово:** спека, системный дизайн, ADR, MVP-раскройка, исследование; код MVP (T01–T16), Qwen-адаптер и UI (студент + админка).
- **Следующий шаг:** реальный спайк с ключами Yandex/Qwen, затем пилот M3 (юридический гейт, 3–5 защит).

## Прогресс реализации

- [x] T01 — скаффолд, БД, миграции, health, ObjectStore
- [x] T02 — аутентификация админки (JWT)
- [x] T16 — аудит действий администратора
- [x] T03 — DialogModel CRUD
- [x] T04 — VerifierModel CRUD
- [x] T05 — Pipeline CRUD + снапшот
- [x] T06 — генерация/отзыв ссылок
- [x] T07 — страница студента (мета + согласие)
- [x] T08 — загрузка файлов + извлечение текста
- [x] T09 — VoiceBackend + Yandex-адаптер
- [x] T10 — WS-сессия диалога
- [x] T11 — воркер проверки
- [x] T12 — админка сессий и финализация
- [x] T13 — экспорт
- [x] T14 — наблюдаемость и стоимость
- [x] T15 — Qwen-адаптер
- [x] T17 — студенческая страница (UI): согласие, файлы, голосовой диалог, текст
- [x] T18 — админ-интерфейс (UI): модели, пайплайны, ссылки, сессии, финализация, метрики

## Ключевые свойства

- **Универсальность.** Вся предметная логика — роли, банки вопросов, критерии, опорные материалы — это данные, а не код. Новый курс = новый пайплайн, без изменения кода.
- **Двухмодельная архитектура.** Диалоговая модель (голосовой агент-экзаменатор) + проверяющая модель (текстовый оценщик). Итог ставит человек.
- **Голос в реальном времени с перебиванием.** Два провайдера: Yandex Realtime API (каскад) и Qwen3.8-Omni-Flash-Realtime (нативный full-duplex).
- **Индивидуальные ссылки.** Без аккаунтов и верификации личности; транскрипт и аудио пишутся на сервере.
- **Только провайдеры, доступные из РФ.** GPT-модели исключены.
- **Надёжность и лимиты.** Реконнект в grace-окне 60 с, один ретрай провайдера, лимит `max_duration_s`; rate-limit: студент 10 HTTP-запросов/мин на IP, admin login 5 попыток/5 мин, одна активная WS-сессия на ссылку (настраивается env).

## Структура репозитория

```text
app/
  main.py, factory.py, config.py, models.py, db.py, ...
  voice/                — VoiceBackend, Yandex/Qwen адаптеры
  routers/              — REST/WS эндпоинты
  static/               — student.html/js, admin.html/js, style.css
tests/                  — pytest (unit/integration, fake-провайдеры)
alembic/                — миграции
docs/
  spec.md               — функциональные/нефункциональные требования, доменная модель
  system-design.md      — компоненты, потоки, БД, безопасность, деплой
  adr.md                — архитектурные решения (ADR-0001…0012)
  review.md             — ревью полноты требований и закрытые пробелы
  mvp/
    README.md           — мастер-план MVP, контракты, схема БД, инварианты
    tasks-01-admin.md   — T01–T06 (фундамент, auth, конфиги, пайплайн, ссылки)
    tasks-02-student.md — T07–T08 (ссылка и файлы)
    tasks-03-voice.md   — T09–T10 (голос: Yandex-адаптер + WS-сессия)
    tasks-04-verifier.md— T11–T13 (проверка, админка сессий, экспорт)
    tasks-05-observability.md — T14–T15 (наблюдаемость, стоимость, Qwen)
    tasks-06-ui.md      — T17–T18 (студенческая страница и админка)
research/
  voice-agent/          — исследование моделей/фреймворков/провайдеров (справочно)
```

## Порядок чтения

1. [docs/spec.md](docs/spec.md) — что за продукт и какие требования.
2. [docs/system-design.md](docs/system-design.md) — как устроено.
3. [docs/adr.md](docs/adr.md) — почему приняты те или иные решения.
4. [docs/mvp/README.md](docs/mvp/README.md) — задачи для реализации MVP.
5. [docs/review.md](docs/review.md) — чек-лист полноты и открытые вопросы.

## MVP (кратко)

Один вертикальный срез: админка → пайплайн → ссылка → загрузка файлов (в т. ч. PDF/DOCX) → голосовая защита (Yandex Realtime, с реконнектом) → серверный транскрипт/аудио → проверка → финализация → экспорт + полный аудит админ-действий.

- Задачи `T01–T16` + UI (`T17–T18`) — реализованный MVP; Qwen-адаптер (`T15`) включён.
- Пайплайны — плоский список (без группировки по курсам).
- Юридическая проверка (152-ФЗ / соглашения с провайдерами) — обязательный гейт перед пилотом.
- Реальные ключи Yandex/Qwen и сетевые вызовы провайдеров пока не проверялись — спайк после получения ключей.
- Зафиксированный стек: Python 3.12 + FastAPI, PostgreSQL, MinIO, JWT, WebSocket, OpenAI-совместимый LLM-адаптер.

## Интерфейс

- **Админка:** `http://localhost:8000/admin` — вход по `ADMIN_EMAIL` / `ADMIN_PASSWORD`. Разделы в боковом меню: **Обзор** (дашборд: метрики, стоимость по пайплайнам, черновики, последние сессии и действия), **Пайплайны**, **Модели** (диалоговые/проверяющие), **Ссылки**, **Сессии**. Списки показываются сразу, создание/редактирование — через кнопку и модальную форму с подсказками. В карточке сессии — читаемый транскрипт, файлы, аудио, оценка по критериям и редактирование/финализация черновика. JWT хранится в `localStorage`.
- **Страница студента:** `http://localhost:8000/i/<token>` — три шага: знакомство и согласие → материалы → голосовая защита. В голосовом экране нет отдельной кнопки «Перебить»: перебивание определяется по речи; кнопки — «Начать голосовую защиту результатов» и «Завершить и сдать голосовую защиту результатов». Есть текстовый fallback.
- **Статика:** `app/static/` (`student.html/js/css`, `admin.html/js/css`, `style.css`); сборка не требуется.
- **Голосовой VAD:** по умолчанию ожидание конца речи — 1800 мс (настраивается в модели, подсказка в админке). При перебивании клиент останавливает текущее аудио и игнорирует опоздавшие события старого ответа.
- **Важно:** доступ к микрофону браузер даёт только на HTTPS или `localhost`; используйте наушники (эхо).

## Демо-режим без ключей

Чтобы визуально проверить интерфейс и весь поток без ключей Yandex/Qwen/LLM, задайте `DEMO_MODE=true`:

- голосовой бэкенд заменяется на `DemoVoiceBackend`: после ~1.5 с «речи» появляется демо-транскрипт, агент отвечает текстом и коротким тоном;
- проверяющая модель возвращает демо-черновик `Assessment` без вызова LLM;
- реальные провайдеры и ключи не используются. В продакшене `DEMO_MODE` должен быть `false`; можно включать отдельно `DEMO_VOICE` и `DEMO_VERIFIER` (например, реальный голос + демо-проверка без LLM);
- для стенда без MinIO можно задать `OBJECT_STORE_BACKEND=local` — файлы и аудио пишутся в `data/objects` (папка в `.gitignore`).

## Провайдеры и ключи

- **Yandex Realtime (AI Studio):** консоль [Yandex Cloud](https://console.yandex.cloud/) → каталог (его ID нужен как `YANDEX_FOLDER_ID`) → IAM → сервисный аккаунт с ролью AI Studio (`ai.models.user`; при необходимости SpeechKit-роли) → API-ключ сервисного аккаунта (`YANDEX_API_KEY`). Для двунаправленного диалога нужна агентская модель, например `speech-realtime-max-tts-live`:
  `wss://ai.api.cloud.yandex.net/v1/realtime/openai?model=gpt://<folder>/speech-realtime-max-tts-live/latest`.
  Модель `speech-realtime-tts-live` — только синтез текста, аудио на вход не принимает. Header для API-ключа: `Authorization: Api-Key <key>`; при IAM-токене — `Bearer <token>`. Realtime-агент/endpoint удобно создать в [AI Studio](https://aistudio.yandex.ru/ru) (Agent Atelier). Обзор: [Realtime API в Yandex AI Studio](https://yandex.cloud/ru/blog/realtime-api-voice-agents-yandex-ai-studio).
- **Qwen Omni Realtime (Alibaba Cloud Model Studio):** активировать сервис, создать API-ключ выбранного региона (`QWEN_API_KEY`) и взять Workspace ID. WebSocket-endpoint для Сингапура: `wss://<workspace-id>.ap-southeast-1.maas.aliyuncs.com/api-ws/v1/realtime` (`QWEN_REALTIME_URL`); модель `qwen3.8-omni-flash-realtime` подставляется в query параметром. Документация: [Qwen-Omni-Realtime](https://www.alibabacloud.com/help/en/model-studio/realtime), [получение API key](https://www.alibabacloud.com/help/en/model-studio/get-api-key), [Workspace ID](https://www.alibabacloud.com/help/en/model-studio/obtain-the-app-id-and-workspace-id).
- **Проверяющая LLM (OpenAI-совместимая, не OpenAI):** варианты — Qwen через DashScope (`https://dashscope-intl.aliyuncs.com/compatible-mode/v1`, ключ Qwen, модель `qwen-plus`) или DeepSeek (`https://api.deepseek.com/v1`, модель `deepseek-chat`, ключ [DeepSeek Platform](https://platform.deepseek.com/api_keys)). Провайдер задаётся в `LLM_PROVIDERS` как JSON:
  `{"qwen": {"base_url": "https://dashscope-intl.aliyuncs.com/compatible-mode/v1", "api_key": "...", "default_model": "qwen-plus"}}`.
- **Тарифы** (`COST_RATES`) — необязательны; при пустом значении стоимость 0.

После получения ключей выключите `DEMO_MODE` (или удалите его) и перезапустите API и воркер.

## Запуск (разработка)

```bash
# 1. окружение
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt      # Windows
# source .venv/bin/activate && pip install -r requirements.txt   # Linux/macOS

# 2. конфиг
cp .env.example .env        # заполнить DATABASE_URL / S3_* / JWT_SECRET / ADMIN_*

# 3. зависимости (PostgreSQL + MinIO)
docker compose up -d postgres minio minio-init

# 4. миграции и запуск API
.\.venv\Scripts\alembic upgrade head
.\.venv\Scripts\uvicorn app.main:app --reload --port 8000

# 5. воркер проверки (в отдельном терминале)
.\.venv\Scripts\python -m app.verifier_worker

# 6. проверка и интерфейс
curl http://localhost:8000/healthz
# админка: http://localhost:8000/admin
```

Тесты: `.\.venv\Scripts\python -m pytest tests -q`.  
Полный стек в Docker: `docker compose up --build` (API на `:8000`).

## Лицензия / приватность

Внимание к персональным данным: голос и материалы студентов обрабатываются провайдерами; требуется согласие и соблюдение применимого законодательства (в РФ — 152-ФЗ). Аудио/транскрипты хранятся на собственной ВМ и удаляются по окончании курса.
