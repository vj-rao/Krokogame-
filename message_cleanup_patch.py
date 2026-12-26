from pathlib import Path
import sys

root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("/app")
main_path = root / "app" / "main.py"
if not main_path.exists():
    raise RuntimeError("app/main.py not found")

module_path = root / "app" / "message_cleanup.py"
module_path.write_text(r'''"""Timed cleanup for CROCO GAME group messages and turn handoff notices."""
import asyncio
import logging
from aiogram import Bot

log = logging.getLogger(__name__)
INFO_TTL_SECONDS = 90
_last_turn_message: dict[int, int] = {}


def _is_host_control_message(reply_markup) -> bool:
    """The group host-control card stays until the next player takes the turn."""
    if not reply_markup:
        return False
    for row in getattr(reply_markup, "inline_keyboard", []) or []:
        for button in row:
            data = getattr(button, "callback_data", "") or ""
            if data.startswith(("word:show:", "word:prev:", "word:next:", "hostq:")):
                return True
    return False


def _is_turn_handoff(text: str | None) -> bool:
    value = (text or "").casefold()
    return any(marker in value for marker in (
        "ход переходит к", "ход переходит новому ведущему",
        "ход переходит к новому ведущему",
    ))


async def _delete_later(bot: Bot, chat_id: int, message_id: int) -> None:
    await asyncio.sleep(INFO_TTL_SECONDS)
    try:
        await bot.delete_message(chat_id=chat_id, message_id=message_id)
    except Exception as exc:
        log.debug("Auto-delete skipped for %s/%s: %s", chat_id, message_id, exc)


def install_message_cleanup() -> None:
    if getattr(Bot, "_croco_cleanup_installed", False):
        return

    original_send_message = Bot.send_message

    async def send_message_with_cleanup(self, chat_id, text, *args, **kwargs):
        message = await original_send_message(self, chat_id, text, *args, **kwargs)

        # Positive Telegram chat IDs are private chats. Keep direct host
        # messages, including the secret-word notification, untouched.
        try:
            numeric_chat_id = int(chat_id)
        except (TypeError, ValueError):
            return message
        if numeric_chat_id > 0:
            return message

        if _is_turn_handoff(text):
            previous_id = _last_turn_message.get(numeric_chat_id)
            if previous_id and previous_id != message.message_id:
                try:
                    await self.delete_message(
                        chat_id=numeric_chat_id, message_id=previous_id
                    )
                except Exception as exc:
                    log.debug(
                        "Previous turn notice already gone %s/%s: %s",
                        numeric_chat_id, previous_id, exc,
                    )
            _last_turn_message[numeric_chat_id] = message.message_id

        # The control card is not a generic information message: it remains
        # available to the selected host, but is removed on the next handoff.
        if _is_host_control_message(kwargs.get("reply_markup")):
            return message

        asyncio.create_task(
            _delete_later(self, numeric_chat_id, message.message_id)
        )
        return message

    Bot.send_message = send_message_with_cleanup
    Bot._croco_cleanup_installed = True
''', encoding="utf-8")

source = main_path.read_text(encoding="utf-8")
bootstrap = "from app.message_cleanup import install_message_cleanup\ninstall_message_cleanup()\n"
if "install_message_cleanup()" not in source:
    main_path.write_text(bootstrap + source, encoding="utf-8")
print("CROCO GAME 90-second cleanup and turn-handoff cleanup installed")
