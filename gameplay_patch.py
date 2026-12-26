"""Install automatic group registration and restore the group answer handler."""
from __future__ import annotations

import re
import sys
from pathlib import Path


def patch_group(root: Path) -> None:
    path = root / "app" / "handlers" / "group.py"
    source = path.read_text(encoding="utf-8")

    # The legacy /join command is no longer needed: users are registered by
    # the group-message middleware, including for an open tournament.
    join_pattern = re.compile(
        r'\n@router\.message\(Command\("join", "участвовать"\), F\.chat\.type\.in_\(\{"group", "supergroup"\}\)\)\n'
        r'async def join_tournament\(.*?(?=\n@router\.|\Z)',
        re.DOTALL,
    )
    source, _ = join_pattern.subn("\n", source)

    # Remove any partially patched or legacy copy. The previous build patch
    # accidentally removed this whole block when it tried to remove a callback.
    capture_pattern = re.compile(
        r'\n@router\.message\(F\.chat\.type\.in_\(\{"group", "supergroup"\}\), F\.text\)\n'
        r'async def capture_group_answers\(.*?(?=\n@router\.|\Z)',
        re.DOTALL,
    )
    source, _ = capture_pattern.subn("\n", source)

    middleware_import = "from aiogram.dispatcher.middlewares.base import BaseMiddleware"
    if middleware_import not in source:
        source = source.replace(
            "from aiogram import Router, F, Bot\n",
            "from aiogram import Router, F, Bot\n" + middleware_import + "\n",
            1,
        )

    middleware = r'''

class GroupAutoRegistrationMiddleware(BaseMiddleware):
    """Register anyone who speaks in the group, without a /join command."""

    async def __call__(self, handler, event, data):
        user = getattr(event, "from_user", None)
        chat = getattr(event, "chat", None)
        db = data.get("db")
        if (
            db is not None
            and chat is not None
            and chat.type in {"group", "supergroup"}
            and user is not None
            and not user.is_bot
        ):
            await db.register_chat(chat.id, chat.title or "Игровой чат")
            await db.register_user(
                user.id, user.username, user.full_name, chat.id
            )

            # A first message during the tournament registration window is
            # enough to add the player to the participant list automatically.
            tournament = await db.current_tournament(chat.id)
            if tournament and tournament.get("ends_at", 0) > time.time():
                banned = await db.is_tournament_banned(
                    tournament["id"], user.id
                )
                if not banned:
                    await db.add_tournament_participant(
                        tournament["id"], user.id
                    )
        return await handler(event, data)


router.message.outer_middleware(GroupAutoRegistrationMiddleware())
'''
    if "class GroupAutoRegistrationMiddleware" not in source:
        anchor = 'router = Router(name="group")\n'
        if anchor not in source:
            raise RuntimeError("Could not find group router declaration")
        source = source.replace(anchor, anchor + middleware, 1)

    capture_handler = r'''

@router.message(F.chat.type.in_({"group", "supergroup"}), F.text)
async def capture_group_answers(message: Message, db: Database, bot: Bot):
    """Automatically start host questions and check participants' answers."""
    user = message.from_user
    if not user or user.is_bot or not message.text:
        return
    if message.text.startswith("/"):
        return

    current = await db.get_current_round(message.chat.id)
    if not current:
        return

    # The selected host starts the round by posting the question/hint in the
    # group. The same handler then checks ordinary text answers from players.
    if current["status"] == "preparing":
        if current["host_user_id"] != user.id:
            return
        question = message.text.strip()
        if len(question) < 3 or len(question) > 500:
            await message.reply("Вопрос должен содержать от 3 до 500 символов.")
            return
        aliases = json.loads(current.get("aliases_json") or "[]")
        activated = await db.activate_round(
            current["id"], question, aliases, 180
        )
        if activated:
            await message.reply(
                "🎯 Вопрос ведущего принят! Раунд начался.\n"
                "⏳ На ответ даётся 3 минуты. Пишите ответ отдельным сообщением."
            )
        else:
            await message.reply(
                "Не удалось запустить раунд — попробуйте отправить вопрос ещё раз."
            )
        return

    if current["status"] != "active" or current["host_user_id"] == user.id:
        return

    normalized = normalize_answer(message.text)
    if not normalized:
        return
    aliases = json.loads(current.get("aliases_json") or "[]")
    accepted = {
        normalize_answer(current.get("answer") or ""),
        *(normalize_answer(alias) for alias in aliases),
    }
    correct = normalized in accepted
    response_ms = max(
        0, int((time.time() - (current.get("started_at") or time.time())) * 1000)
    )
    result, round_row = await db.record_guess(
        current["id"], user.id, message.text, normalized, correct, response_ms
    )
    if result == "won" and round_row:
        # The host announcement stays visible through the round. Once a new
        # winner is committed, remove that previous host post before starting
        # the winner/next-round flow.
        from app.message_cleanup import release_current_host_message
        await release_current_host_message(bot, message.chat.id)
        me = await bot.get_me()
        await finish_winning_round(
            bot, db, current["id"], round_row, user.id, response_ms,
            me.username or "",
        )
''' 
    source = source.rstrip() + capture_handler + "\n"

    path.write_text(source, encoding="utf-8")


def patch_texts(root: Path) -> None:
    texts_path = root / "app" / "texts.py"
    if texts_path.exists():
        source = texts_path.read_text(encoding="utf-8")
        source = source.replace("/join — участие в текущем турнире\n", "")
        source = source.replace(", /join, /help", ", /help")
        source = source.replace(
            "Команды: /play, /leaderboard, /hosts, /topics, /join, /help.",
            "Команды: /play, /leaderboard, /hosts, /topics, /help.\n"
            "Участники регистрируются автоматически при первом сообщении в игровом чате.",
        )
        source = source.replace(
            "Участники пишут версии обычными сообщениями в чат.",
            "Участники автоматически регистрируются при первом сообщении в чате и пишут версии обычными сообщениями.",
        )
        texts_path.write_text(source, encoding="utf-8")

    private_path = root / "app" / "handlers" / "private.py"
    if private_path.exists():
        source = private_path.read_text(encoding="utf-8")
        source = source.replace(
            '"Чтобы участвовать, отправьте в чате команду /join."',
            '"Для участия ничего вводить не нужно — достаточно отправить любое сообщение в игровом чате. Регистрация произойдёт автоматически."',
        )
        source = source.replace(
            "Участники регистрируются командой /join. В назначенное время турнир запустится автоматически.",
            "Участники регистрируются автоматически при первом сообщении в чате. В назначенное время турнир запустится автоматически.",
        )
        private_path.write_text(source, encoding="utf-8")


def apply(root: Path) -> None:
    patch_group(root)
    patch_texts(root)
    group = (root / "app" / "handlers" / "group.py").read_text(encoding="utf-8")
    if "async def capture_group_answers" not in group:
        raise RuntimeError("Group answer handler was not installed")
    if 'Command("join"' in group:
        raise RuntimeError("Legacy /join command remains in group handler")
    if "GroupAutoRegistrationMiddleware" not in group:
        raise RuntimeError("Automatic group registration middleware was not installed")
    print(f"CROCO GAME auto-registration and answer handling installed in {root}")


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("/app")
    apply(target)
