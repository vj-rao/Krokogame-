# Развёртывание Krokogame на отдельном сервере

## Что потребуется
- Linux-сервер (Ubuntu 22.04/24.04), Docker Engine и Docker Compose plugin
- Telegram bot token от BotFather
- Постоянный каталог/volume для SQLite
- Один экземпляр бота (не запускайте два polling-инстанса с одним токеном)

## Запуск через Docker Compose
1. Скачайте ZIP-артефакт **Krokogame-standalone-server** из последнего успешного запуска GitHub Actions (раздел Actions → Build standalone deployment package → Artifacts). Распакуйте его на сервер. Внутри находится папка `Krokogame` с Dockerfile, Compose-файлом и необходимыми исходными данными.
   Альтернативно можно клонировать репозиторий напрямую.
2. Создайте рядом с `compose.yaml` файл `.env`:
   ```env
   BOT_TOKEN=ВСТАВЬТЕ_СВОЙ_ТОКЕН
   DATABASE_PATH=/data/krokogame.sqlite3
   TZ=Asia/Almaty
   ```
3. Создайте каталог данных: `mkdir -p data`
4. Соберите и запустите: `docker compose up -d --build`
5. Проверьте логи: `docker compose logs -f bot`
6. Для проверки успешной сборки сверяйте SHA-256 архива с файлом `SHA256SUMS.txt`, который идёт рядом с ZIP-артефактом.

## Обновление
- Сохраните резервную копию SQLite: `cp data/krokogame.sqlite3 data/krokogame.backup.sqlite3`
- Получите изменения из Git и пересоберите: `docker compose up -d --build`
- Проверяйте запуск через `docker compose logs -f bot`

## Безопасность и данные
- Не коммитьте `.env`, BOT_TOKEN или SQLite-файл в Git.
- База SQLite хранится на постоянном диске в `./data`; не удаляйте каталог при обновлении.
- Для миграции на другой сервер остановите контейнер, скопируйте каталог `data`, затем запустите контейнер на новом хосте.
- Используйте один реплика/контейнер для polling, чтобы избежать Telegram polling conflict.
- Для восстановления: остановите бота и замените файл базы резервной копией.

## Игровой таймер
Длительность раунда после отправки ведущим вопроса — 180 секунд (3 минуты). В коде патча базы этот параметр задан как `timeout = 180`.
