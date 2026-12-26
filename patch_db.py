from __future__ import annotations

import json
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

    # Install a large, diverse word bank without overwriting custom database entries.
    wordbank_json = Path("/tmp/wordbank.json")
    if not wordbank_json.exists():
        raise RuntimeError("Missing /tmp/wordbank.json")
    wordbank = json.loads(wordbank_json.read_text(encoding="utf-8"))
    if len(wordbank) < 5000:
        raise RuntimeError(f"Word bank must contain at least 5000 entries, got {len(wordbank)}")
    words_module = root / "app" / "wordbank.py"
    words_module.write_text(
        "EXTRA_WORDS = " + repr([
            (item["word"], item["category"], item["difficulty"], item.get("aliases", []))
            for item in wordbank
        ]) + chr(10),
        encoding="utf-8",
    )

    bank_import = "from app.wordbank import EXTRA_WORDS"
    if bank_import not in source:
        source = source.replace("DEFAULT_WORDS = [", bank_import + chr(10) + chr(10) + "DEFAULT_WORDS = [", 1)
    if "for word, category, difficulty, aliases in DEFAULT_WORDS + EXTRA_WORDS:" not in source:
        source = source.replace(
            "for word, category, difficulty, aliases in DEFAULT_WORDS:",
            "for word, category, difficulty, aliases in DEFAULT_WORDS + EXTRA_WORDS:",
            1,
        )
    if bank_import not in source or "DEFAULT_WORDS + EXTRA_WORDS" not in source:
        raise RuntimeError("Word bank seed integration failed")

    db_path.write_text(source, encoding="utf-8")

    # The source bundle can contain an older keyboard module; append any
    # missing host-control functions without duplicating existing definitions.
    keyboard_path = root / "app" / "keyboards.py"
    keyboard_source = keyboard_path.read_text(encoding="utf-8")
    if "InlineKeyboardMarkup" not in keyboard_source or "InlineKeyboardButton" not in keyboard_source:
        raise RuntimeError("Keyboard module does not import Telegram inline keyboard types")

    additions = []
    if "def host_turn_keyboard(" not in keyboard_source:
        additions.append("""
def host_turn_keyboard(bot_username: str, round_id: int) -> InlineKeyboardMarkup:
    bot_url = f"https://t.me/{bot_username}"
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="👁 Показать слово (только ведущему)", callback_data=f"word:show:{round_id}")],
        [InlineKeyboardButton(text="✍️ Заменить слово", url=f"{bot_url}?start=custom_{round_id}")],
        [InlineKeyboardButton(text="📝 Подготовить вопрос", url=f"{bot_url}?start=host_{round_id}")],
    ])
""")
    if "def host_private_keyboard(" not in keyboard_source:
        additions.append("""
def host_private_keyboard(bot_username: str, round_id: int) -> InlineKeyboardMarkup:
    bot_url = f"https://t.me/{bot_username}"
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✍️ Заменить слово", url=f"{bot_url}?start=custom_{round_id}")],
        [InlineKeyboardButton(text="📝 Подготовить вопрос", url=f"{bot_url}?start=host_{round_id}")],
    ])
""")
    if additions:
        keyboard_source += chr(10) + (chr(10) * 2).join(additions)
    if "def host_turn_keyboard(" not in keyboard_source or "def host_private_keyboard(" not in keyboard_source:
        raise RuntimeError("Required host keyboard functions are still missing")
    keyboard_path.write_text(keyboard_source, encoding="utf-8")



    # Krokogame gameplay simplification: no host approval, no result disputes,
    # host posts the question/hint in the group, and every correct guess = 1 point.
    group_path = root / "app" / "handlers" / "group.py"
    group_source = group_path.read_text(encoding="utf-8")
    group_source = group_source.replace("from app.keyboards import confirm_keyboard\n", "")
    group_source = group_source.replace(
        '    if not current or current["status"] != "active":\n        return\n',
        '''    if not current:
        return
    if current["status"] == "preparing":
        if current["host_user_id"] != message.from_user.id:
            return
        settings = await db.get_chat(message.chat.id)
        timeout = int(settings["answer_timeout_sec"] if settings else 60)
        aliases = json.loads(current.get("aliases_json") or "[]")
        activated = await db.activate_round(current["id"], message.text.strip(), aliases, timeout)
        if activated:
            await message.reply(
                f"🎯 Вопрос ведущего принят! Раунд начался.\\n"
                f"⏳ Время на ответ: {timeout} секунд. Пишите ответ отдельным сообщением."
            )
        else:
            await message.reply("Не удалось запустить раунд — попробуйте отправить вопрос ещё раз.")
        return
    if current["status"] != "active" or current["host_user_id"] == message.from_user.id:
        return
''', 1)
    group_source = group_source.replace(
        '    manual_mode = bool(settings and settings["answer_mode"] == "host")\n',
        '    manual_mode = False\n', 1)
    group_source = group_source.replace(
        '    if result == "candidate":\n        try:\n            await bot.send_message(\n                current["host_user_id"],\n                f"🔎 Проверка ответа в раунде #{current[\'id\']}\nИгрок: {html.escape(message.from_user.full_name)}\nОтвет: {html.escape(message.text)}",\n                reply_markup=confirm_keyboard("manual", current["id"], message.from_user.id),\n            )\n        except Exception:\n            await message.answer("Ведущий должен открыть личные сообщения с ботом, чтобы подтвердить ответ.")\n        return\n',
        '    if result == "candidate":\n        return\n', 1)
    import re
    candidate_start = group_source.find('    if result == "candidate":')
    candidate_end = group_source.find('    if result == "won":', candidate_start)
    if candidate_start >= 0 and candidate_end > candidate_start:
        candidate_block = "    if result == \"candidate\":" + chr(10) + "        return" + chr(10) + chr(10)
        group_source = group_source[:candidate_start] + candidate_block + group_source[candidate_end:]

    manual_marker = '@router.callback_query(F.data.startswith("manual:"))'
    if manual_marker in group_source:
        manual_start = group_source.index(manual_marker)
        next_callback = group_source.find('@router.callback_query', manual_start + len(manual_marker))
        if next_callback >= 0:
            group_source = group_source[:manual_start] + group_source[next_callback:]

    if "async def dispute_callback" in group_source:
        dispute_start = group_source.rfind("@router.callback_query", 0, group_source.index("async def dispute_callback"))
        group_source = group_source[:dispute_start].rstrip() + chr(10)
    if 'confirm_keyboard' in group_source or 'async def dispute_callback' in group_source:
        raise RuntimeError("Manual answer confirmation or dispute handler remains in group.py")
    if 'current["status"] == "preparing"' not in group_source:
        raise RuntimeError("Host question auto-start patch was not applied")
    group_path.write_text(group_source, encoding="utf-8")

    game_path = root / "app" / "services" / "game.py"
    game_source = game_path.read_text(encoding="utf-8")
    game_source = game_source.replace("host_turn_keyboard, host_private_keyboard, dispute_keyboard, confirm_keyboard", "host_turn_keyboard, host_private_keyboard")
    game_source = game_source.replace('        parse_mode="HTML",\n        reply_markup=dispute_keyboard(round_id),\n', '        parse_mode="HTML",\n')
    game_source = game_source.replace("Придумайте вопрос, ответом на который будет это слово. ", "Напишите вопрос или первую подсказку прямо в игровом чате. ")
    game_path.write_text(game_source, encoding="utf-8")

    keyboard_path = root / "app" / "keyboards.py"
    keyboard_source = keyboard_path.read_text(encoding="utf-8")
    keyboard_source = keyboard_source.replace(
        '[InlineKeyboardButton(text="📝 Подготовить вопрос", url=f"{bot_url}?start=host_{round_id}")],\n',
        '')
    keyboard_source = keyboard_source.replace(
        '[InlineKeyboardButton(\n            text="📝 Подготовить вопрос",\n            url=f"{bot_url}?start=host_{round_id}",\n        )],\n',
        '')
    keyboard_source = keyboard_source.replace(
        '        [InlineKeyboardButton(text="⚖️ Спорные ситуации", callback_data=f"admin:disputes:{chat_id}")],\n',
        '')
    keyboard_path.write_text(keyboard_source, encoding="utf-8")

    db_path = root / "app" / "db.py"
    db_source = db_path.read_text(encoding="utf-8")
    db_source = db_source.replace(
        'manual_mode = bool(chat_row and chat_row["answer_mode"] == "host")',
        'manual_mode = False', 1)
    db_source = db_source.replace(
        'points = int(chat["points_per_win"] if chat else 10)',
        'points = 1', 1)
    db_source = db_source.replace(
        'tournament_points = int(tournament["points_per_win"])',
        'tournament_points = 1', 1)
    db_source = db_source.replace(
        'general_points = int(chat["points_per_win"] if chat else 10)',
        'general_points = 1', 1)
    db_source = db_source.replace(
        'tournament_points = int(tournament["points_per_win"])',
        'tournament_points = 1', 1)
    db_path.write_text(db_source, encoding="utf-8")

    texts_path = root / "app" / "texts.py"
    texts_source = texts_path.read_text(encoding="utf-8")
    texts_source = texts_source.replace(
        "Ведущий придумывает вопрос или подсказку, ответом на которые будет загаданное слово, и публикует их в группе.",
        "Ведущий пишет вопрос или подсказку прямо в группе. Бот автоматически запускает раунд.")
    texts_source = texts_source.replace(
        "При автоматической проверке побеждает первый участник, чей ответ совпал с загаданным словом или добавленным вариантом. В режиме проверки ведущим ответ подтверждает ведущий. Победитель получает очки и становится следующим ведущим.",
        "Бот автоматически проверяет ответы. Первый правильный ответ приносит ровно 1 балл в рейтинг и право стать следующим ведущим.")
    texts_source = texts_source.replace(
        "После завершения раунда результат можно оспорить кнопкой «Оспорить результат». Решение принимает администратор. ",
        "")
    texts_source = texts_source.replace(
        "На ответ даётся время, установленное администрацией группы. За победу начисляются очки общего рейтинга; во время активного турнира также начисляются турнирные очки.",
        "На ответ даётся время, установленное администрацией группы. За каждый правильный ответ начисляется ровно 1 балл в общий рейтинг и, при активном турнире, 1 балл в турнирный рейтинг.")
    texts_path.write_text(texts_source, encoding="utf-8")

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
