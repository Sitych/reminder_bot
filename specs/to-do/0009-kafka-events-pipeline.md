# Spec 0009: Kafka-ветка - публикация событий и events-consumer

**Metadata:**
- Priority: 0009
- Status: Todo
- Created: 2026-12-04
- Effort: M
- Parent Spec: docs/PRD.md

---

## Overview

### Problem Statement

Таблица `events` из PRD §4 не существует, брокера нет: «Оплачено за месяц» из «Итогов месяца» (тикет 11) считается по истории событий, а истории нечем наполнять. Тикеты 03 и 06 уже умеют создавать платежи и отмечать оплату, но факты остаются только в `payments`. Одновременно цель проекта - познакомиться с Kafka на каноничной роли event bus (КР-2 PRD): в compose пока нет ни брокера, ни консьюмера. Шина обязана остаться необязательной: истина - SQLite, недоступность Kafka не ломает ни создание, ни оплату, ни напоминания (PRD §5, КР-2).

### Solution Summary

В compose добавляются сервис `kafka` - одиночный брокер в режиме KRaft без Zookeeper (КР-3) - и `events-consumer` - отдельный процесс того же образа, что бот. Бот публикует в топик `payments.events` (ключ - `payment_id`) JSON-события `payment.created` после создания платежа (хук в сервисе спеки 0003) и `payment.paid` после успешной отметки оплаты (хук в сервисе спеки 0006, с датой оплаченного платежа); публикация fire-and-forget после записи в SQLite: ошибка - WARNING в лог, ответы владельцу и записи в `payments` не зависят от результата. Консьюмер читает топик группой, пишет в новую таблицу `events` (тип, id платежа, время UTC, снимок данных) идемпотентно - по уникальности (partition, offset) - и коммитит оффсет только после успешной записи. Retention топика - 7 дней.

### Success Metrics

- Создание и оплата платежей оставляют след в `events`: каждое событие видно в таблице со снимком данных.
- Недоступность Kafka не меняет поведение бота: те же ответы владельцу, те же записи в `payments`, напоминания работают.
- Пауза консьюмера не теряет события: после подъема все дочитано, дублей нет.

---

## Architecture

### Component Overview (C4 Component)

```plantuml
@startuml spec-0009-component
!theme toy
!include <C4/C4_Component>

title Component Diagram: Kafka-ветка событий

System_Boundary(reminder, "reminder") {
  Container_Boundary(bot, "bot (aiogram)") {
    Component(handlers, "Хендлеры wizard / отметки", "aiogram", "создание (0003) и отметка (0006)")
    Component(publisher, "EventsPublisher", "aiokafka", "fire-and-forget публикация, реконнект в фоне")
  }
  Container_Boundary(consumer, "events-consumer") {
    Component(consume, "Consume-цикл", "aiokafka", "группа events-consumer, INSERT OR IGNORE, commit после записи")
  }
  ComponentDb(sqlite, "SQLite reminder.db", "SQLAlchemy", "payments + events, volume ./data")
}

System_Ext(kafka, "Kafka (KRaft)", "топик payments.events, 1 партиция, retention 7 дней")

Rel(handlers, sqlite, "INSERT / UPDATE - источник истины")
Rel(handlers, publisher, "publish после успешной записи")
Rel(publisher, kafka, "produce, ключ = payment_id")
Rel(consume, kafka, "consume + commit оффсетов группы")
Rel(consume, sqlite, "INSERT OR IGNORE в events")

SHOW_LEGEND()
@enduml
```

---

### Data Model

```plantuml
@startuml spec-0009-model
!theme toy

title Data Model: события payment.created / payment.paid

class PaymentEvent {
  +type: str = payment.created | payment.paid
  +payment_id: int
  +occurred_at: datetime (UTC, ISO 8601)
  +paid_for_date: date? (только payment.paid)
  +snapshot: dict
  --
  +key(): str = str(payment_id)
  +to_json(): str
}

class EventsPublisher {
  +producer: AIOKafkaProducer
  --
  +start(): фоновый старт с реконнектом
  +publish_created(payment): None
  +publish_paid(payment, paid_for_date): None
}

class Event {
  +id: int PK
  +event_type: str
  +payment_id: int
  +occurred_at: str (UTC ISO)
  +payload: str (JSON)
  +kafka_partition: int
  +kafka_offset: int
}

class EventsConsumer {
  +group_id: str
  +auto_offset_reset: str = earliest
  --
  +run(): consume-цикл
  +store(msg): INSERT OR IGNORE
  +commit(msg): после успешной записи
}

class Payment {
  +id: int PK
  +поля спеки 0001 (PRD §4)
}

EventsPublisher ..> PaymentEvent : публикует, fire-and-forget
PaymentEvent ..> Payment : snapshot = строка на момент события
EventsConsumer ..> PaymentEvent : парсит сообщение
EventsConsumer ..> Event : идемпотентная запись

note right of PaymentEvent
  Тело сообщения - JSON:
  type, payment_id, occurred_at
  (UTC), paid_for_date и snapshot.
  Ключ - str(payment_id) (тикет 09).
  Состав типов фиксирован КР-2:
  payment.created и payment.paid,
  событий правки и удаления нет.
end note

note right of Event
  Таблица events (PRD §4): тип
  события, id платежа, время,
  снимок - payload хранит JSON-тело
  сообщения целиком. CHECK event_type
  IN ('payment.created','payment.paid');
  UNIQUE (kafka_partition, kafka_offset) -
  дедупликация; индекс
  (event_type, occurred_at) под
  «Итоги месяца» (тикет 11).
end note

note bottom of EventsConsumer
  Группа events-consumer,
  автокоммит выключен: оффсет
  коммитится только после успешной
  записи. Пауза и рестарт продолжают
  с последнего коммита; дубль
  повторной доставки отсекает
  UNIQUE. Ошибка записи - ERROR
  и завершение процесса, его
  поднимает restart: unless-stopped.
end note
@enduml
```

---

### Sequence Flow (UML Sequence Diagram)

```plantuml
@startuml spec-0009-sequence
!theme toy

title Sequence: отметка оплаты - запись, публикация, потребление

actor Владелец
participant "Бот: хендлер" as Bot
database "SQLite payments" as DB
participant "EventsPublisher" as Pub
queue "Kafka payments.events" as Kafka
participant "events-consumer" as Cons
database "SQLite events" as Events

Владелец -> Bot: «Оплачено ✅» paid:42:2026-12-05
activate Bot
Bot -> DB: атомарный UPDATE (спека 0006)
DB --> Bot: строка затронута
Bot --> Владелец: «✅ Оплачено», карточка обновлена
Bot -> Pub: publish_paid(строка, 2026-12-05)
activate Pub

alt Kafka доступна
  Pub -> Kafka: send(JSON, ключ = "42")
  Kafka --> Pub: ack
  Kafka -> Cons: сообщение, группа events-consumer
  activate Cons
  Cons -> Events: INSERT OR IGNORE (partition, offset)
  Events --> Cons: ok
  Cons -> Kafka: commit offset
  deactivate Cons
else Kafka недоступна
  Pub -> Pub: WARNING в лог, без исключений наружу
end
deactivate Pub
deactivate Bot

note over Bot, Events
  Путь payment.created симметричен:
  INSERT создания (спека 0003) ->
  publish_created -> тот же consume-цикл.
  Публикация идет после успешной записи
  в payments и никогда не влияет на нее.
end note
@enduml
```

---

## Requirements

### R1: Kafka в compose - брокер KRaft и топик payments.events

В docker-compose добавляется сервис `kafka`: одиночный брокер Apache Kafka в режиме KRaft без Zookeeper (PRD §5, КР-3), конфигурация полностью через env-переменные образа (node id, process roles broker+controller, listeners, controller quorum, cluster id), факторы репликации внутренних топиков - 1 (одиночный брокер). Данные брокера, включая оффсеты группы консьюмера, живут в именованном volume и переживают `down`/`up`; `restart: unless-stopped`; healthcheck готовности брокера; дефолт retention брокера - 7 дней (`log.retention.ms` из env). Сервис `bot` не получает зависимости от Kafka: его недоступность не должна влиять на запуск и работу бота. Топик `payments.events` - одна партиция, ключ `payment_id` (тикет 09), retention 7 дней; создается идемпотентно при старте events-consumer через Kafka Admin API со значением retention из конфигурации приложения; `auto.create.topics.enable` отключен - единственный источник топика подконтролен.

### R2: Публикация payment.created и payment.paid из бота

В процессе бота появляется модуль `EventsPublisher` (aiokafka, норма N2). Продюсер стартует фоновой задачей вместе с ботом и при недоступности брокера переподключается в фоне с WARNING в лог - старт и работа бота от этого не зависят. События публикуются после успешной записи в SQLite, fire-and-forget: `payment.created` - сразу после INSERT создания платежа (сервис спеки 0003), `payment.paid` - сразу после затронутого UPDATE отметки (спека 0006) с датой оплаченного платежа `paid_for_date` - той, что несла кнопка. Тело сообщения - JSON: `type`, `payment_id`, `occurred_at` (UTC, ISO 8601, момент записи), для `payment.paid` - `paid_for_date`, и `snapshot` - снимок всех полей строки `payments` на момент события (состояние после записи или отметки; собирается из результата операции или повторным чтением - за реализацией). Ключ сообщения - `str(payment_id)`. Ошибка публикации - WARNING в лог, исключение не покидает publisher: ответы владельцу и записи в `payments` не меняются; потерянное событие не восполняется (КР-2). Неудачные исходы отметки («Уже отмечено ✅», «Платеж уже удалён», «Долг уже закрыт») событий не публикуют. Изменение (спека 0005) и удаление (спека 0004) платежей событий не публикуют вовсе - состав событий фиксирован КР-2.

### R3: Таблица events и сервис events-consumer

Модель `Event` добавляется в `app/models.py` и создается тем же механизмом `create_all` при старте (спека 0001) - и ботом, и консьюмером, идемпотентно. Колонки: `id`, `event_type` CHECK IN ('payment.created', 'payment.paid'), `payment_id`, `occurred_at` (UTC ISO), `payload` (JSON-тело сообщения целиком - снимок данных), `kafka_partition`, `kafka_offset`; UNIQUE (kafka_partition, kafka_offset) - идемпотентная запись через INSERT OR IGNORE; индекс (event_type, occurred_at) под «Итоги месяца» (тикет 11). Сервис `events-consumer` - отдельный контейнер из образа бота (entrypoint `python -m app.events.consumer`), volume `./data`, `restart: unless-stopped`, depends_on kafka (service_healthy). Консьюмер читает топик группой из конфигурации, `auto_offset_reset = earliest`, автокоммит выключен: парсинг сообщения - INSERT OR IGNORE - коммит оффсета только после успешной записи. Пауза и рестарт продолжают с последнего коммита: накопленное дочитывается без потерь, повторная доставка дублей не создает (UNIQUE). Ошибка записи в БД - ERROR в лог и завершение процесса: compose перезапускает контейнер, цикл продолжается с коммита.

### R4: Kafka - только журнал, истина в SQLite

Недоступность Kafka не меняет пользовательские сценарии: wizard создания проходит полностью, отметка оплаты работает по правилам спеки 0006, напоминания (спеки 0007, 0008) работают от Redis и SQLite без участия шины. Код чтения расписания, остатков и списков не обращается к Kafka; консьюмер пишет только в `events` и не трогает `payments`; восстановление расписания из Kafka - вне scope (PRD §7). Консистентность БД и шины не транзакционная - осознанное упрощение КР-2: событие может потеряться при сбое между записью и публикацией, это допустимо и не требует outbox. Потерянное событие занижает «Оплачено за месяц» (PRD §3.5); зато потеря становится заметным инцидентом контролем лага - тикет 10.

---

## Acceptance Criteria

- [ ] AC1: `docker compose up -d` поднимает `kafka` и `events-consumer` в дополнение к стеку спек 0001 и 0007; `docker compose ps` показывает все сервисы running, healthcheck Kafka проходит
- [ ] AC2: Сценарий «retention»: после старта стека `kafka-configs --describe --entity-type topics --entity-name payments.events` показывает retention.ms = 604800000 (7 дней), топик имеет одну партицию
- [ ] AC3: Созданный через wizard платеж → в таблице `events` появилась запись `payment.created`: id платежа, время события, payload со снимком всех полей строки `payments` (name, category, type, periodicity, ndays, amount, first_due_date, next_due_date, remaining_balance, remaining_count, end_date, active)
- [ ] AC4: Отмеченная «Оплачено ✅» оплата → в `events` запись `payment.paid`: в payload дата оплаченного платежа `paid_for_date`, снимок строки после отметки - новая `next_due_date`, уменьшенные `remaining_balance` и `remaining_count`
- [ ] AC5: Сценарий «пауза консьюмера»: Дано: `docker compose stop events-consumer`. Когда: создан платеж и отмечена оплата, затем `docker compose start events-consumer`. Тогда: обе записи появились в `events`, ни одно событие не потеряно
- [ ] AC6: Сценарий «дубль доставки»: Дано: консьюмер записал событие, но упал до коммита оффсета. Когда: контейнер перезапущен и сообщение доставлено повторно. Тогда: в `events` осталась одна запись этого события (дедупликация по partition + offset)
- [ ] AC7: Сценарий «остановка Kafka - создание»: Дано: `docker compose stop kafka`. Когда: владелец проходит wizard создания полностью. Тогда: платеж записан в `payments`, карточка показана, в логах бота WARNING о публикации и нет ERROR
- [ ] AC8: Сценарий «остановка Kafka - оплата»: Дано: `docker compose stop kafka`. Когда: владелец отмечает оплату. Тогда: дата переведена, остатки уменьшены, ответы бота - по спеке 0006, публикация падает тихо (WARNING)
- [ ] AC9: Сценарий «остановка Kafka - напоминания»: Дано: `docker compose stop kafka`, у платежа дата следующего платежа - сегодня. Когда: срабатывает ежедневный скан. Тогда: напоминание доставляется владельцу по правилам спек 0007 и 0008, без участия Kafka
- [ ] AC10: Сценарий «старт без Kafka»: Дано: kafka не отвечает. Когда: `docker compose up -d bot events-consumer`. Тогда: бот стартует и отвечает владельцу, events-consumer ожидает брокер, после подъема Kafka оба работают без пересборки
- [ ] AC11: Сообщение события: ключ = `payment_id`, тело JSON содержит `type`, `payment_id`, `occurred_at` в UTC ISO 8601 и снимок `snapshot`; для `payment.paid` - `paid_for_date`
- [ ] AC12: Клики «🗑 Удалить» (спека 0004) и «⚙️ Изменить» (спека 0005), как и неудачные исходы отметки («Уже отмечено ✅», «Платеж уже удалён», «Долг уже закрыт»), сообщений в топик не пишут
- [ ] AC13: Событие, потерянное при недоступности Kafka, в `events` не появляется и не восполняется из `payments` - «Итоги месяца» тикета 11 считают по тому, что дошло (осознанный трейдофф КР-2)
- [ ] AC14: All tests pass: `poetry run pytest` и `poetry run ruff check .` проходят без ошибок
- [ ] AC15: Code reviewed

---

## Norms

- N1: тулинг спеки 0001: Python 3.12, Poetry, ruff, pytest + pytest-asyncio; код консьюмера - модуль того же Poetry-проекта и того же образа, что бот (КР-3, прецедент celery-сервисов спеки 0007).
- N2: клиент Kafka - aiokafka с обеих сторон: async-клиент, общий со стеком бота (aiogram, SQLAlchemy/aiosqlite); PRD КР-1 называет его же - единая изучаемая технология.
- N3: параметры шины - `KAFKA_BOOTSTRAP_SERVERS`, имя топика, группа консьюмера, retention, интервал реконнекта продюсера - в `app/config.py` с env-переопределением; конфигурация брокера - env-переменные сервиса в compose; в коде значения не хардкодятся.
- N4: логи на английском через stdout (`docker compose logs`): WARNING при неудачной публикации и реконнектах, ERROR только при ошибке записи консьюмером; владельцу сообщения об этом не приходят.

Автоматизировано:
- [ ] `poetry run pytest` проходит
- [ ] `poetry run ruff check .` чист

---

## Safeguards

- S1: SQLite - единственный источник истины: запись в `payments` никогда не зависит от результата публикации; недоступность Kafka не блокирует и не откатывает ни создание, ни оплату, ни напоминания (КР-2, PRD §5).
- S2: консьюмер пишет только в таблицу `events` и не меняет `payments`; восстановление расписания из Kafka - вне scope (PRD §7).
- S3: состав событий фиксирован КР-2: `payment.created` и `payment.paid`; события правки и удаления не добавляются без новой спеки.

Проверка:
- [ ] `docker compose stop kafka` + полный прогон создания, оплаты и скана напоминаний - ответы владельцу и записи в `payments` идентичны сценарию с работающей Kafka (совпадает с AC7-AC9)
- [ ] после прогона Kafka-ветки схема `payments` идентична спеке 0001 - новых полей нет

---

## Implementation Steps

**Step 1:** Брокер Kafka в compose
- Files: `docker-compose.yml`
- Action: Modify
- Details: сервис `kafka` - официальная сборка Apache Kafka, KRaft single-node без Zookeeper: env образа (node id, process roles broker+controller, listeners, controller quorum voters, cluster id), факторы репликации внутренних топиков 1, дефолт `log.retention.ms` 7 дней; именованный volume под данные брокера, healthcheck готовности, `restart: unless-stopped`; сервис `bot` зависимости от Kafka не получает.

**Step 2:** Модель `Event`
- Files: `app/models.py` (структуру пакета задает спека 0001)
- Action: Modify
- Details: ORM-модель `Event`: `event_type` CHECK на два значения, `payment_id`, `occurred_at`, `payload`, `kafka_partition`, `kafka_offset`; UNIQUE (kafka_partition, kafka_offset), индекс (event_type, occurred_at); создается `create_all` при старте бота и консьюмера.

**Step 3:** Публикация из бота
- Files: `app/events/messages.py`, `app/events/publisher.py`, `app/config.py`, `.env.example`, сервис создания (спека 0003), сервис отметки (спека 0006)
- Action: Create / Modify
- Details: `PaymentEvent` - JSON-тело и ключ `payment_id`; `EventsPublisher` на aiokafka: фоновый старт с реконнектом и WARNING, `publish_created` после INSERT создания, `publish_paid(payment, paid_for_date)` после затронутого UPDATE отметки; ошибки брокера не покидают publisher; неудачные исходы отметки и сценарии правки/удаления событий не публикуют.

**Step 4:** Сервис events-consumer
- Files: `app/events/consumer.py`, `app/events/topic.py`, `docker-compose.yml`
- Action: Create / Modify
- Details: entrypoint `python -m app.events.consumer`; при старте - идемпотентное создание топика (Admin API: одна партиция, retention.ms из config); consume-цикл группы `events-consumer` (`auto_offset_reset=earliest`, автокоммит выключен): INSERT OR IGNORE → коммит после записи; ошибка записи - ERROR и выход из процесса (перезапуск через `restart: unless-stopped`); сервис compose из образа бота с volume `./data` и depends_on kafka (service_healthy).

**Step 5:** Зависимости и конфигурация
- Files: `pyproject.toml`, `app/config.py`, `.env.example`
- Action: Modify
- Details: `aiokafka` в зависимости; `KAFKA_BOOTSTRAP_SERVERS` (по умолчанию `kafka:9092`), `KAFKA_TOPIC_PAYMENTS_EVENTS` (`payments.events`), `KAFKA_CONSUMER_GROUP` (`events-consumer`), `KAFKA_TOPIC_RETENTION_MS` (604800000), интервал реконнекта продюсера - в config с env-переопределением.

**Step 6:** Тесты
- Files: `tests/test_events_messages.py`, `tests/test_events_publisher.py`, `tests/test_events_consumer.py`
- Action: Create
- Details: состав и ключ сообщения (created; paid с `paid_for_date`; `occurred_at` UTC; снимок); publisher с моком продюсера: публикация после успешной записи, неудачные исходы отметки не публикуют, ошибка брокера - WARNING без исключения; consumer на временной базе: INSERT OR IGNORE и дедуп по (partition, offset), коммит только после записи, CHECK `event_type`; прогон `poetry run pytest`, `ruff check .`.

---

## Testing Strategy

### Unit Tests
- [ ] Сообщение: ключ = str(payment_id); JSON-тело created и paid (paid_for_date, occurred_at UTC, снимок всех полей строки).
- [ ] Publisher (мок продюсера): publish_created/publish_paid вызываются только после успешной записи; «Уже отмечено ✅», «Платеж уже удалён», «Долг уже закрыт» не публикуют; исключение брокера - WARNING, наружу не выходит.
- [ ] Consumer на временной базе: INSERT OR IGNORE - повторная запись того же (partition, offset) не создает вторую строку; коммит вызывается только после успешной записи; невалидный JSON сообщения - WARNING, строка не создается, цикл продолжается.
- [ ] Модель `Event`: CHECK `event_type` отклоняет посторонние значения.
- Coverage target: 80%+

### Integration Tests
- [ ] Consume-цикл против мока брокера: сообщение → запись → повторная доставка того же оффсета → одна строка; рестарт цикла продолжается с последнего коммита без перечитывания записанного.

### Ручные проверки (живой стек, тикет 13)
- [ ] Пауза консьюмера и дочитывание без потерь (AC5); дубль после падения до коммита (AC6).
- [ ] `docker compose stop kafka`: создание, оплата, напоминания (AC7-AC9); старт без Kafka (AC10).
- [ ] `kafka-configs --describe` по топику: retention 7 дней (AC2).

---

## Notes

### Design Decisions

- Fire-and-forget после успешной записи - прямое следствие КР-2 PRD: транзакционный outbox отклонен, потеря события допустима, восполнения из БД нет.
- aiokafka - клиент и продюсера, и консьюмера: PRD КР-1 называет его как изучаемую технологию Kafka в этом стеке; async-модель общая с ботом.
- Идемпотентная запись через UNIQUE (kafka_partition, kafka_offset) + INSERT OR IGNORE: Kafka гарантирует at-least-once, дубль после падения между записью и коммитом отсекается на входе в БД - тот же прием «одна операция - одна запись», что закрепление `last_reminded_for_date` (0007) и условный UPDATE отметки (0006).
- Одна партиция: поток событий личного бота - единицы в день; ключ `payment_id` сохраняет порядок событий платежа, дедупликация и контроль лага (тикет 10) проще.
- `occurred_at` - UTC (прецедент: записи dead-letter спеки 0008 хранят UTC); месяц фактической оплаты для тикета 11 считается по Europe/Moscow при чтении.
- `payload` хранит JSON-тело сообщения целиком: снимок данных без выборки полей, будущие читатели (тикет 11) получают все поля строки.

### Допущения (не выводятся из PRD и тикета напрямую - подтвердить при ревью)

- Образ Kafka - `apache/kafka` (официальная сборка Apache Foundation, KRaft настраивается env-переменными образа). Альтернативы отклонены: bitnami - сторонний вендор, confluent - тянет экосистему Confluent.
- Топик создает events-consumer при старте (Admin API), retention - из config; дефолт брокера `log.retention.ms` = 7 дней страхует retention для топика, созданного любым путем. Окно между стартом бота и созданием топика: первые публикации могут падать WARNING и теряться - допустимо по КР-2.
- `auto.create.topics.enable = false`: единственный источник топика - консьюмер, конфигурация подконтрольна.
- Группа консьюмера при первом старте читает с `earliest`: события, накопленные за окно retention, попадают в `events`.
- Ошибка записи в БД у консьюмера - ERROR и завершение процесса, перезапускает compose; ретраи внутри цикла не делаются - рестарт и дедупликация дают тот же эффект проще.
- Оффсеты группы хранятся в Kafka: именованный volume брокера обязателен, иначе `down`/`up` терял бы позицию группы (и `__consumer_offsets`).
- Продюсер буферизует недоставленные сообщения: после подъема брокера они могут доехать (в пределах delivery timeout продюсера) или потеряться - оба исхода допустимы (КР-2).
- events-consumer ждет healthy Kafka (depends_on с condition): чтение брокера - его единственное назначение; на сценарии бота это ожидание не влияет.
- Отладочный слушатель брокера на хост (например `localhost:29092`) - опционален, для приемки не нужен.
- `paid_for_date` в сообщении - дата из callback-данных кнопки (формат спеки 0006), т.е. дата, за которую оплатили.

### Code Examples

```python
# app/events/messages.py - тело сообщения payment.paid (закрывающий платеж)
{
    "type": "payment.paid",
    "payment_id": 42,
    "occurred_at": "2026-12-04T21:05:33+00:00",
    "paid_for_date": "2026-12-05",
    "snapshot": {
        "name": "Ипотека Сбер",
        "category": "ипотека",
        "type": "finite",
        "periodicity": "month",
        "ndays": None,
        "amount": 32000,
        "first_due_date": "2025-12-05",
        "next_due_date": "2027-01-05",   # шаг правила за end_date (допущение спеки 0006)
        "remaining_balance": 0,
        "remaining_count": 0,
        "end_date": "2026-12-05",
        "active": False,                # архивация той же операцией отметки
    },
}
# payment.created - то же тело без paid_for_date,
# снимок - строка после INSERT создания (active = True)

# хук публикации в сервисе отметки (спека 0006), после затронутого UPDATE
await publisher.publish_paid(payment_row, paid_for_date=button_date)

# events-consumer: запись и коммит
session.execute(
    insert(Event).prefix_with("OR IGNORE").values(
        event_type=msg.value["type"],
        payment_id=msg.value["payment_id"],
        occurred_at=msg.value["occurred_at"],
        payload=msg.value_json,
        kafka_partition=msg.partition,
        kafka_offset=msg.offset,
    )
)
await consumer.commit()  # только после успешной записи
```

### References

- PRD `docs/PRD.md`: разделы 3.5 (месяц фактической оплаты), 4 (таблица `events`), 5 (архитектура, retention 7 дней, «Kafka - только журнал»), КР-2 (Kafka как событийная шина, SQLite как истина), КР-3 (compose), 7 (вне scope: восстановление расписания из Kafka).
- Спеки: `specs/to-do/0001-scaffold-owner-only-bot.md` (compose, `app/config.py`, механизм `create_all`), `0003-add-payment-wizard.md` (хук создания), `0006-mark-paid.md` (хук отметки, формат даты кнопки), `0007-reminders-scan-send.md` и `0008-delivery-reliability.md` (напоминания не зависят от Kafka, прецедент конфигурации сервиса в compose и UTC в записях).
- Тикеты: 10 (контроль лага events-consumer в ежедневном скане), 11 (читатель `events` для «Итогов месяца»), 13 (приемочный прогон).
- Тикет-источник: `.scratch/reminder/issues/09-kafka-events-pipeline.md`.
