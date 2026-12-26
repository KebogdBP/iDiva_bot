import asyncio
from types import SimpleNamespace

from app import bot as bot_module


def make_message(*, owner_id=5275945091, sender_id=None, alert_from_bot=True, text="/reply Теперь можно повторить 💜"):
    sender_id = owner_id if sender_id is None else sender_id
    alert = SimpleNamespace(
        from_user=SimpleNamespace(id=123 if alert_from_bot else 999),
        text=(
            "🚨 DIVA не смогла скачать материал\n\n"
            "Ссылка: https://vt.tiktok.com/ZSt8rqemc/\n"
            "Чат ID: 900061785\n"
            "Причина: ошибка загрузки"
        ),
    )
    answers = []

    async def answer(value):
        answers.append(value)

    return SimpleNamespace(
        from_user=SimpleNamespace(id=sender_id),
        chat=SimpleNamespace(id=sender_id, type="private"),
        reply_to_message=alert,
        text=text,
        answer=answer,
        answers=answers,
    )


def test_owner_can_reply_to_failed_download_alert(monkeypatch):
    sent = []
    audit = []

    class FakeBot:
        id = 123

        async def send_message(self, chat_id, text, **kwargs):
            sent.append((chat_id, text, kwargs))

    async def log(*args, **kwargs):
        audit.append((args, kwargs))

    monkeypatch.setattr(bot_module, "bot", FakeBot())
    monkeypatch.setattr(bot_module, "settings", SimpleNamespace(support_chat_id=5275945091))
    monkeypatch.setattr(bot_module.audit, "log", log)
    message = make_message()

    asyncio.run(bot_module.reply_to_failed_download(message))

    assert sent == [(900061785, "Теперь можно повторить 💜", {"parse_mode": None})]
    assert message.answers == ["Сообщение отправлено от имени DIVA 💜"]
    assert audit[0][0][0] == "support_reply"
    assert audit[0][1]["detail"] == {"target_chat_id": 900061785}


def test_non_owner_and_forged_alert_cannot_send(monkeypatch):
    sent = []

    class FakeBot:
        id = 123

        async def send_message(self, chat_id, text, **kwargs):
            sent.append(chat_id)

    monkeypatch.setattr(bot_module, "bot", FakeBot())
    monkeypatch.setattr(bot_module, "settings", SimpleNamespace(support_chat_id=5275945091))
    for message in (
        make_message(sender_id=111),
        make_message(alert_from_bot=False),
    ):
        asyncio.run(bot_module.reply_to_failed_download(message))
        assert "Ответь командой" in message.answers[0]
    assert sent == []


def test_empty_reply_is_not_sent(monkeypatch):
    monkeypatch.setattr(bot_module, "bot", SimpleNamespace(id=123))
    monkeypatch.setattr(bot_module, "settings", SimpleNamespace(support_chat_id=5275945091))
    message = make_message(text="/reply")
    asyncio.run(bot_module.reply_to_failed_download(message))
    assert "от 1 до 4000" in message.answers[0]
