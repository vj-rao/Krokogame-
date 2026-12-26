# Krokogame — Telegram group game

Репозиторий для развёртывания Telegram-бота KrokoSHOP MVP на Railway.

## Состав
Исходный проект сохранён в архиве `kroko_shop_mvp_0_1.zip`. Dockerfile распаковывает архив в образ, устанавливает Python-зависимости и запускает `python -m app.main`.

## Railway
1. Подключите этот GitHub-репозиторий как источник сервиса.
2. Добавьте переменную `BOT_TOKEN` со своим токеном от @BotFather.
3. Создайте Volume и подключите его к `/data`.
4. Установите `DATABASE_PATH=/data/kroko_shop.sqlite3` (Dockerfile уже задаёт это значение по умолчанию).
5. Используйте один worker-инстанс: база данных MVP — SQLite.

Не публикуйте токен Telegram в репозитории или сообщениях.
