# Spec 0001: Каркас: compose-стек, бот с фильтром владельца, SQLite

**Metadata:**
- Priority: 0001
- Status: Todo
- Created: 2026-12-04
- Effort: S
- Parent Spec: docs/PRD.md

---

## Overview

### Problem Statement

Проект «reminder» не существует как код: нет приложения, инфраструктуры и базы. Все следующие тикеты (02-13) строятся на каркасе: живой бот, доступный Redis, инициализированная SQLite. Каркас также фиксирует конвенции проекта: тулинг, стек доступа к базе, структуру пакета.

### Solution Summary

Одной командой `docker compose up -d` поднимаются два сервиса: бот на aiogram 3 (long polling) и Redis. Бот отвечает только владельцу, чей Telegram ID задан в `.env`; сообщения посторонних молча игнорируются. При старте бот через SQLAlchemy ORM создает в volume `./data` файл SQLite со схемой `payments` из раздела 4 PRD в режиме WAL с `busy_timeout` 5 c.

### Success Metrics

- `docker compose up -d` поднимает стек одной командой, без ручных шагов после клонирования репозитория;
- сообщение постороннего Telegram-аккаунта не получает ответа и не создает ошибок в логах;
- рестарт контейнера бота не теряет файл базы и его содержимое.

---

## Architecture

### Data Model

```plantuml
@startuml spec-0001-model
!theme toy

title Data Model: Каркас reminder

class Payment {
  +id: int PK
  +name: str
  +category: str
  +type: str
  +periodicity: str
  +ndays: int?
  +amount: int
  +first_due_date: date
  +next_due_date: date
  +last_reminded_for_date: date?
  +remaining_balance: int?
  +remaining_count: int?
  +end_date: date?
  +active: bool = true
}

class Settings {
  +bot_token: str
  +owner_telegram_id: int
  +tz: str
  +database_url: str
  +redis_url: str
}

note right of Payment
  CHECK-ограничения:
  - category IN ('ипотека', 'кредит',
    'общие расходы', 'другое')
  - type IN ('finite', 'infinite')
  - periodicity IN ('month', 'year',
    'week', 'ndays')
  - amount > 0
  - ndays 1..365 при periodicity = 'ndays'
  Индекс (active, next_due_date)
  под скан напоминаний (тикет 07)
end note

note bottom of Settings
  Читаются из .env при старте.
  Отсутствующее или неверное
  значение - ошибка запуска
  (fail fast).
end note

@enduml
```

Значения полей:
- `category`: ипотека / кредит / общие расходы / другое - русские ярлыки ровно из PRD, четыре значения (решение Q2, decisions.md)
- `type`: `finite` / `infinite`; `periodicity`: `month` / `year` / `week` / `ndays`
- `remaining_balance`, `remaining_count`, `end_date` - только у `finite`; `ndays` - только у `periodicity` = `ndays`; у остальных платежей эти поля NULL

---

## Requirements

### R1: Compose-стек и конфигурация через `.env`
**Description:** `docker compose up -d` поднимает сервисы `bot` (aiogram 3, long polling) и `redis` (образ redis 7) с `restart: unless-stopped`. Вся конфигурация - через `.env`: `BOT_TOKEN`, `OWNER_TELEGRAM_ID`, `TZ` (по умолчанию `Europe/Moscow`), а также `DATABASE_URL` и `REDIS_URL` со значениями по умолчанию. В репозитории лежит `.env.example` без реальных значений, сам `.env` - в `.gitignore`. Бот валидирует конфигурацию при старте: отсутствующий токен, нечисловой или неположительный ID владельца - понятная ошибка в логах и завершение работы.

### R2: Бот отвечает только владельцу
**Description:** Dispatcher aiogram 3 в режиме long polling. Внешняя middleware фильтрует все типы апдейтов (сообщения и будущие нажатия кнопок) по Telegram ID: совпадение с `OWNER_TELEGRAM_ID` - обработка продолжается; несовпадение или апдейт без пользователя (посты каналов, групповые события) - апдейт молча пропускается, запись в логах уровня DEBUG, без ответа и без ERROR. Любое сообщение владельца получает короткий ответ-подтверждение «Бот на связи», без кнопок (решение Q3): тикет 03 заменит его главным меню, тикеты 04 и 11 добавят свои функции. FSM-хранилище бота - Redis, поэтому состояние wizard'а (тикет 03) переживет рестарт бота, как требует раздел 3.1 PRD.

### R3: SQLite со схемой `payments` при старте
**Description:** Доступ к базе - SQLAlchemy ORM, async, драйвер aiosqlite (решение Q1). При старте `Base.metadata.create_all` создает в volume `./data` файл `reminder.db` с таблицей `payments`: все поля раздела 4 PRD, включая `last_reminded_for_date`, и CHECK-ограничения из Data Model; категория - русские ярлыки ровно из PRD с ограничением на четыре значения (решение Q2). Каждому соединению назначаются PRAGMA `journal_mode=WAL` и `busy_timeout=5000` (раздел 5 PRD). Индекс `(active, next_due_date)` создается сразу - под ежедневный скан напоминаний (тикет 07).

---

## Acceptance Criteria

- [ ] AC1: `docker compose up -d` поднимает бота и Redis одной командой; `docker compose ps` показывает оба сервиса running, контейнер бота не перезапускается по кругу
- [ ] AC2: Сценарий «владелец»: Дано: репозиторий склонирован, `.env` заполнен валидными значениями. Когда: владелец пишет боту любое сообщение. Тогда: приходит ответ «Бот на связи»
- [ ] AC3: Сценарий «посторонний»: Дано: Telegram-аккаунт с ID, отличным от заданного в `.env`. Когда: аккаунт пишет боту. Тогда: ответ отсутствует, в логах уровня ERROR пусто
- [ ] AC4: Сценарий «сломанная конфигурация»: Дано: в `.env` нет `BOT_TOKEN` или `OWNER_TELEGRAM_ID` не число. Когда: `docker compose up -d`. Тогда: бот не начинает работу, в логах контейнера понятное сообщение об ошибке
- [ ] AC5: При первом старте в `./data` появляется файл базы; таблица `payments` содержит все поля раздела 4 PRD, включая `last_reminded_for_date`
- [ ] AC6: Сценарий «невалидные значения»: попытка записать категорию вне четырех значений PRD (например «подписки»), периодичность вне `month`/`year`/`week`/`ndays` или сумму меньше 1 отклоняется базой
- [ ] AC7: Для открытой базы `PRAGMA journal_mode` возвращает `wal`, `PRAGMA busy_timeout` - 5000 мс
- [ ] AC8: Сценарий «сохранность данных»: Дано: база создана. Когда: `docker compose restart bot`, затем полный `docker compose down` и `up`. Тогда: файл базы в `./data` на месте, схема доступна
- [ ] AC9: `poetry run pytest` и `poetry run ruff check .` проходят без ошибок
- [ ] AC10: Code reviewed

---

## Norms

- N1: стек и проверки проекта - Python 3.12, Poetry, ruff, pytest + pytest-asyncio (решение Q4, decisions.md); все зависимости объявлены в `pyproject.toml`
- N2: логи - стандартный logging на stdout (читаются через `docker compose logs`), уровень INFO по умолчанию; игнор посторонних - запись уровня DEBUG, не ERROR
- N3: секреты только через env: `BOT_TOKEN` не попадает в образ и репозиторий; в репозитории - `.env.example` с пустыми значениями

Автоматизировано:
- [ ] `poetry run pytest` проходит
- [ ] `poetry run ruff check .` без замечаний

---

## Safeguards

- S1: схема `payments` - ровно поля раздела 4 PRD, без переименований и дополнительных колонок: в нее пишут тикеты 03-06, из нее читают тикеты 04, 06, 07, 11
- S2: `./data` - единственное место жизни базы; команды проекта (`down`, `restart`, `up`) не удаляют его содержимое, флаги удаления томов в инструкциях проекта не используются

Проверка:
- [ ] сверка полей созданной таблицы с разделом 4 PRD
- [ ] `docker compose down` с последующим `up` сохраняет файл базы (совпадает с AC8)

---

## Implementation Steps

**Step 1:** Скелет проекта
- Files: `pyproject.toml`, `.env.example`, `.gitignore`, `app/config.py`
- Action: Create
- Details: Poetry-проект на Python 3.12; зависимости aiogram 3 (extra `redis`), `sqlalchemy`, `aiosqlite`, `redis`, `pydantic-settings`; dev-зависимости `pytest`, `pytest-asyncio`, `ruff`. Модуль `config.py` читает и валидирует env, при ошибке поднимает исключение с понятным текстом

**Step 2:** База
- Files: `app/models.py`, `app/db.py`
- Action: Create
- Details: модель `Payment` по разделу 4 PRD: CHECK-ограничения и индекс из Data Model, даты - тип `Date`. Async engine; PRAGMA `journal_mode=WAL` и `busy_timeout=5000` выполняются на каждом соединении; `create_all` при старте

**Step 3:** Бот
- Files: `app/bot.py`, `app/middlewares/owner.py`, `app/__main__.py`
- Action: Create
- Details: Dispatcher, long polling, внешняя middleware фильтра владельца (молчаливый пропуск посторонних и апдейтов без пользователя), хендлер-заглушка «Бот на связи» для любых сообщений владельца, FSM-хранилище Redis

**Step 4:** Docker
- Files: `Dockerfile`, `docker-compose.yml`
- Action: Create
- Details: базовый образ `python:3.12-slim` с `tzdata`, `TZ` из env; сервисы `bot` и `redis` (healthcheck `redis-cli ping`), volume `./data:/data`, `restart: unless-stopped`, `depends_on` с ожиданием healthcheck Redis

**Step 5:** Тесты
- Files: `tests/test_models.py`, `tests/test_owner_middleware.py`
- Action: Create
- Details: тест схемы на временной базе (все поля, отклонение невалидных значений, WAL и `busy_timeout`); тест middleware (владелец проходит, посторонний и апдейт без пользователя блокируются без исключений); прогон `poetry run pytest`, `poetry run ruff check .`

---

## Testing Strategy

### Unit Tests
- [ ] Схема `payments` на временной базе: все поля раздела 4 PRD, CHECK-ограничения отклоняют невалидные значения, `journal_mode` = wal, `busy_timeout` = 5000
- [ ] Middleware владельца: апдейт владельца проходит, постороннего и без пользователя - блокируется без исключений
- Coverage target: 80%+

### Ручная проверка (живой бот)
- [ ] `docker compose up -d` с валидным `.env`: бот отвечает владельцу, на чужой ID молчит
- [ ] рестарт контейнера и полный `down`/`up`: файл базы в `./data` цел
- [ ] сломанный `.env`: бот не работает, ошибка понятна в `docker compose logs`

---

## Notes

### Design Decisions (ответы grilling - в decisions.md)
- Стек доступа к базе - SQLAlchemy ORM (async, драйвер aiosqlite), схема применяется `create_all` при старте - идемпотентно (Q1); тикет 09 добавит таблицу `events` тем же механизмом
- Категория хранится русскими ярлыками ровно как в PRD, ограничение CHECK на четыре значения (Q2): «Итоги месяца» (тикет 11) покажет их без прослойки перевода
- Ответ владельцу на этапе каркаса - короткое текстовое подтверждение «Бот на связи», без кнопок (Q3); главное меню из трех кнопок появляется тикетом 03
- Тулинг - Python 3.12, Poetry, ruff, pytest + pytest-asyncio (Q4), фиксируется для всех тикетов проекта

### Допущения
- Long polling, не webhook: публичного домена и TLS в проекте нет, PRD упоминает только VPS и compose
- Даты в SQLite хранятся как ISO-текст через встроенный тип `Date` SQLAlchemy (`YYYY-MM-DD`); пользовательский формат `ДД.ММ.ГГГГ` остается на уровне бота (тикеты 03, 04)
- Имя файла базы - `reminder.db`, путь в контейнере `/data/reminder.db` (volume `./data`)
- `TZ` по умолчанию `Europe/Moscow` (раздел 3.4 PRD)
- `REDIS_URL` по умолчанию `redis://redis:6379/0`; Redis с первого дня используется ботом как FSM-хранилище, поэтому не декоративен в этом тикете
- Индекс `(active, next_due_date)` создается заранее - под ежедневный скан напоминаний (тикет 07)
- Таблица `events` в этот тикет не входит - придет тикетом 09

### Code Examples

```python
# app/models.py - фрагмент модели Payment
class Payment(Base):
    __tablename__ = "payments"
    __table_args__ = (
        CheckConstraint(
            "category IN ('ипотека', 'кредит', 'общие расходы', 'другое')",
            name="ck_payments_category",
        ),
        Index("ix_payments_active_next_due", "active", "next_due_date"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]
    category: Mapped[str]
    # type / periodicity / ndays / amount / first_due_date / next_due_date /
    # last_reminded_for_date / remaining_balance / remaining_count /
    # end_date / active - по разделу 4 PRD, см. Data Model
```

### References
- `docs/PRD.md`: разделы 2 (личный доступ), 3.1 (FSM в Redis), 4 (модель данных), 5 (WAL, volume `./data`), КР-3 (compose)
- Тикет 03 - главное меню заменяет ответ-заглушку; тикеты 03-06 - потребители схемы и фильтра
- Тикет 07 - индекс `(active, next_due_date)` под скан напоминаний
- Тикет 09 - таблица `events` тем же механизмом `create_all`
- Тикет 12 - бэкапы базы в тот же volume `./data`
- Тикет: `.scratch/reminder/issues/01-scaffold-owner-only-bot.md`
