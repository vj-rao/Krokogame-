from pathlib import Path
import sys

root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("/app")
main_path = root / "app" / "main.py"
if not main_path.exists():
    raise RuntimeError("app/main.py not found")

module_path = root / "app" / "message_cleanup.py"
module_path.write_text(r'''"""Reliable 90-second deletion for all CROCO GAME bot group messages."""
import asyncio
import logging
from aiogram import Bot

log = logging.getLogger(__name__)
INFO_TTL_SECONDS = 90


async def _delete_later(bot: Bot, chat_id: int, message_id: int) -> None:
    await asyncio.sleep(INFO_TTL_SECONDS)
    try:
        await bot.delete_message(chat_id=chat_id, message_id=message_id)
        log.info("Auto-deleted bot message %s/%s after %ss",
                 chat_id, message_id, INFO_TTL_SECONDS)
    except Exception:
        log.exception("Auto-delete failed for bot message %s/%s",
                      chat_id, message_id)


def _schedule_from_result(bot, result):
    """Schedule deletion based on Telegram's returned Message, not input chat_id."""
    messages = result if isinstance(result, (list, tuple)) else [result]
    for message in messages:
        chat = getattr(message, "chat", None)
        message_id = getattr(message, "message_id", None)
        if chat is None or message_id is None:
            continue
        # Keep private messages (notably the host's secret-word DM).
        if getattr(chat, "type", None) not in {"group", "supergroup"}:
            continue
        asyncio.create_task(_delete_later(bot, chat.id, message_id))


def install_message_cleanup() -> None:
    if getattr(Bot, "_croco_cleanup_installed", False):
        return

    method_names = (
        "send_message", "send_photo", "send_video", "send_document",
        "send_animation", "send_audio", "send_voice", "send_video_note",
        "send_sticker", "send_location", "send_venue", "send_contact",
        "send_poll", "send_dice",
    )
    for method_name in method_names:
        original = getattr(Bot, method_name, None)
        if original is None:
            continue

        def make_wrapper(original_method, name):
            async def wrapped(self, *args, **kwargs):
                result = await original_method(self, *args, **kwargs)
                try:
                    _schedule_from_result(self, result)
                except Exception:
                    log.exception("Could not schedule cleanup for Bot.%s", name)
                return result
            wrapped.__name__ = original_method.__name__
            return wrapped

        setattr(Bot, method_name, make_wrapper(original, method_name))

    original_media_group = getattr(Bot, "send_media_group", None)
    if original_media_group:
        async def send_media_group_with_cleanup(self, *args, **kwargs):
            result = await original_media_group(self, *args, **kwargs)
            _schedule_from_result(self, result)
            return result
        Bot.send_media_group = send_media_group_with_cleanup

    Bot._croco_cleanup_installed = True
    log.info("CROCO GAME automatic group message deletion enabled: %ss",
             INFO_TTL_SECONDS)
''', encoding="utf-8")

source = main_path.read_text(encoding="utf-8")
bootstrap = "from app.message_cleanup import install_message_cleanup\ninstall_message_cleanup()\n"
if "install_message_cleanup()" not in source:
    main_path.write_text(bootstrap + source, encoding="utf-8")
print("CROCO GAME reliable all-method 90-second cleanup installed")
