# 09: Kafka-ветка — публикация событий и events-consumer

**Spec:** specs/to-do/0009-kafka-events-pipeline.md
**Parent Spec:** docs/PRD.md

**What to build:** в compose добавляется Kafka (KRaft, без Zookeeper) и events-consumer. Бот публикует в топик `payments.events` (ключ = `payment_id`) события `payment.created` при создании платежа и `payment.paid` при отметке оплаты; отдельный консьюмер пишет их в таблицу `events` (тип события, id платежа, время, снимок данных). Retention топика — 7 дней. Истина остаётся в SQLite (КР-2 PRD): недоступность Kafka не ломает ни создание, ни оплату, ни напоминания; консистентность с БД не транзакционная, потеря события допустима.

**Blocked by:** 03 (Wizard «➕ Добавить»), 06 («Оплачено ✅»).

**Status:** ready-for-agent

**Spec written:** specs/to-do/0009-kafka-events-pipeline.md

- [ ] Созданный платёж → в таблице `events` появилась запись `payment.created` со снимком данных
- [ ] Отмеченная оплата → запись `payment.paid`
- [ ] Пауза консьюмера на несколько минут → после подъёма события дочитаны без потерь
- [ ] Остановка Kafka: создание и оплата платежей работают без ошибок, напоминания не затронуты
- [ ] Retention топика настроен на 7 дней
