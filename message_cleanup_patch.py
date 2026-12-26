from pathlib import Path
import sys

root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("/app")
main_path = root / "app" / "main.py"
if not main_path.exists():
    raise RuntimeError("app/main.py not found")

module_path = root / "app" / "message_cleanup.py"
module_path.write_text(r'''"""Catch every Bot API message result and delete group messages after 30–60 seconds."""
import asyncio
import logging
import random
from aiogram import Bot

log = logging.getLogger("croco.message_cleanup")
MIN_TTL_SECONDS = 30
MAX_TTL_SECONDS = 60
_pending_tasks = set()


def _api_method_name(method):
    return (
        getattr(method, "__api_method__", None)
        or getattr(method, "api_method", None)
        or method.__class__.__name__
    )


def _target_chat_id(method):
    return getattr(method, "chat_id", None)


def _schedule_delete(bot, chat_id, message_id):
    if chat_id is None or message_id is None:
        return
    # MessageId-only responses (copyMessage/forwardMessage) have no Chat object.
    if not isinstance(chat_id, int) or chat_id >= 0:
        return
    delay = random.uniform(MIN_TTL_SECONDS, MAX_TTL_SECONDS)
    task = asyncio.create_task(_delete_later(bot, chat_id, message_id, delay))
    _pending_tasks.add(task)
    task.add_done_callback(_pending_tasks.discard)
    log.info(
        "Scheduled auto-delete for bot message %s/%s in %.1fs",
        chat_id, message_id, delay,
    )


async def _delete_later(bot, chat_id, message_id, delay):
    await asyncio.sleep(delay)
    try:
        await bot.delete_message(chat_id=chat_id, message_id=message_id)
        log.info(
            "Auto-deleted bot message %s/%s after %.1fs",
            chat_id, message_id, delay,
        )
    except Exception:
        # Keep the details visible in Railway logs (permissions, old message,
        # wrong chat, etc.) instead of silently losing the background task.
        log.exception(
            "AUTO_DELETE_FAILED chat_id=%s message_id=%s",
            chat_id, message_id,
        )


def _schedule_from_result(bot, method, result):
    """Handle Message, MessageId, media groups and copy/forward responses."""
    method_name = str(_api_method_name(method)).lower()
    if not method_name.startswith(("send", "copy", "forward", "edit")):
        return
    target_chat_id = _target_chat_id(method)
    items = result if isinstance(result, (list, tuple)) else [result]

    for item in items:
        message_id = getattr(item, "message_id", None)
        if message_id is None and isinstance(item, int):
            message_id = item

        chat = getattr(item, "chat", None)
        chat_id = getattr(chat, "id", None) if chat is not None else target_chat_id

        # Preserve the special bot post for the host/leader in the group.
        # Match both visible text and media captions; other bot posts remain
        # ephemeral. The host's private secret-word DM is also preserved below.
        visible_text = " ".join(
            str(getattr(item, field, "") or "")
            for field in ("text", "caption")
        ).casefold()
        host_markers = ("ведущий", "ведущая", "слово ведущего", "host message")
        if any(marker in visible_text for marker in host_markers):
            log.info(
                "Preserving host/leader message %s/%s from auto-delete",
                chat_id, message_id,
            )
            continue

        if chat is not None:
            # Keep private messages, especially the host's secret-word message.
            # Only group/supergroup messages are ephemeral.
            if getattr(chat, "type", None) not in {"group", "supergroup"}:
                continue
        else:
            # This path covers MessageId-only responses. Negative numeric ids
            # are Telegram group/supergroup/channel ids; positive/private ids
            # are intentionally excluded to preserve host DMs.
            if not isinstance(chat_id, int) or chat_id >= 0:
                continue

        if message_id is not None:
            _schedule_delete(bot, chat_id, message_id)


def install_message_cleanup() -> None:
    if getattr(Bot, "_croco_cleanup_installed", False):
        return

    original_call = Bot.__call__

    async def call_with_cleanup(self, method, request_timeout=None):
        # Intercept at Bot.__call__, the common path used by aiogram for
        # send*, copy/forward and edit* API methods. This also catches
        # Message.answer()/reply() and edited bot messages.
        result = await original_call(self, method, request_timeout)
        try:
            _schedule_from_result(self, method, result)
        except Exception:
            log.exception(
                "Could not schedule cleanup for Telegram method %s",
                _api_method_name(method),
            )
        return result

    Bot.__call__ = call_with_cleanup
    Bot._croco_cleanup_installed = True
    print(
        "CROCO GAME cleanup installed: group bot messages will be deleted "
        "after a random 30–60 seconds; private host messages are preserved.",
        flush=True,
    )
''', encoding="utf-8")

source = main_path.read_text(encoding="utf-8")
bootstrap = "from app.message_cleanup import install_message_cleanup\ninstall_message_cleanup()\n"
if "install_message_cleanup()" not in source:
    main_path.write_text(bootstrap + source, encoding="utf-8")

print("CROCO GAME universal 30–60 second cleanup patch installed")
