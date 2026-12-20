ADMIN_EMAIL = "admin@example.com"
ADMIN_PASSWORD = "admin-pass"


def admin_headers(client) -> dict:
    r = client.post("/api/v1/admin/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD})
    return {"Authorization": f"Bearer {r.json()['token']}"}


def setup_pipeline(
    client,
    headers,
    *,
    status: str = "active",
    allowed_file_types=None,
    max_file_size_bytes: int = 1000,
    max_total_bytes: int = 5000,
    max_files: int = 5,
    default_duration_s: int = 600,
    dialog_provider: str = "yandex_realtime",
    dialog_max_turns: int = 10,
    dialog_max_duration_s: int = 600,
):
    d = client.post(
        "/api/v1/admin/dialog-models",
        json={
            "name": "D",
            "provider": dialog_provider,
            "voice": "filipp",
            "role_prompt": "role",
            "question_bank": [{"id": "q1", "text": "Q"}],
            "max_turns": dialog_max_turns,
            "max_duration_s": dialog_max_duration_s,
        },
        headers=headers,
    ).json()
    v = client.post(
        "/api/v1/admin/verifier-models",
        json={
            "name": "V",
            "provider": "test",
            "model_id": "test-model",
            "criteria": [{"id": "c1", "label": "C", "levels": [{"level": 0, "description": "no"}, {"level": 1, "description": "yes"}]}],
            "reference_materials": "ref",
        },
        headers=headers,
    ).json()
    p = client.post(
        "/api/v1/admin/pipelines",
        json={
            "name": "P",
            "dialog_model_id": d["id"],
            "verifier_model_id": v["id"],
            "allowed_file_types": allowed_file_types or ["txt", "md", "json", "csv", "py", "ipynb", "log", "pdf", "docx"],
            "max_file_size_bytes": max_file_size_bytes,
            "max_total_bytes": max_total_bytes,
            "max_files": max_files,
            "default_duration_s": default_duration_s,
            "consent_text": "consent text",
            "status": status,
        },
        headers=headers,
    ).json()
    return d, v, p


def generate_link(client, headers, pipeline_id: str, label: str = "student") -> tuple[str, str]:
    r = client.post(
        f"/api/v1/admin/pipelines/{pipeline_id}/links",
        json={"count": 1, "student_labels": [label]},
        headers=headers,
    )
    link = r.json()["links"][0]
    token = link["url"].split("/i/")[1]
    return token, link["id"]
