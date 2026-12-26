from pathlib import Path
import sys

root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("/app")
main_path = root / "app" / "main.py"
if not main_path.exists():
    raise RuntimeError("app/main.py not found")

module_path = root / "app" / "message_cleanup.py"
module_path.write_text(r'''"""Auto-delete temporary bot posts and retain the current host announcement."""
import asyncio
import json
import logging
import os
import random
import re
from pathlib import Path

from aiogram import Bot

log = logging.getLogger("croco.message_cleanup")
MIN_TTL_SECONDS = 30
MAX_TTL_SECONDS = 60
_pending_tasks = set()


def _state_file() -> Path:
    configured = os.getenv("CROCO_HOST_MESSAGES_FILE")
    if configured:
        return Path(configured)
    database_path = Path(os.getenv("DATABASE_PATH", "/data/krokogame.sqlite3"))
    return database_path.parent / "croco_current_host_messages.json"


def _load_host_messages() -> dict:
    path = _state_file()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception:
        log.exception("Could not load saved host-message state from %s", path)
        return {}


_current_host_messages = _load_host_messages()


def _save_host_messages() -> None:
    path = _state_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(
            json.dumps(_current_host_messages, ensure_ascii=False),
            encoding="utf-8",
        )
        temporary.replace(path)
    except Exception:
        log.exception("Could not persist host-message state to %s", path)


def _api_method_name(method):
    return (
        getattr(method, "__api_method__", None)
        or getattr(method, "api_method", None)
        or method.__class__.__name__
    )


def _target_chat_id(method):
    return getattr(method, "chat_id", None)


def _host_identity_from_message(item):
    """Recognize an explicit host label followed by a username or real name.

    A bare occurrence of the word 'ведущий' is deliberately not sufficient.
    Examples: 'Ведущий: @nickname' and '🎤 Ведущий игры — Имя Фамилия'.
    """
    text = str(getattr(item, "text", "") or getattr(item, "caption", "") or "")
    if not text:
        return None

    patterns = (
        re.compile(
            r"(?im)^\s*[^\w@]*(?:ведущий(?:\s+игры)?|ведущая(?:\s+игры)?|host)"
            r"\s*(?:[:：—–-]\s*|\s+)(?P<identity>[^\r\n]+)\s*$"
        ),
        re.compile(
            r"(?im)^\s*(?P<label>ведущий|ведущая|host)\s*\r?\n"
            r"\s*(?P<identity>[^\r\n]+)\s*$"
        ),
    )
    match = next((pattern.search(text) for pattern in patterns if pattern.search(text)), None)
    if not match:
        return None

    identity_start, identity_end = match.span("identity")
    identity = re.sub(r"<[^>]*>", "", match.group("identity"))
    identity = re.sub(r"\s+", " ", identity).strip()
    identity = identity.strip(" •·|—–-")
    if len(identity) < 2:
        return None

    username_match = re.search(r"@([A-Za-z0-9_]{5,32})", identity)
    username = username_match.group(1) if username_match else None
    user_id = None
    name = re.sub(r"\s*\(@[A-Za-z0-9_]{5,32}\)\s*", " ", identity).strip()
    name = re.sub(r"\s+", " ", name).strip(" ()")

    entities = (
        list(getattr(item, "entities", None) or [])
        + list(getattr(item, "caption_entities", None) or [])
    )
    for entity in entities:
        offset = getattr(entity, "offset", -1)
        length = getattr(entity, "length", 0)
        if offset < 0 or length <= 0 or offset >= identity_end or offset + length <= identity_start:
            continue

        entity_type = getattr(entity, "type", "")
        entity_type = str(getattr(entity_type, "value", entity_type)).lower()
        mentioned_user = getattr(entity, "user", None)
        if entity_type == "text_mention" and mentioned_user is not None:
            user_id = getattr(mentioned_user, "id", None)
            username = getattr(mentioned_user, "username", None) or username
            name = getattr(mentioned_user, "full_name", None) or name
            break

        entity_url = getattr(entity, "url", None) or ""
        if entity_type == "text_link" and str(entity_url).startswith("tg://user?id="):
            try:
                user_id = int(str(entity_url).split("=", 1)[1].split("&", 1)[0])
            except (TypeError, ValueError):
                pass

    if not name and not username:
        return None
    return {
        "user_id": user_id,
        "username": username,
        "name": name or (f"@{username}" if username else "unknown"),
    }


def _remember_host_message(chat_id, message_id, identity) -> None:
    key = str(chat_id)
    _current_host_messages[key] = {
        "message_id": int(message_id),
        "user_id": identity.get("user_id"),
        "username": identity.get("username"),
        "name": identity.get("name"),
    }
    _save_host_messages()
    log.info(
        "Preserving current host message chat=%s message=%s host_id=%s username=%s name=%s",
        chat_id, message_id, identity.get("user_id"),
        identity.get("username"), identity.get("name"),
    )


async def release_current_host_message(bot: Bot, chat_id: int) -> bool:
    """Delete the retained host announcement after the next winner is selected."""
    key = str(chat_id)
    saved = _current_host_messages.get(key)
    if not saved:
        return False

    message_id = saved.get("message_id")
    if not message_id:
        _current_host_messages.pop(key, None)
        _save_host_messages()
        return False

    try:
        await bot.delete_message(chat_id=chat_id, message_id=int(message_id))
    except Exception:
        log.exception(
            "Could not remove previous host message after next winner: chat=%s message=%s",
            chat_id, message_id,
        )
        return False

    _current_host_messages.pop(key, None)
    _save_host_messages()
    log.info(
        "Removed previous host message after next winner selection: chat=%s message=%s",
        chat_id, message_id,
    )
    return True


def _schedule_delete(bot, chat_id, message_id):
    if chat_id is None or message_id is None:
        return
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

        if chat is not None:
            if getattr(chat, "type", None) not in {"group", "supergroup"}:
                continue
        elif not isinstance(chat_id, int) or chat_id >= 0:
            continue

        if message_id is None:
            continue

        # Retain only a message that explicitly names the host. Do not keep
        # every message that merely happens to contain the word 'ведущий'.
        identity = _host_identity_from_message(item)
        if identity:
            _remember_host_message(chat_id, message_id, identity)
            continue

        _schedule_delete(bot, chat_id, message_id)


def install_message_cleanup() -> None:
    if getattr(Bot, "_croco_cleanup_installed", False):
        return

    original_call = Bot.__call__

    async def call_with_cleanup(self, method, request_timeout=None):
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
        "CROCO GAME cleanup installed: temporary group posts expire after "
        "30–60 seconds; the explicitly named host post is retained until "
        "the next winner is selected.",
        flush=True,
    )
''', encoding="utf-8")

source = main_path.read_text(encoding="utf-8")
bootstrap = "from app.message_cleanup import install_message_cleanup\ninstall_message_cleanup()\n"
if "install_message_cleanup()" not in source:
    main_path.write_text(bootstrap + source, encoding="utf-8")

print("CROCO GAME host-aware message cleanup patch installed")
