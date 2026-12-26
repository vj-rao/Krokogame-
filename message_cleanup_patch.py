from pathlib import Path
import re

root = Path("/app")
main_path = root / "app" / "main.py"
if not main_path.exists():
    raise RuntimeError("app/main.py not found")

module_path = root / "app" / "message_cleanup.py"
module_path.write_text(r'''"""Telegram bot message cleanup: auto-delete info after 90s and clear previous turn notices."""
import asyncio
import logging
from aiogram import Bot

log = logging.getLogger(__name__)
INFO_TTL_SECONDS = 90
_last_info_message = {}

def _is_host_message(text, reply_markup):
    # Preserve the host's persistent game control/prompt message.
    if reply_markup:
        for row in getattr(reply_markup, "inline_keyboard", []) or []:
            for button in row:
                data = getattr(button, "callback_data", "") or ""
                if data.startswith(("word:show:", "word:prev:", "word:next:", "hostq:")):
                    return True
    text = (text or "").casefold()
    return "сообщение ведущего" in text or "ведущий раунда" in text or "🎤 ведущий" in text

def _is_turn_handoff(text):
    text = (text or "").casefold()
    markers = (
        "передал ход", "передаёт ход", "передает ход",
        "ход переходит", "теперь ваш ход", "ваш ход",
        "следующим ведущим", "новый ведущий",
    )
    return any(marker in text for marker in markers)

async def _delete_later(bot, chat_id, message_id):
    await asyncio.sleep(INFO_TTL_SECONDS)
    try:
        await bot.delete_message(chat_id=chat_id, message_id=message_id)
    except Exception as exc:
        log.debug("Auto-delete skipped for %s/%s: %s", chat_id, message_id, exc)

def install_message_cleanup():
    if getattr(Bot, "_croco_cleanup_installed", False):
        return
    original_send_message = Bot.send_message

    async def send_message_with_cleanup(self, chat_id, text, *args, **kwargs):
        message = await original_send_message(self, chat_id, text, *args, **kwargs)
        if _is_host_message(text, kwargs.get("reply_markup")):
            return message

        # Delete the prior bot notice only when the new message signals a turn handoff.
        previous = _last_info_message.get(chat_id)
        if _is_turn_handoff(text) and previous and previous != message.message_id:
            try:
                await self.delete_message(chat_id=chat_id, message_id=previous)
            except Exception as exc:
                log.debug("Previous turn notice already gone %s/%s: %s", chat_id, previous, exc)

        _last_info_message[chat_id] = message.message_id
        asyncio.create_task(_delete_later(self, chat_id, message.message_id))
        return message

    Bot.send_message = send_message_with_cleanup
    Bot._croco_cleanup_installed = True
''', encoding="utf-8")

source = main_path.read_text(encoding="utf-8")
if "install_message_cleanup()" not in source:
    match = re.search(r"(?m)^async def main\([^\n]*\):", source)
    if not match:
        raise RuntimeError("Could not locate async main() in app/main.py")
    insert_at = match.end()
    source = source[:insert_at] + "\n    from app.message_cleanup import install_message_cleanup\n    install_message_cleanup()\n" + source[insert_at:]
    main_path.write_text(source, encoding="utf-8")
print("CROCO GAME 90-second message cleanup installed")
