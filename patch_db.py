from __future__ import annotations

import sys
from pathlib import Path


def patch_database(root: Path) -> None:
    db_path = root / "app" / "db.py"
    source = db_path.read_text(encoding="utf-8")

    import_line = "from typing import Any"
    context_import = "from typing import Any" + chr(10) + "from contextlib import asynccontextmanager"
    if "from contextlib import asynccontextmanager" not in source:
        if import_line not in source:
            raise RuntimeError("Could not find typing import in app/db.py")
        source = source.replace(import_line, context_import, 1)

    old = """    async def connect(self) -> aiosqlite.Connection:
        db = await aiosqlite.connect(self.path)
        db.row_factory = aiosqlite.Row
        await db.execute("PRAGMA foreign_keys = ON")
        await db.execute("PRAGMA journal_mode = WAL")
        return db"""
    new = """    @asynccontextmanager
    async def connect(self):
        async with aiosqlite.connect(self.path) as db:
            db.row_factory = aiosqlite.Row
            await db.execute("PRAGMA foreign_keys = ON")
            await db.execute("PRAGMA journal_mode = WAL")
            yield db"""

    if old in source:
        source = source.replace(old, new, 1)
    elif new not in source:
        raise RuntimeError("Unexpected Database.connect implementation; refusing unsafe patch")

    source = source.replace(
        "async with await self.connect() as db:",
        "async with self.connect() as db:",
    )
    if "async with await self.connect()" in source:
        raise RuntimeError("Old awaited connection calls remain in app/db.py")
    if "async def connect(self)" not in source or "@asynccontextmanager" not in source:
        raise RuntimeError("SQLite context-manager patch was not applied")
    bad_seed_bindings = "(word, category, difficulty, json.dumps(aliases, ensure_ascii=False), word, category),"
    good_seed_bindings = "(word, category, difficulty, json.dumps(aliases, ensure_ascii=False), word),"
    if bad_seed_bindings in source:
        source = source.replace(bad_seed_bindings, good_seed_bindings, 1)
    elif good_seed_bindings not in source:
        raise RuntimeError("Unexpected word-seed SQL bindings; refusing unsafe patch")

    db_path.write_text(source, encoding="utf-8")

    # The source bundle can contain an older keyboard module; add the two
    # host controls required by the updated game service when they are absent.
    keyboard_path = root / "app" / "keyboards.py"
    keyboard_source = keyboard_path.read_text(encoding="utf-8")
    keyboard_additions = '''

def host_turn_keyboard(bot_username: str, round_id: int) -> InlineKeyboardMarkup:
    bot_url = f"https://t.me/{bot_username}"
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="👁 Показать слово (только ведущему)", callback_data=f"word:show:{round_id}")],
        [InlineKeyboardButton(text="✍️ Заменить слово", url=f"{bot_url}?start=custom_{round_id}")],
        [InlineKeyboardButton(text="📝 Подготовить вопрос", url=f"{bot_url}?start=host_{round_id}")],
    ])


def host_private_keyboard(bot_username: str, round_id: int) -> InlineKeyboardMarkup:
    bot_url = f"https://t.me/{bot_username}"
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✍️ Заменить слово", url=f"{bot_url}?start=custom_{round_id}")],
        [InlineKeyboardButton(text="📝 Подготовить вопрос", url=f"{bot_url}?start=host_{round_id}")],
    ])
'''
    if "def host_turn_keyboard(" not in keyboard_source:
        if "InlineKeyboardMarkup" not in keyboard_source or "InlineKeyboardButton" not in keyboard_source:
            raise RuntimeError("Keyboard module does not import Telegram inline keyboard types")
        keyboard_source += keyboard_additions
    if "def host_private_keyboard(" not in keyboard_source:
        if "def host_turn_keyboard(" in keyboard_source and "host_turn_keyboard" not in keyboard_source:
            raise RuntimeError("Host keyboard patch failed")
        if "def host_private_keyboard(" not in keyboard_source:
            keyboard_source += keyboard_additions[keyboard_additions.find("\\ndef host_private_keyboard("):]
    if "def host_turn_keyboard(" not in keyboard_source or "def host_private_keyboard(" not in keyboard_source:
        raise RuntimeError("Required host keyboard functions are still missing")
    keyboard_path.write_text(keyboard_source, encoding="utf-8")


    test_path = root / "tests" / "test_database.py"
    if test_path.exists():
        test_source = test_path.read_text(encoding="utf-8")
        test_source = test_source.replace(
            "async with await self.db.connect() as conn:",
            "async with self.db.connect() as conn:",
        )
        test_path.write_text(test_source, encoding="utf-8")


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("/app")
    patch_database(target)
    print(f"SQLite connection patch applied in {target}")
