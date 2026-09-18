import asyncio
import json

from app.audit import AuditLogger, sanitize_detail


class FakeUser:
    id = 42
    username = "kebogd"
    first_name = "Igor"
    last_name = "Test"
    language_code = "ru"


class FakeChat:
    id = 100
    type = "private"


def test_sanitize_detail_keeps_url_domain_only() -> None:
    detail = sanitize_detail({"url": "https://example.com/private/path?token=secret", "kind": "pdf"})

    assert detail == {"url_domain": "example.com", "kind": "pdf"}


def test_audit_logger_writes_jsonl(tmp_path) -> None:
    path = tmp_path / "audit.jsonl"
    audit = AuditLogger(path)

    asyncio.run(audit.log("document_upload_ready", user=FakeUser(), chat=FakeChat(), detail={"file_name": "a.pdf"}))

    event = json.loads(path.read_text(encoding="utf-8"))
    assert event["action"] == "document_upload_ready"
    assert event["user_id"] == 42
    assert event["username"] == "kebogd"
    assert event["chat_id"] == 100
    assert event["detail"] == {"file_name": "a.pdf"}
