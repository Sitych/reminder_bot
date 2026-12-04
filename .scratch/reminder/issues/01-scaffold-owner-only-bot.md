# 01: Каркас: compose-стек, бот с фильтром владельца, SQLite

**What to build:** одной командой `docker compose up` поднимается стек (бот на aiogram 3 + Redis) и бот оживает в Telegram: владелец, чей ID задан в конфигурации, пишет боту и получает ответ; сообщения с любых других Telegram-ID молча игнорируются. При старте в volume `./data` создаётся база SQLite с полной схемой `payments` из раздела 4 PRD в режиме WAL.

**Blocked by:** None (can start immediately).

**Status:** ready-for-agent

**Spec written:** specs/to-do/0001-scaffold-owner-only-bot.md

- [ ] `docker compose up` поднимает бота и Redis одной командой; конфигурация (токен бота, ID владельца, часовой пояс) — через `.env`
- [ ] Владелец пишет боту и получает ответ; сообщение с чужого Telegram-ID молча игнорируется без ошибок в логах
- [ ] При старте создаётся SQLite-файл в volume `./data` со схемой `payments` (все поля раздела 4 PRD, включая `last_reminded_for_date`), режим WAL + `busy_timeout` 5 c
- [ ] Рестарт контейнера бота не теряет данные

## Grilling log

### Round 1 (ответы пользователя: приняты)
- Q1 (стек доступа к БД): SQLAlchemy (ORM).
- Q2 (формат категории): по рекомендации — русские ярлыки как в PRD, ограничение на ровно 4 значения.
- Q3 (ответ бота на этапе каркаса): по рекомендации — короткое текстовое подтверждение, без кнопок.
- Q4 (тулинг): по рекомендации — Python 3.12, Poetry, ruff, pytest + pytest-asyncio.
