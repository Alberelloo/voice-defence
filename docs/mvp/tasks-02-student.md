# Задачи T07–T08: студентская сторона (ссылка и файлы)

Общие контракты — [README.md](README.md).

---

## T07 — Страница студента (мета + согласие)

**Цель.** Отдать студенту по токену только то, что ему нужно, не раскрыв внутренние промты/критерии.

**Зависит от:** T06.

### Требования (FR)

- FR-7.1. `GET /api/v1/student/{token}` возвращает публичные метаданные.
- FR-7.2. При первом успешном открытии ссылки `status: created→opened` (если ещё не просрочена).
- FR-7.3. **Не возвращать** `dialog_config`, `verifier_config`, `role_prompt`, `question_bank`, `criteria`, `reference_materials`.
- FR-7.4. Статусы: `revoked` → 403 `link_revoked`; `expired` (по `expires_at`) → 403 `link_expired`; не найден → 404 `link_invalid`; `completed` → 200, но `{status:"completed", callable:false}`.

### Контракты (API)

`GET /api/v1/student/{token}` → `200`:
```json
{
  "link": {"status": "opened", "expires_at": "..."},
  "pipeline": {
    "name": "str",
    "consent_text": "str",
    "allowed_file_types": ["txt","md","json","csv","py","ipynb","log"],
    "max_file_size_bytes": 10000000,
    "max_total_bytes": 50000000,
    "default_duration_s": 900
  },
  "student_label": "Иванов",
  "callable": true
}
```
Ошибки: `404 link_invalid`, `403 link_expired`, `403 link_revoked`.

### Корнер-кейсы

- Токен не из 32 байт base64 / не найден → 404.
- `expires_at` в прошлом → 403 `link_expired` (не меняем БД обязательно).
- Повторное открытие `opened`-ссылки — без изменений.
- Ссылка `in_progress`/`completed` — вернуть актуальный статус; `callable=false`, если не `opened`.

### Тест-кейсы

- [ ] открытие `created` → `opened`, `callable=true`.
- [ ] ответ не содержит `role_prompt`/`question_bank`/`criteria` (проверить ключи).
- [ ] `revoked` → 403; `expired` → 403; неизвестный → 404.
- [ ] `completed` → `callable=false`.

### Инварианты

- IN-7.1. Внутренние промты/критерии не утекают в студенческий ответ.

### DoD

- [ ] FR-7.1–7.4; тесты зелёные.

---

## T08 — Загрузка файлов + извлечение текста

**Цель.** Принять материалы студента, сохранить оригинал, посчитать SHA-256, извлечь текст.

**Зависит от:** T06, T07.

### Требования (FR)

- FR-8.1. `POST /api/v1/student/{token}/files` (multipart, поле `file`). Разрешено, когда `link.status ∈ {created, opened}`; иначе 409.
- FR-8.2. Валидация: расширение ∈ `allowed_file_types`; размер файла ≤ `max_file_size_bytes`; суммарно ≤ `max_total_bytes`. Ошибки: `file_type_not_allowed`, `file_too_large`, `total_size_exceeded`.
- FR-8.3. Сохранение: `ObjectStore.put("files/{link_id}/{file_id}", ...)`, в БД `submission_files` (name, kind, size_bytes, sha256, storage_key, extracted_text).
- FR-8.4. `sha256` — hex-строка (64 символа).
- FR-8.5. `kind` из расширения: `txt/md`→`text`, `json/log/csv`→`data`, `py`→`code`, `ipynb`→`notebook`, иначе `other`.
- FR-8.6. Извлечение текста: `.txt/.md/.csv/.log/.py/.json` — как есть (utf-8, при ошибке декодирования — `errors="replace"`); `.ipynb` — читать как JSON, извлечь `source` (код) и `text/plain`-выводы ячеек (без base64-картинок), склеить. Лимит `extracted_text` на файл 200 000 символов, при обрезке в конец добавить `\n...[truncated]`.
- FR-8.7. `GET /api/v1/student/{token}/files` → список своих файлов (метаданные + `extracted_text`).
- FR-8.8. `DELETE /api/v1/student/{token}/files/{file_id}` — только когда `status ∈ {created, opened}`; удаляет из ObjectStore и БД.

### Контракты (API)

`POST` (multipart `file`) → `201`:
```json
{"id":"uuid","name":"main.ipynb","kind":"notebook","size_bytes":12345,"sha256":"...","created_at":"..."}
```
`GET` → `{"items":[...],"total":N}` (в item включён `extracted_text`).

### Корнер-кейсы

- Расширение не в списке → 422 `file_type_not_allowed`.
- Файл больше лимита → 413 `file_too_large`.
- Суммарный объём превышен → 413 `total_size_exceeded`.
- Повторная загрузка того же файла — допустима (новый id), суммарный лимит учитывается.
- `.ipynb` с битым JSON → 422 `validation_error`.
- Загрузка после старта сессии (`in_progress`) → 409 `conflict`.
- Удаление несуществующего/чужого файла → 404.
- Имя файла с путём (`../`) — санитизировать (только basename).

### Тест-кейсы

- [ ] загрузка `.ipynb` → kind=notebook, extracted_text содержит код и text/plain (без `data:image`).
- [ ] невалидный тип → 422; слишком большой → 413; суммарный → 413.
- [ ] sha256 совпадает с независимо посчитанным.
- [ ] GET возвращает только свои файлы (по токену).
- [ ] DELETE до старта — ок; после `in_progress` — 409.
- [ ] `.ipynb` битый JSON → 422.

### Инварианты

- IN-8.1. Файлы лежат в ObjectStore под `files/{link_id}/...`; метаданные — в БД.
- IN-8.2. `sha256` корректен (сверяется в тесте).
- IN-8.3. Доступ к файлам только по своему токену.

### DoD

- [ ] FR-8.1–8.8; тесты зелёные.
