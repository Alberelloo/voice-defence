from __future__ import annotations

import copy

DEFAULT_INTRO_STEPS = [
    {
        "title": "Материалы",
        "text": "Загрузите файлы, которые нужно учесть при проверке: код, отчёт, презентацию или данные.",
    },
    {
        "title": "Голосовая защита",
        "text": "Экзаменатор задаст вопросы. Отвечайте голосом; можно перебивать и уточнять.",
    },
    {
        "title": "Проверка",
        "text": "После завершения ответы и материалы уходят на проверку преподавателю.",
    },
]

DEFAULT_STUDENT_TEXTS = {
    "intro_eyebrow": "Учебная защита",
    "intro_title": "Голосовая защита результатов",
    "intro_greeting": "Здравствуйте, {student}. Вам предстоит защитить результаты работы перед экзаменатором.",
    "intro_description": "Ниже — коротко о том, что произойдёт. Займёт несколько минут.",
    "intro_steps": DEFAULT_INTRO_STEPS,
    "step1_label": "Знакомство",
    "step2_label": "Материалы",
    "step3_label": "Защита",
    "materials_title": "Материалы сдачи",
    "materials_description": "Загрузите файлы, которые нужно учесть при проверке.",
    "materials_upload_title": "Перетащите файлы сюда",
    "materials_upload_text": "или нажмите, чтобы выбрать",
    "voice_eyebrow": "Онлайн-диалог",
    "voice_ready_title": "Готовы начать защиту?",
    "voice_ready_text": "Микрофон и запись включатся только после нажатия кнопки. Вы сможете поставить запись на паузу, если понадобится передышка.",
    "voice_title": "Голосовая защита",
    "voice_mic_hint": "Говорите обычным голосом. Экзаменатор сам поймёт, когда вы закончили.",
    "voice_paused_hint": "Запись приостановлена. Нажмите «Продолжить запись», когда будете готовы.",
    "consent_heading": "Согласие на обработку",
    "consent_label": "Я ознакомлен(а) и согласен(на) с условиями",
    "consent_button": "Принять и продолжить",
    "completion_eyebrow": "Готово",
    "completion_title": "Защита завершена",
    "completion_text": "Ваши ответы и материалы отправлены на проверку. Спасибо!",
    "completion_note": "Можно закрыть эту страницу.",
}


def _normalize_steps(value) -> list[dict[str, str]]:
    steps: list[dict[str, str]] = []
    if isinstance(value, list):
        for item in value[:12]:
            if not isinstance(item, dict):
                continue
            steps.append(
                {
                    "title": str(item.get("title") or ""),
                    "text": str(item.get("text") or ""),
                }
            )
    return steps


def merge_student_texts(value) -> dict:
    """Дополняет сохранённые тексты значениями по умолчанию (только для отсутствующих ключей)."""
    result = copy.deepcopy(DEFAULT_STUDENT_TEXTS)
    if not isinstance(value, dict):
        return result
    for key, raw in value.items():
        if key not in result:
            continue
        if key == "intro_steps":
            if isinstance(raw, list):
                result[key] = _normalize_steps(raw)
        elif raw is not None:
            result[key] = str(raw)
    return result
