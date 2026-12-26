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
    if len(wordbank) < 2500:
        raise RuntimeError(f"Word bank must contain at least 2500 entries, got {len(wordbank)}")
    extra_words = [
        (item["word"], item["category"], item["difficulty"], item.get("aliases", []))
        for item in wordbank
    ]
    allowed_multiword = [
        item["word"] for item in wordbank
        if len(item["word"].strip().split()) > 1
    ]
    words_module = root / "app" / "wordbank.py"
    words_module.write_text(
        "EXTRA_WORDS = " + repr(extra_words) + chr(10)
        + "ALLOWED_MULTIWORD_WORDS = " + repr(allowed_multiword) + chr(10),
        encoding="utf-8",
    )

    bank_import = "from app.wordbank import EXTRA_WORDS, ALLOWED_MULTIWORD_WORDS"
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

    if "import logging" not in source:
        if "import json" not in source:
            raise RuntimeError("Could not add logging import for dictionary startup stats")
        source = source.replace("import json", "import json" + chr(10) + "import logging", 1)

    seed_end = """                )
            await db.commit()

    async def register_chat"""
    seed_replacement = """                )
            allowed_phrases = {value.casefold() for value in ALLOWED_MULTIWORD_WORDS}
            phrase_cur = await db.execute(
                "SELECT id, word FROM words WHERE instr(trim(word), ' ') > 0"
            )
            phrase_rows = await phrase_cur.fetchall()
            stale_phrase_ids = [
                (int(row["id"]),) for row in phrase_rows
                if row["word"].strip().casefold() not in allowed_phrases
            ]
            if stale_phrase_ids:
                await db.executemany("DELETE FROM words WHERE id=?", stale_phrase_ids)

            # Reclassify legacy entries that were previously stored in "Разное"
            # so each curated theme reaches its intended size in the persistent DB.
            curated_word_meta = {}
            canonical_by_key = {}
            for word, category, difficulty, _aliases in EXTRA_WORDS:
                key = " ".join(
                    word.strip().casefold().replace("ё", "е")
                    .replace("-", " ").replace("—", " ").replace("–", " ")
                    .replace("_", " ").split()
                )
                curated_word_meta[key] = (category, difficulty)
                canonical_by_key[key] = word

            existing_words_cur = await db.execute("SELECT id, word FROM words ORDER BY id")
            existing_words = await existing_words_cur.fetchall()
            grouped_words = {}
            for existing in existing_words:
                key = " ".join(
                    existing["word"].strip().casefold().replace("ё", "е")
                    .replace("-", " ").replace("—", " ").replace("–", " ")
                    .replace("_", " ").split()
                )
                grouped_words.setdefault(key, []).append(existing)

            category_updates = []
            duplicate_ids = []
            for key, rows in grouped_words.items():
                canonical = canonical_by_key.get(key)
                keeper = next((row for row in rows if row["word"] == canonical), rows[0])
                duplicate_ids.extend(
                    (int(row["id"]),) for row in rows if int(row["id"]) != int(keeper["id"])
                )
                meta = curated_word_meta.get(key)
                if meta:
                    category_updates.append((meta[0], meta[1], int(keeper["id"])))
            if duplicate_ids:
                await db.executemany("DELETE FROM words WHERE id=?", duplicate_ids)
            if category_updates:
                await db.executemany(
                    "UPDATE words SET category=?, difficulty=? WHERE id=?",
                    category_updates,
                )

            await db.execute("UPDATE words SET category=TRIM(category)")
            await db.execute("UPDATE words SET category='Спорт' WHERE category='Спорт и игры'")
            allowed_categories = [
                "Животные", "Еда", "География", "Города и страны", "Природа",
                "Профессии", "Техника", "Транспорт", "Спорт", "Музыка",
                "Искусство", "Космос", "Наука", "Предметы", "Эмоции и понятия",
                "Развлечения", "Разное",
            ]
            category_slots = ",".join("?" for _ in allowed_categories)
            await db.execute(
                "UPDATE words SET category='Разное' WHERE category NOT IN (" + category_slots + ")",
                allowed_categories,
            )
            count_cur = await db.execute("SELECT COUNT(*) FROM words WHERE active=1")
            word_count = int((await count_cur.fetchone())[0])
            category_cur = await db.execute(
                "SELECT COUNT(DISTINCT category) FROM words WHERE active=1"
            )
            category_count = int((await category_cur.fetchone())[0])
            theme_cur = await db.execute(
                "SELECT category, COUNT(*) AS word_count FROM words WHERE active=1 "
                "GROUP BY category ORDER BY category"
            )
            theme_rows = await theme_cur.fetchall()
            theme_summary = ", ".join(
                f"{row['category']}={row['word_count']}" for row in theme_rows
            )
            phrase_cur = await db.execute(
                "SELECT COUNT(*) FROM words WHERE active=1 AND instr(trim(word), ' ') > 0"
            )
            phrase_count = int((await phrase_cur.fetchone())[0])
            logging.info(
                "Krokogame word bank ready: %s active words in %s categories; %s curated phrases",
                word_count, category_count, phrase_count
            )
            logging.info("Krokogame theme counts: %s", theme_summary)

            # Seed authored offline questions, then give every remaining library
            # word a clearly marked host prompt scaffold.
            from app.questionbank import QUESTION_BANK
            curated_words = set()
            for entry in QUESTION_BANK:
                cur = await db.execute(
                    "SELECT id FROM words WHERE active=1 AND lower(word)=lower(?) LIMIT 1",
                    (entry["word"],),
                )
                word_row = await cur.fetchone()
                if not word_row:
                    logging.warning("Question bank word is not in dictionary: %s", entry["word"])
                    continue
                word_id = int(word_row["id"])
                curated_words.add(word_id)
                for q in entry.get("questions", []):
                    await db.execute(
                        "INSERT OR IGNORE INTO word_questions "
                        "(word_id,question_text,hint_text,difficulty,source) VALUES(?,?,?,?, 'curated')",
                        (word_id, q["text"], q.get("hint", ""), q.get("difficulty", "medium")),
                    )
                await db.execute(
                    "DELETE FROM word_questions WHERE word_id=? AND source='template'",
                    (word_id,),
                )

            question_templates = {
                "Животные": [
                    ("Какое животное [добавьте одну узнаваемую особенность, среду обитания или поведение]?", "Опишите место обитания, питание, внешний вид или необычную повадку."),
                    ("Кого можно описать так: [укажите характерную повадку или особенность внешности]?", "Назовите один интересный факт, не произнося название животного."),
                    ("Какое животное [опишите, как оно передвигается, добывает пищу или защищается]?", "Подсказку можно построить через движение, питание или защиту."),
                ],
                "Еда": [
                    ("Какое блюдо или продукт [добавьте ингредиент, способ приготовления или вкус]?", "Подскажите основной ингредиент, способ приготовления или в какой ситуации это едят."),
                    ("Что можно описать так: [назовите вкус, текстуру или главный ингредиент]?", "Скажите, сладкое это, солёное, горячее или холодное, и с чем обычно подают."),
                    ("Какое блюдо готовят или подают, когда [опишите типичный случай или способ приготовления]?", "Можно подсказать кухню, основные продукты или способ подачи."),
                ],
                "География": [
                    ("Какой географический объект [добавьте расположение или природную особенность]?", "Опишите форму, расположение, происхождение или природное явление."),
                    ("Что на карте можно узнать по такому описанию: [укажите форму, размер или соседние объекты]?", "Подсказка может быть о рельефе, воде, границах или климате."),
                    ("Как называется место, где [опишите природный процесс или характерный ландшафт]?", "Добавьте одну географическую особенность, не называя сам объект."),
                ],
                "Города и страны": [
                    ("Какой город или страна [добавьте известный ориентир, традицию или расположение]?", "Назовите достопримечательность, регион, язык или характерную традицию, не раскрывая название."),
                    ("Где находится место, которое можно описать так: [укажите известную достопримечательность или особенность]?", "Используйте архитектуру, климат, кухню или географию."),
                    ("Какой город или государство известно тем, что [добавьте культурный, исторический или географический факт]?", "Можно дать ориентир через соседние страны или знаменитый объект."),
                ],
                "Природа": [
                    ("Какое растение или природное явление [добавьте внешнюю особенность или условия появления]?", "Опишите внешний вид, сезон, место произрастания или условия возникновения."),
                    ("Что в природе можно узнать по признаку: [укажите цвет, форму, запах или сезон]?", "Используйте один заметный визуальный или сезонный признак."),
                    ("Как называется природный объект, который [опишите, где встречается и чем отличается]?", "Подсказка может быть о среде, росте, погоде или природном процессе."),
                ],
                "Профессии": [
                    ("Как называется специалист, который [опишите его основную работу, не называя профессию]?", "Подскажите, с чем работает этот человек и какую задачу решает."),
                    ("К кому обращаются, когда нужно [назовите задачу или проблему, которую решает специалист]?", "Опишите рабочий инструмент, место работы или результат труда."),
                    ("Кто по роду занятий отвечает за [опишите конкретную обязанность]?", "Можно подсказать, где работает этот человек и кому помогает."),
                ],
                "Техника": [
                    ("Какое устройство [объясните, что оно делает и где применяется]?", "Опишите назначение, принцип работы или ситуацию, в которой его используют."),
                    ("Что помогает выполнить задачу [опишите функцию устройства без его названия]?", "Подскажите, какие данные оно получает или какой результат выдаёт."),
                    ("Как называется прибор или устройство, которое используют, чтобы [укажите практическую задачу]?", "Можно подсказать, где его можно встретить: дома, в студии, лаборатории или на производстве."),
                ],
                "Транспорт": [
                    ("Какой вид транспорта [опишите среду передвижения или назначение]?", "Подскажите, по чему или где он движется и для чего нужен."),
                    ("На чём можно добраться, если [опишите условия маршрута или тип поверхности]?", "Используйте скорость, вместимость, способ движения или среду."),
                    ("Как называется транспорт, который предназначен для [опишите задачу или условия поездки]?", "Можно подсказать, передвигается ли он по земле, воде или воздуху."),
                ],
                "Спорт": [
                    ("В каком виде спорта [опишите цель и основные действия участников]?", "Опишите инвентарь, правила, площадку или главный способ набрать очки."),
                    ("Как называется дисциплина, в которой спортсмены [опишите ключевое действие или соревнование]?", "Подскажите, где проходит состязание и что нужно сделать для победы."),
                    ("В каком соревновании используют [назовите инвентарь или характерное движение]?", "Можно подсказать количество игроков, правила или тип площадки."),
                ],
                "Музыка": [
                    ("Какой музыкальный инструмент [опишите звучание, способ игры или семейство]?", "Подскажите, чем извлекают звук и где можно услышать этот инструмент."),
                    ("На чём играют, если звук получают [опишите способ: щипком, смычком, ударом или дыханием]?", "Назовите тембр, количество струн или способ исполнения."),
                    ("Какой инструмент можно узнать по [опишите форму, звучание или характерную деталь]?", "Подсказка может быть связана с оркестром, народной музыкой или жанром."),
                ],
                "Искусство": [
                    ("Какой вид искусства или художественная техника [опишите материал или способ создания]?", "Расскажите, из чего и каким способом создают такую работу."),
                    ("Как называется работа, которую создают с помощью [назовите материал, инструмент или приём]?", "Можно подсказать, где такую работу показывают или используют."),
                    ("Какой художественный жанр или приём узнают по [опишите внешний вид или технику]?", "Подсказка может касаться цвета, композиции, материала или поверхности."),
                ],
                "Космос": [
                    ("Какой объект космоса [опишите его свойства, движение или излучение]?", "Подскажите, где он находится и чем интересен астрономам."),
                    ("Что можно встретить за пределами Земли, если [опишите характерный признак или явление]?", "Используйте орбиту, состав, светимость или связь с другими объектами."),
                    ("Как называется небесный объект, который [добавьте характерное движение или свойство]?", "Можно дать подсказку через планету, звезду, галактику или космическое явление."),
                ],
                "Наука": [
                    ("Какое научное явление или понятие [опишите его действие или применение]?", "Добавьте пример из лаборатории, природы или повседневной жизни."),
                    ("Как называется процесс, при котором [опишите результат или условие]?", "Подсказку можно связать с биологией, физикой, химией или математикой."),
                    ("Какое понятие помогает объяснить [назовите наблюдаемое явление или закономерность]?", "Опишите, что происходит, но не называйте термин."),
                ],
                "Предметы": [
                    ("Какой предмет [опишите назначение, форму или место применения]?", "Подскажите, для чего он нужен, из чего сделан или где обычно лежит."),
                    ("Что обычно берут, чтобы [опишите бытовую задачу или действие]?", "Можно подсказать размер, материал или место, где это используют."),
                    ("Как называется вещь, которая помогает [укажите конкретное действие или назначение]?", "Опишите одну характерную деталь, не произнося название."),
                ],
                "Эмоции и понятия": [
                    ("Как называется чувство или понятие, которое [опишите ситуацию или проявление]?", "Опишите, что человек чувствует или как это понятие проявляется в жизни."),
                    ("Как можно назвать состояние, когда человек [опишите переживание или реакцию]?", "Приведите жизненную ситуацию, в которой возникает это чувство."),
                    ("Какое понятие описывает ситуацию, в которой [опишите внутреннее состояние или отношение]?", "Подсказка может быть о мыслях, эмоциях или взаимодействии людей."),
                ],
                "Развлечения": [
                    ("Какое развлечение или игра [опишите правила или формат участия]?", "Расскажите, что делают участники и как обычно проходит такое занятие."),
                    ("Как называется занятие, в котором участники [опишите действие, цель или правила]?", "Можно подсказать место, инвентарь или число игроков."),
                    ("Что выбирают для досуга, если хочется [опишите цель: посоревноваться, выступить, разгадать или повеселиться]?", "Добавьте одну узнаваемую деталь формата."),
                ],
                "Разное": [
                    ("Что это за предмет, явление или понятие, которое [добавьте характерную функцию или признак]?", "Выберите один конкретный признак, назначение или пример применения."),
                    ("Как можно назвать то, что [опишите характерное действие, свойство или применение]?", "Подсказку можно связать с внешним видом, функцией или ситуацией."),
                    ("Что объединяет описание: [назовите место, назначение и один отличительный признак]?", "Постройте подсказку вокруг одного понятного факта, не называя ответ."),
                ],
            }
            words_cur = await db.execute(
                "SELECT w.id,w.category FROM words w WHERE w.active=1 "
                "AND NOT EXISTS (SELECT 1 FROM word_questions q WHERE q.word_id=w.id AND q.active=1 AND q.source='curated')"
            )
            for word_row in await words_cur.fetchall():
                templates = question_templates.get(
                    word_row["category"], question_templates["Разное"]
                )
                for template_text, template_hint in templates:
                    await db.execute(
                        "INSERT OR IGNORE INTO word_questions "
                        "(word_id,question_text,hint_text,difficulty,source) VALUES(?,?,?,'medium','template')",
                        (int(word_row["id"]), template_text, template_hint),
                    )

            question_count_cur = await db.execute(
                "SELECT COUNT(*) FROM word_questions WHERE active=1"
            )
            question_count = int((await question_count_cur.fetchone())[0])
            curated_count_cur = await db.execute(
                "SELECT COUNT(*) FROM word_questions WHERE active=1 AND source='curated'"
            )
            curated_count = int((await curated_count_cur.fetchone())[0])
            template_count_cur = await db.execute(
                "SELECT COUNT(*) FROM word_questions WHERE active=1 AND source='template'"
            )
            template_count = int((await template_count_cur.fetchone())[0])
            logging.info(
                "Krokogame host questions ready: %s total, %s authored, %s templates for all dictionary words",
                question_count, curated_count, template_count
            )
            await db.commit()

    async def register_chat"""
    if seed_end not in source:
        raise RuntimeError("Could not locate exact word seeding block for phrase cleanup")
    source = source.replace(seed_end, seed_replacement, 1)

    schema_old = """CREATE TABLE IF NOT EXISTS words (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    word TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'Общее',
    difficulty TEXT NOT NULL DEFAULT 'medium',
    aliases_json TEXT NOT NULL DEFAULT '[]',
    active INTEGER NOT NULL DEFAULT 1
);"""
    schema_new = schema_old + """
CREATE TABLE IF NOT EXISTS word_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    word_id INTEGER NOT NULL REFERENCES words(id) ON DELETE CASCADE,
    used_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_word_history_recent ON word_history(id DESC);"""
    if schema_old in source:
        source = source.replace(schema_old, schema_new, 1)
    elif "CREATE TABLE IF NOT EXISTS word_history" not in source:
        raise RuntimeError("Could not add the word history table")

    random_old = """    async def random_word(self, category: str | None = None) -> dict[str, Any] | None:
        async with self.connect() as db:
            if category:
                cur = await db.execute(
                    "SELECT * FROM words WHERE active=1 AND category=? ORDER BY RANDOM() LIMIT 1",
                    (category,),
                )
            else:
                cur = await db.execute("SELECT * FROM words WHERE active=1 ORDER BY RANDOM() LIMIT 1")
            row = await cur.fetchone()
            if not row:
                return None
            result = dict(row)
            result["aliases"] = json.loads(result.pop("aliases_json"))
            return result"""
    random_new = """    async def random_word(self, category: str | None = None) -> dict[str, Any] | None:
        async with self.connect() as db:
            recent_limit = 60
            if category:
                selected_category = category
            else:
                category_cur = await db.execute(
                    "SELECT category FROM words WHERE active=1 GROUP BY category ORDER BY RANDOM() LIMIT 1"
                )
                category_row = await category_cur.fetchone()
                if not category_row:
                    return None
                selected_category = category_row["category"]

            cur = await db.execute(
                "SELECT * FROM words WHERE active=1 AND category=? "
                "AND id NOT IN (SELECT word_id FROM word_history ORDER BY id DESC LIMIT ?) "
                "ORDER BY RANDOM() LIMIT 1",
                (selected_category, recent_limit),
            )
            row = await cur.fetchone()
            if not row:
                cur = await db.execute(
                    "SELECT * FROM words WHERE active=1 AND category=? ORDER BY RANDOM() LIMIT 1",
                    (selected_category,),
                )
                row = await cur.fetchone()
            if not row:
                return None

            await db.execute(
                "INSERT INTO word_history(word_id, used_at) VALUES(?,?)",
                (row["id"], time.time()),
            )
            await db.execute(
                "DELETE FROM word_history WHERE id NOT IN "
                "(SELECT id FROM word_history ORDER BY id DESC LIMIT 1000)"
            )
            await db.commit()

            result = dict(row)
            result["aliases"] = json.loads(result.pop("aliases_json"))
            return result"""
    if random_old in source:
        source = source.replace(random_old, random_new, 1)
    elif "recent_limit = 60" not in source:
        raise RuntimeError("Could not patch random_word selection")
    if "ALLOWED_MULTIWORD_WORDS" not in source or "word_history" not in source or "recent_limit = 60" not in source:
        raise RuntimeError("Word bank cleanup/randomization patch incomplete")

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
        timeout = 180  # Fixed round duration: 3 minutes.
        aliases = json.loads(current.get("aliases_json") or "[]")
        activated = await db.activate_round(current["id"], message.text.strip(), aliases, timeout)
        if activated:
            await message.reply(
                f"🎯 Вопрос ведущего принят! Раунд начался.\\n"
                "⏳ На ответ даётся 3 минуты. Пишите ответ отдельным сообщением."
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
    if 'timeout = 180  # Fixed round duration: 3 minutes.' not in group_source:
        raise RuntimeError("Three-minute round timer patch was not applied")
    if "На ответ даётся 3 минуты." not in group_source:
        raise RuntimeError("Three-minute timer message was not applied")
    for index, line in enumerate(group_source.splitlines()):
        if "word:show" in line or "send_message(" in line:
            print(f"KROKOGAME DM-AUDIT group.py:{index+1}: " + " | ".join(group_source.splitlines()[max(0,index-2):index+6]))
    group_path.write_text(group_source, encoding="utf-8")

    game_path = root / "app" / "services" / "game.py"
    game_source = game_path.read_text(encoding="utf-8")
    game_source = game_source.replace("host_turn_keyboard, host_private_keyboard, dispute_keyboard, confirm_keyboard", "host_turn_keyboard, host_private_keyboard")
    game_source = game_source.replace('        parse_mode="HTML",\n        reply_markup=dispute_keyboard(round_id),\n', '        parse_mode="HTML",\n')
    game_source = game_source.replace("Придумайте вопрос, ответом на который будет это слово. ", "Напишите вопрос или первую подсказку прямо в игровом чате. ")
    # Do not send an automatic round-control DM to the host. The group message
    # already contains popup controls for showing the secret and choosing a word.
    removed_host_dm = 0
    while "host_private_keyboard(" in game_source:
        keyboard_at = game_source.find("host_private_keyboard(")
        call_candidates = [
            game_source.rfind(token, 0, keyboard_at)
            for token in (
                "await bot.send_message(",
                "await message.bot.send_message(",
                "await callback.bot.send_message(",
            )
        ]
        call_candidates = [value for value in call_candidates if value >= 0]
        if not call_candidates:
            break
        call_at = max(call_candidates)
        line_start = game_source.rfind("\\n", 0, call_at) + 1
        open_at = game_source.find("(", call_at)
        depth = 0
        quote = None
        escaped = False
        end_at = None
        for pos in range(open_at, len(game_source)):
            char = game_source[pos]
            if quote:
                if escaped:
                    escaped = False
                elif char == "\\\\":
                    escaped = True
                elif char == quote:
                    quote = None
                continue
            if char in ("'", '"'):
                quote = char
            elif char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if depth == 0:
                    end_at = pos + 1
                    break
        if end_at is None:
            raise RuntimeError("Could not safely remove host private keyboard message")
        indent = game_source[line_start:call_at]
        game_source = game_source[:line_start] + indent + "pass" + game_source[end_at:]
        removed_host_dm += 1
    if removed_host_dm:
        print(f"Krokogame private round-control messages removed: {removed_host_dm}")
    for index, line in enumerate(game_source.splitlines()):
        if "send_message(" in line:
            print(f"KROKOGAME DM-AUDIT game.py:{index+1}: " + " | ".join(game_source.splitlines()[max(0,index-2):index+7]))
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



def once(s, old, new, label):
    if s.count(old) != 1:
        raise RuntimeError(f"{label}: expected one match, got {s.count(old)}")
    return s.replace(old, new, 1)

def patch_features(root):
    questionbank_path = Path("/tmp/questionbank.json")
    if not questionbank_path.exists():
        raise RuntimeError("Missing /tmp/questionbank.json")
    question_bank = json.loads(questionbank_path.read_text(encoding="utf-8"))
    if len(question_bank) < 100:
        raise RuntimeError(f"Question bank must contain at least 100 curated words, got {len(question_bank)}")
    question_module = root / "app" / "questionbank.py"
    question_module.write_text(
        "QUESTION_BANK = " + repr(question_bank) + chr(10),
        encoding="utf-8",
    )
    p = root/'app/db.py'; s = p.read_text(encoding='utf-8')
    s = once(s, '            await db.executescript(SCHEMA)\n', '''            await db.executescript(SCHEMA)
            await db.execute("CREATE TABLE IF NOT EXISTS word_history (id INTEGER PRIMARY KEY AUTOINCREMENT, word_id INTEGER NOT NULL REFERENCES words(id) ON DELETE CASCADE, used_at REAL NOT NULL)")
            await db.execute("CREATE INDEX IF NOT EXISTS idx_word_history_recent ON word_history(id DESC)")
            await db.execute("""CREATE TABLE IF NOT EXISTS round_word_navigation (
                round_id INTEGER NOT NULL REFERENCES rounds(id) ON DELETE CASCADE,
                position INTEGER NOT NULL,
                word TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'Разное',
                aliases_json TEXT NOT NULL DEFAULT '[]',
                PRIMARY KEY(round_id, position))""")
            await db.execute("""CREATE TABLE IF NOT EXISTS round_word_navigation_state (
                round_id INTEGER PRIMARY KEY REFERENCES rounds(id) ON DELETE CASCADE,
                position INTEGER NOT NULL DEFAULT 0)""")
            await db.execute("""CREATE TABLE IF NOT EXISTS tournament_bans (
                tournament_id INTEGER NOT NULL REFERENCES tournaments(id) ON DELETE CASCADE,
                user_id INTEGER NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
                banned_by INTEGER NOT NULL, banned_at REAL NOT NULL,
                PRIMARY KEY(tournament_id,user_id))""")
            round_columns = await db.execute("PRAGMA table_info(rounds)")
            column_names = {row["name"] for row in await round_columns.fetchall()}
            if "category" not in column_names:
                await db.execute("ALTER TABLE rounds ADD COLUMN category TEXT NOT NULL DEFAULT 'Разное'")
            await db.execute("""CREATE TABLE IF NOT EXISTS word_questions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                word_id INTEGER NOT NULL REFERENCES words(id) ON DELETE CASCADE,
                question_text TEXT NOT NULL,
                hint_text TEXT NOT NULL DEFAULT '',
                difficulty TEXT NOT NULL DEFAULT 'medium',
                source TEXT NOT NULL DEFAULT 'curated',
                use_count INTEGER NOT NULL DEFAULT 0,
                last_used_at REAL,
                active INTEGER NOT NULL DEFAULT 1,
                UNIQUE(word_id, question_text)
            )""")
            await db.execute("CREATE INDEX IF NOT EXISTS idx_word_questions_rotation ON word_questions(word_id,active,use_count,last_used_at)")
''', 'db migrations')
    s = once(s, '''            await db.execute("UPDATE rounds SET word=?,answer=?,aliases_json=? WHERE id=? AND status='preparing'",
                             (word, word, json.dumps(aliases or [], ensure_ascii=False), round_id))
            await db.commit()
''', '''            await db.execute("UPDATE rounds SET word=?,answer=?,aliases_json=? WHERE id=? AND status='preparing'",
                             (word, word, json.dumps(aliases or [], ensure_ascii=False), round_id))
            cur = await db.execute("SELECT id FROM words WHERE active=1 AND lower(word)=lower(?) LIMIT 1", (word,))
            word_row = await cur.fetchone()
            if word_row:
                await db.execute("DELETE FROM word_history WHERE word_id=?", (word_row["id"],))
                await db.execute("INSERT INTO word_history(word_id,used_at) VALUES(?,?)", (word_row["id"], time.time()))
                await db.execute("DELETE FROM word_history WHERE id NOT IN (SELECT id FROM word_history ORDER BY id DESC LIMIT 1000)")
            await db.commit()
''', 'word history update')
    s = once(s, '''            tournament = await cur.fetchone()
            # A late answer after the tournament deadline only affects the permanent chat rating.
            if tournament:
''', '''            tournament = await cur.fetchone()
            if tournament:
                ban_cur = await db.execute("SELECT 1 FROM tournament_bans WHERE tournament_id=? AND user_id=?", (tid, user_id))
                if await ban_cur.fetchone():
                    tournament = None
            # A late answer after the tournament deadline only affects the permanent chat rating.
            if tournament:
''', 'tournament ban scoring')
    methods = '''

    async def adjacent_library_word(self, round_id: int, direction: int) -> dict[str, Any] | None:
        """Back restores the previous word; Next picks a random word in the next theme."""
        if direction not in (-1, 1):
            raise ValueError("direction must be -1 or 1")

        async with self.connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            cur = await db.execute(
                "SELECT word,status,category,aliases_json FROM rounds WHERE id=?",
                (round_id,),
            )
            current = await cur.fetchone()
            if not current or current["status"] != "preparing":
                await db.rollback()
                return None

            cur = await db.execute(
                "SELECT position FROM round_word_navigation_state WHERE round_id=?",
                (round_id,),
            )
            state = await cur.fetchone()
            if not state:
                # The original word is the first point in this round's own history.
                await db.execute(
                    "INSERT OR IGNORE INTO round_word_navigation "
                    "(round_id,position,word,category,aliases_json) VALUES(?,?,?,?,?)",
                    (round_id, 0, current["word"],
                     (current["category"] or "Разное"),
                     current["aliases_json"] or "[]"),
                )
                await db.execute(
                    "INSERT OR REPLACE INTO round_word_navigation_state(round_id,position) VALUES(?,0)",
                    (round_id,),
                )
                position = 0
            else:
                position = int(state["position"])

            target_position = position - 1
            if direction == -1:
                cur = await db.execute(
                    "SELECT word,category,aliases_json FROM round_word_navigation "
                    "WHERE round_id=? AND position=?",
                    (round_id, target_position),
                )
                target = await cur.fetchone()
                if not target:
                    await db.rollback()
                    return None
            else:
                # Every Forward press advances one theme and draws a fresh random word.
                cur = await db.execute(
                    "SELECT category FROM words WHERE active=1 "
                    "GROUP BY category ORDER BY category COLLATE NOCASE"
                )
                categories = [row["category"] for row in await cur.fetchall()]
                if not categories:
                    await db.rollback()
                    return None

                cur = await db.execute(
                    "SELECT category FROM words WHERE active=1 AND lower(word)=lower(?) LIMIT 1",
                    (current["word"] or "",),
                )
                current_word_row = await cur.fetchone()
                current_category = (
                    current_word_row["category"] if current_word_row
                    else ((current["category"] or "").strip() or categories[0])
                )
                category_index = next(
                    (i for i, value in enumerate(categories)
                     if value.casefold() == current_category.casefold()),
                    -1,
                )
                next_category = categories[(category_index + 1) % len(categories)]

                cur = await db.execute(
                    "SELECT word,category,aliases_json FROM words "
                    "WHERE active=1 AND category=? ORDER BY RANDOM() LIMIT 1",
                    (next_category,),
                )
                target = await cur.fetchone()
                if not target:
                    await db.rollback()
                    return None

                # If Forward is pressed after Back, replace the abandoned branch
                # with the newly drawn word from the next theme.
                target_position = position + 1
                await db.execute(
                    "DELETE FROM round_word_navigation WHERE round_id=? AND position>?",
                    (round_id, position),
                )
                await db.execute(
                    "INSERT INTO round_word_navigation "
                    "(round_id,position,word,category,aliases_json) VALUES(?,?,?,?,?)",
                    (round_id, target_position, target["word"],
                     target["category"], target["aliases_json"] or "[]"),
                )

            await db.execute(
                "UPDATE round_word_navigation_state SET position=? WHERE round_id=?",
                (target_position, round_id),
            )
            await db.commit()

            out = dict(target)
            out["aliases"] = json.loads(out.pop("aliases_json") or "[]")
            return out

    async def set_library_round_word(self, round_id: int, word: str, category: str, aliases: list[str] | None = None) -> bool:
        async with self.connect() as db:
            cur = await db.execute(
                "UPDATE rounds SET word=?,answer=?,aliases_json=?,category=? "
                "WHERE id=? AND status='preparing'",
                (word, word, json.dumps(aliases or [], ensure_ascii=False), category, round_id),
            )
            if cur.rowcount != 1:
                await db.rollback()
                return False
            cur = await db.execute("SELECT id FROM words WHERE active=1 AND lower(word)=lower(?) LIMIT 1", (word,))
            word_row = await cur.fetchone()
            if word_row:
                await db.execute("DELETE FROM word_history WHERE word_id=?", (word_row["id"],))
                await db.execute("INSERT INTO word_history(word_id,used_at) VALUES(?,?)", (word_row["id"], time.time()))
                await db.execute("DELETE FROM word_history WHERE id NOT IN (SELECT id FROM word_history ORDER BY id DESC LIMIT 1000)")
            await db.commit()
            return True

    async def is_tournament_banned(self, tournament_id: int, user_id: int) -> bool:
        async with self.connect() as db:
            cur = await db.execute("SELECT 1 FROM tournament_bans WHERE tournament_id=? AND user_id=?", (tournament_id,user_id))
            return bool(await cur.fetchone())

    async def tournament_participants(self, tournament_id: int) -> list[dict[str, Any]]:
        async with self.connect() as db:
            cur = await db.execute(
                "SELECT u.user_id,u.full_name,u.username,COALESCE(s.points,0) points,CASE WHEN b.user_id IS NULL THEN 0 ELSE 1 END is_banned "
                "FROM (SELECT user_id FROM tournament_participants WHERE tournament_id=? UNION SELECT user_id FROM tournament_bans WHERE tournament_id=?) p "
                "JOIN users u ON u.user_id=p.user_id LEFT JOIN tournament_scores s ON s.tournament_id=? AND s.user_id=u.user_id "
                "LEFT JOIN tournament_bans b ON b.tournament_id=? AND b.user_id=u.user_id ORDER BY is_banned DESC,u.full_name COLLATE NOCASE",
                (tournament_id,)*4)
            return [dict(r) for r in await cur.fetchall()]

    async def toggle_tournament_ban(self, tournament_id: int, chat_id: int, user_id: int, admin_id: int) -> bool | None:
        async with self.connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            cur = await db.execute("SELECT id FROM tournaments WHERE id=? AND chat_id=? AND status IN ('scheduled','registration','active')", (tournament_id,chat_id))
            if not await cur.fetchone(): await db.rollback(); return None
            cur = await db.execute("SELECT 1 FROM tournament_bans WHERE tournament_id=? AND user_id=?", (tournament_id,user_id))
            if await cur.fetchone():
                await db.execute("DELETE FROM tournament_bans WHERE tournament_id=? AND user_id=?", (tournament_id,user_id)); banned=False
            else:
                await db.execute("INSERT INTO tournament_bans(tournament_id,user_id,banned_by,banned_at) VALUES(?,?,?,?)", (tournament_id,user_id,admin_id,time.time()))
                await db.execute("DELETE FROM tournament_scores WHERE tournament_id=? AND user_id=?", (tournament_id,user_id))
                await db.execute("DELETE FROM tournament_participants WHERE tournament_id=? AND user_id=?", (tournament_id,user_id)); banned=True
            await db.commit(); return banned

    async def cancel_tournament(self, tournament_id: int, chat_id: int) -> dict[str, Any] | None:
        async with self.connect() as db:
            cur = await db.execute("SELECT * FROM tournaments WHERE id=? AND chat_id=? AND status IN ('scheduled','registration','active')", (tournament_id,chat_id))
            row = await cur.fetchone()
            if not row: return None
            await db.execute("UPDATE tournaments SET status='cancelled' WHERE id=?", (tournament_id,))
            await db.commit(); return dict(row)

    async def next_host_question(self, round_id: int) -> dict[str, Any] | None:
        async with self.connect() as db:
            cur = await db.execute(
                "SELECT r.word,r.category,r.status,w.id AS word_id,w.category AS word_category "
                "FROM rounds r LEFT JOIN words w ON lower(w.word)=lower(r.word) AND w.active=1 "
                "WHERE r.id=?",
                (round_id,),
            )
            current = await cur.fetchone()
            if not current or current["status"] not in ("preparing", "active"):
                return None

            word_id = current["word_id"]
            if word_id is None:
                return {
                    "word": current["word"],
                    "category": current["category"] or "Разное",
                    "question_text": "Как можно описать это слово, не называя его напрямую?",
                    "hint_text": "Назовите назначение, место, внешний вид или одну характерную особенность.",
                    "difficulty": "medium",
                    "source": "template",
                    "use_count": 1,
                }

            cur = await db.execute(
                "SELECT * FROM word_questions WHERE word_id=? AND active=1 "
                "ORDER BY use_count ASC, COALESCE(last_used_at,0) ASC, "
                "CASE source WHEN 'curated' THEN 0 ELSE 1 END, RANDOM() LIMIT 1",
                (int(word_id),),
            )
            question = await cur.fetchone()
            if not question:
                return None

            now = time.time()
            await db.execute(
                "UPDATE word_questions SET use_count=use_count+1,last_used_at=? WHERE id=?",
                (now, int(question["id"])),
            )
            await db.commit()
            result = dict(question)
            result.update({
                "word": current["word"],
                "category": current["word_category"] or current["category"] or "Разное",
                "use_count": int(question["use_count"]) + 1,
            })
            return result
'''
    if 'async def adjacent_library_word' not in s: s = s.rstrip()+methods+'\n'
    p.write_text(s,encoding='utf-8')

    p = root/'app/keyboards.py'; s = p.read_text(encoding='utf-8')
    s += '''


def host_turn_keyboard_with_library(bot_username: str, round_id: int) -> InlineKeyboardMarkup:
    url = f"https://t.me/{bot_username}"
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="👁 Показать слово (только ведущему)", callback_data=f"word:show:{round_id}")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data=f"word:prev:{round_id}"), InlineKeyboardButton(text="Вперёд ➡️", callback_data=f"word:next:{round_id}")],
        [InlineKeyboardButton(text="💡 Вопрос-подсказка", callback_data=f"hostq:{round_id}")],
        [InlineKeyboardButton(text="✍️ Заменить слово", url=f"{url}?start=custom_{round_id}")]])


def host_private_keyboard_with_library(bot_username: str, round_id: int) -> InlineKeyboardMarkup:
    url = f"https://t.me/{bot_username}"
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⬅️ Назад", callback_data=f"word:prev:{round_id}"), InlineKeyboardButton(text="Вперёд ➡️", callback_data=f"word:next:{round_id}")],
        [InlineKeyboardButton(text="💡 Вопрос-подсказка", callback_data=f"hostq:{round_id}")],
        [InlineKeyboardButton(text="✍️ Заменить слово", url=f"{url}?start=custom_{round_id}")]])


def host_question_keyboard(round_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔄 Другой вариант вопроса", callback_data=f"hostq:{round_id}")],
    ])


def tournament_current_keyboard(chat_id: int, tid: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="👥 Участники и баны", callback_data=f"tplayers:{chat_id}:{tid}:0")],
        [InlineKeyboardButton(text="🛑 Отменить турнир", callback_data=f"tcancelask:{chat_id}:{tid}")]])


def tournament_cancel_confirm_keyboard(chat_id: int, tid: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Да, отменить", callback_data=f"tcancelyes:{chat_id}:{tid}")],
        [InlineKeyboardButton(text="↩️ Не отменять", callback_data=f"tournament:current:{chat_id}")]])


def tournament_participants_keyboard(chat_id: int, tid: int, players: list[dict], offset: int=0) -> InlineKeyboardMarkup:
    rows=[]; page=players[offset:offset+20]
    for u in page:
        name=(u.get("full_name") or u.get("username") or str(u["user_id"]))[:22]
        label="✅ Разбанить" if u["is_banned"] else "🚫 Забанить"
        rows.append([InlineKeyboardButton(text=f"{label}: {name}", callback_data=f"tban:{chat_id}:{tid}:{u['user_id']}:{offset}")])
    nav=[]
    if offset: nav.append(InlineKeyboardButton(text="⬅️ Назад",callback_data=f"tplayers:{chat_id}:{tid}:{max(0,offset-20)}"))
    if offset+20<len(players): nav.append(InlineKeyboardButton(text="Далее ➡️",callback_data=f"tplayers:{chat_id}:{tid}:{offset+20}"))
    if nav: rows.append(nav)
    rows.append([InlineKeyboardButton(text="↻ Обновить",callback_data=f"tplayers:{chat_id}:{tid}:{offset}")])
    rows.append([InlineKeyboardButton(text="↩️ К турниру",callback_data=f"tournament:current:{chat_id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)
'''
    p.write_text(s,encoding='utf-8')

    p = root/'app/services/game.py'; s=p.read_text(encoding='utf-8')
    s=once(s,'from app.keyboards import host_turn_keyboard, host_private_keyboard','from app.keyboards import host_turn_keyboard_with_library as host_turn_keyboard, host_private_keyboard_with_library as host_private_keyboard','game keyboard imports')
    p.write_text(s,encoding='utf-8')

    p = root/'app/handlers/group.py'; s=p.read_text(encoding='utf-8')
    s=once(s,'''    if not tournament:
        await message.answer("Сейчас нет открытого или запланированного турнира.")
        return
    import time
''','''    if not tournament:
        await message.answer("Сейчас нет открытого или запланированного турнира.")
        return
    if await db.is_tournament_banned(tournament["id"], message.from_user.id):
        await message.answer("⛔ Вы не можете участвовать в этом турнире: администратор установил турнирный бан.")
        return
    import time
''','join ban check')
    # Remove any legacy show-word callback that sends the answer to a private chat.
    for legacy_marker in ("word:show:", 'F.data.startswith("word:show")'):
        while legacy_marker in s:
            marker_at = s.find(legacy_marker)
            starts = [s.rfind(token, 0, marker_at) for token in ("@router.callback_query", "@dp.callback_query")]
            starts = [value for value in starts if value >= 0]
            if not starts:
                break
            start_at = max(starts)
            ends = [value for value in (s.find("\\n@router.", marker_at), s.find("\\n@dp.", marker_at)) if value >= 0]
            end_at = min(ends) if ends else len(s)
            s = s[:start_at] + s[end_at:]

    s += '''

async def _round_operator(callback: CallbackQuery, row: dict) -> bool:
    # Secret-word navigation is reserved for the actual round host.
    # Chat administrators do not gain access unless they are also the host.
    return int(row["host_user_id"]) == callback.from_user.id


@router.callback_query(F.data.regexp(r"^word:(prev|next):\\d+$"))
async def navigate_library_word(callback: CallbackQuery, db: Database):
    action, rid = callback.data.split(":")[1:]; rid=int(rid)
    row=await db.get_round(rid)
    if not row or row["status"]!="preparing":
        await callback.answer("Выбор слов доступен только до начала вопроса.",show_alert=True); return
    if not await _round_operator(callback, row):
        await callback.answer("Менять секретное слово может только ведущий раунда.",show_alert=True); return
    item=await db.adjacent_library_word(rid,-1 if action=="prev" else 1)
    if not item:
        await callback.answer("В библиотеке нет доступных слов.",show_alert=True); return
    changed = await db.set_library_round_word(
        rid, item["word"], item["category"], item.get("aliases", [])
    )
    if not changed:
        await callback.answer("Не удалось изменить слово: раунд уже начался.", show_alert=True)
        return
    await callback.answer(
        f"📚 Тема: {item['category']}\\n🎯 Слово: {item['word']}",
        show_alert=True,
    )


@router.callback_query(F.data.regexp(r"^word:show:\\d+$"))
async def reveal_round_word_popup(callback: CallbackQuery, db: Database):
    try:
        round_id = int(callback.data.split(":")[2])
    except (IndexError, ValueError):
        await callback.answer("Не удалось определить раунд.", show_alert=True)
        return
    row = await db.get_round(round_id)
    if not row or row.get("status") not in ("preparing", "active"):
        await callback.answer("Этот раунд уже завершён.", show_alert=True)
        return
    if int(row["host_user_id"]) != callback.from_user.id:
        await callback.answer("Секретное слово доступно только ведущему раунда.", show_alert=True)
        return
    category = row.get("category") or "Разное"
    await callback.answer(
        f"📚 Тема: {category}\\n🎯 Секретное слово: {row['word']}",
        show_alert=True,
    )


@router.callback_query(F.data.regexp(r"^hostq:\\d+$"))
async def host_question_helper(callback: CallbackQuery, db: Database):
    try:
        round_id = int(callback.data.split(":")[1])
    except (IndexError, ValueError):
        await callback.answer("Ошибка раунда.", show_alert=True)
        return
    row = await db.get_round(round_id)
    if not row or row.get("status") not in ("preparing", "active"):
        await callback.answer("Раунд завершён.", show_alert=True)
        return
    if int(row["host_user_id"]) != callback.from_user.id:
        await callback.answer("Подсказка доступна только ведущему раунда.", show_alert=True)
        return
    if not callback.message or callback.message.chat.type not in ("group", "supergroup"):
        await callback.answer("Открой кнопку в игровом чате.", show_alert=True)
        return

    item = await db.next_host_question(round_id)
    if not item:
        await callback.answer("Подсказки нет.", show_alert=True)
        return

    # Telegram callback alerts are limited to about 200 characters.
    # Keep the popup short, plain-text and visible only to the round host.
    question = str(item.get("question_text") or "Опиши слово, не называя его.")
    hint = str(item.get("hint_text") or "")
    answer = str(item.get("word") or "")
    popup_text = f"Вопрос: {question[:95]}\\nПодсказка: {hint[:55]}\\nОтвет: {answer[:25]}"
    await callback.answer(popup_text[:195], show_alert=True)

'''
    p.write_text(s,encoding='utf-8')

    p = root/'app/handlers/private.py'; s=p.read_text(encoding='utf-8')
    a=s.index('async def tournament_current('); b=s.find('\n\n@router.',a); block=s[a:b]
    block=once(block,'    await callback.message.answer(text, parse_mode="HTML")','''    if row:
        from app.keyboards import tournament_current_keyboard
        await callback.message.answer(text,parse_mode="HTML",reply_markup=tournament_current_keyboard(chat_id,row["id"]))
    else:
        await callback.message.answer(text,parse_mode="HTML")''','current tournament keyboard')
    s=s[:a]+block+s[b:]
    s += '''

async def _show_tournament_players(callback,db,chat_id,tid,offset=0):
    row=await db.current_tournament(chat_id)
    if not row or int(row["id"])!=tid:
        await callback.answer("Этот турнир уже завершён или отменён.",show_alert=True); return False
    players=await db.tournament_participants(tid)
    from app.keyboards import tournament_participants_keyboard
    page=players[offset:offset+20]; total=max(1,(len(players)+19)//20)
    lines=[f"👥 <b>Участники турнира «{html.escape(row['title'])}»</b>",f"Страница {offset//20+1}/{total}. Всего: {len(players)}","Нажмите игрока, чтобы выдать или снять бан."]
    for u in page:
        name=u.get("full_name") or u.get("username") or str(u["user_id"]); status="⛔ БАН" if u["is_banned"] else f"🏅 {u['points']} очк."
        lines.append(f"• {html.escape(name)} — {status}")
    if not players: lines.append("Пока никто не зарегистрировался и не набрал очки.")
    await callback.message.edit_text("\\n".join(lines),parse_mode="HTML",reply_markup=tournament_participants_keyboard(chat_id,tid,players,offset))
    return True

@router.callback_query(F.data.regexp(r"^tplayers:-?\\d+:\\d+:\\d+$"))
async def tournament_players_callback(callback: CallbackQuery,db:Database,bot:Bot):
    _,c,t,o=callback.data.split(":"); c,t,o=map(int,(c,t,o))
    if not await is_chat_admin(bot,c,callback.from_user.id):
        await callback.answer("Управлять участниками может только администратор чата.",show_alert=True); return
    if await _show_tournament_players(callback,db,c,t,o): await callback.answer()

@router.callback_query(F.data.regexp(r"^tban:-?\\d+:\\d+:\\d+:\\d+$"))
async def tournament_ban_callback(callback: CallbackQuery,db:Database,bot:Bot):
    _,c,t,u,o=callback.data.split(":"); c,t,u,o=map(int,(c,t,u,o))
    if not await is_chat_admin(bot,c,callback.from_user.id):
        await callback.answer("Выдавать турнирный бан может только администратор чата.",show_alert=True); return
    state=await db.toggle_tournament_ban(t,c,u,callback.from_user.id)
    if state is None: await callback.answer("Турнир уже не активен.",show_alert=True); return
    await db.audit(c,callback.from_user.id,"tournament_ban" if state else "tournament_unban",{"tournament_id":t,"user_id":u})
    if not await _show_tournament_players(callback,db,c,t,o): return
    await callback.answer("Участник забанен только в этом турнире." if state else "Турнирный бан снят.",show_alert=True)

@router.callback_query(F.data.regexp(r"^tcancelask:-?\\d+:\\d+$"))
async def tournament_cancel_ask(callback:CallbackQuery,db:Database,bot:Bot):
    _,c,t=callback.data.split(":"); c,t=int(c),int(t)
    if not await is_chat_admin(bot,c,callback.from_user.id):
        await callback.answer("Отменять турнир может только администратор чата.",show_alert=True); return
    row=await db.current_tournament(c)
    if not row or int(row["id"])!=t: await callback.answer("Этот турнир уже не активен.",show_alert=True); return
    from app.keyboards import tournament_cancel_confirm_keyboard
    await callback.message.answer(f"⚠️ Отменить турнир «{html.escape(row['title'])}»?\\n\\nИстория и общий рейтинг сохранятся. Турнирные очки больше начисляться не будут.",parse_mode="HTML",reply_markup=tournament_cancel_confirm_keyboard(c,t))
    await callback.answer()

@router.callback_query(F.data.regexp(r"^tcancelyes:-?\\d+:\\d+$"))
async def tournament_cancel_confirm(callback:CallbackQuery,db:Database,bot:Bot):
    _,c,t=callback.data.split(":"); c,t=int(c),int(t)
    if not await is_chat_admin(bot,c,callback.from_user.id):
        await callback.answer("Отменять турнир может только администратор чата.",show_alert=True); return
    row=await db.cancel_tournament(t,c)
    if not row: await callback.answer("Турнир уже отменён или завершён.",show_alert=True); return
    await db.audit(c,callback.from_user.id,"cancel_tournament",{"tournament_id":t})
    await callback.message.edit_text(f"🛑 Турнир «{html.escape(row['title'])}» отменён администратором.\\nИстория турнира и общий рейтинг игроков сохранены.")
    try: await bot.send_message(c,f"🛑 Турнир «{html.escape(row['title'])}» отменён администратором чата.")
    except Exception: pass
    await callback.answer("Турнир отменён.",show_alert=True)
'''
    p.write_text(s,encoding='utf-8')


def patch_branding(root: Path) -> None:
    """Replace legacy public-facing CROCO/KrokoShop branding in bundled app files."""
    replacements = {
        "КрокоШӨП": "CROCO GAME",
        "КрокоШоп": "CROCO GAME",
        "Крокошоп": "CROCO GAME",
        "KrokoSHOP": "CROCO GAME",
        "Kroko Shop": "CROCO GAME",
        "Krokoshop": "CROCO GAME",
        "KrokoShop": "CROCO GAME",
    }
    extensions = {".py", ".json", ".md", ".txt", ".html"}
    changed = 0
    for file in root.rglob("*"):
        if not file.is_file() or file.suffix.lower() not in extensions:
            continue
        try:
            source = file.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        updated = source
        for old, new in replacements.items():
            updated = updated.replace(old, new)
        if updated != source:
            file.write_text(updated, encoding="utf-8")
            changed += 1
    print(f"CROCO GAME branding replacements applied to {changed} files")


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("/app")
    patch_database(target)
    patch_features(target)
    patch_branding(target)
    print(f"SQLite, game features and CROCO GAME branding patches applied in {target}")
