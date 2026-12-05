# Spec 0012: Бэкап-cron SQLite - ежедневные копии с хранением 30 дней

**Metadata:**
- Priority: 0012
- Status: Todo
- Created: 2026-12-05
- Effort: S
- Parent Spec: docs/PRD.md

---

## Overview

### Problem Statement

SQLite - единственный источник истины проекта (PRD §4): расписание напоминаний, остатки долгов, история событий. Файл базы один, лежит на диске VPS в volume `./data` (спека 0001) и больше нигде не дублируется: сбой диска, неудачное обновление стека или случайное удаление файла уничтожают весь реестр платежей безвозвратно. PRD §5 требует бэкапы - ежедневный `sqlite3 .backup` по cron из отдельного контейнера, копии за 30 дней, - но в стеке их нет: спека 0001 подняла бота и Redis, celery-сервисы тикета 07 отвечают только за напоминания.

### Solution Summary

В compose добавляется сервис `sqlite-backup`: контейнер на alpine с встроенным busybox crond и sqlite3 CLI, без Python-кода приложения (решение Q2). Ежедневно в 03:00 Europe/Moscow (решение Q1) скрипт делает консистентную копию через Online Backup API - `sqlite3 .backup`, безопасный при живой базе в WAL, - во временный файл, проверяет его `PRAGMA integrity_check` и атомарно переименовывает на место `/data/backups/reminder-YYYY-MM-DD.db` внутри volume `./data` (решение Q4). Битая копия удаляется с ERROR в лог (решение Q3). После успешной проверки retention удаляет копии старше 30 дней - только файлы этого шаблона; живая база лежит вне каталога копий. Ручной разовый запуск того же скрипта - для приемки тикета 13 без ожидания расписания.

### Success Metrics

- Каждый день в `./data/backups` появляется проверенная копия; сбой любого дня виден в логах ERROR и не трогает копии прошлых дней.
- Любая копия из каталога восстанавливается на место живой базы, открывается и содержит полные данные.
- Хранилище само держит окно 30 дней: старые копии удаляются автоматически, без ручных чисток.

---

## Architecture

### Data Model

```plantuml
@startuml spec-0012-model
!theme toy

title Data Model: Бэкап-cron SQLite

class BackupJob {
  +schedule: cron 03:00 Europe/Moscow
  +trigger: ручной запуск (compose run)
  +source: /data/reminder.db
  --
  +run(): copy -> verify -> retention
}

class BackupCopy {
  +path: /data/backups/reminder-<date>.db
  +name_date: date (московская)
  --
  +integrity_check(): str
}

class Retention {
  +keep_slots: int = 30
  +pattern: reminder-????-??-??.db
  --
  +prune(dir): удаление по дате в имени
}

BackupJob ..> BackupCopy : sqlite3 .backup
BackupJob ..> BackupCopy : PRAGMA integrity_check
BackupJob ..> Retention : после успешной проверки

note right of BackupJob
  Ключевые моменты:
  - живая база в WAL: cp не
    консистентен, только Online
    Backup API (.backup)
  - копия пишется во временный
    файл, проверяется, затем
    атомарно переименовывается
  - провал шага: временный файл
    удаляется, ERROR в лог,
    retention не выполняется
end note

note bottom of BackupCopy
  Один файл на дату: повторный
  запуск того же дня заменяет
  копию атомарно. Дата в имени -
  ISO, календарная московская.
end note

note right of Retention
  Удаляет только файлы шаблона в
  /data/backups по дате в имени
  (не по mtime); живой reminder.db
  вне каталога и недостижим.
end note
@enduml
```

---

## Requirements

### R1: Контейнер-cron в compose - расписание 03:00 Europe/Moscow

**Description:** В compose добавляется сервис `sqlite-backup` (PRD §5, «отдельный контейнер»): образ на базе alpine с пакетами `sqlite` и `tzdata`, планировщик - встроенный busybox crond, Python-код приложения не используется (решение Q2). Контейнер монтирует тот же volume `./data:/data` (спека 0001), `restart: unless-stopped`, и не зависит от Redis, Kafka и celery-сервисов: бэкапу нужен только файл базы. Crontab внутри образа запускает скрипт ежедневно в 03:00 Europe/Moscow (решение Q1); часовой пояс контейнера Europe/Moscow независимо от `TZ` хоста (норма N4 спеки 0007). Для приемки (тикет 13) и отладки скрипт запускается вручную разово через override entrypoint - тот же код-путь, что у cron, без ожидания расписания (прецедент CLI-запуска скана, спека 0007).

### R2: Консистентная копия с автопроверкой

**Description:** Скрипт делает копию через Online Backup API: `sqlite3 .backup` во временный файл внутри `/data/backups`, затем `PRAGMA integrity_check` временного файла (решение Q3) и атомарное переименование в `reminder-YYYY-MM-DD.db` - московская календарная дата запуска в ISO (конвенция проекта: ISO в данных, ДД.ММ.ГГГГ только в текстах бота). Обычный `cp` живой базы не допускается: база работает в WAL (спека 0001), параллельные записи делают файловую копию неконсистентной, Online Backup API - нет. Один файл на дату: повторный запуск того же дня атомарно заменяет копию, дублей нет. Ответ проверки не `ok` - временный файл удаляется, в лог уходит ERROR, прогон завершается отказом, retention не выполняется: провал никогда не портит уже существующую копию. Успех - запись INFO с именем копии. Пути и параметры скрипт читает из env со значениями по умолчанию (`DB_PATH`, `BACKUP_DIR`, `BACKUP_RETENTION_DAYS`), в коде не хардкодятся.

### R3: Retention - окно 30 дней, только по шаблону

**Description:** После успешной копии и проверки - только тогда - retention удаляет в `/data/backups` файлы с датой в имени старше 30 календарных слотов: хранятся сегодняшняя и 29 предыдущих дат (тикет: «копии за 30 дней»). Удаление выбирает файлы ровно шаблона `reminder-YYYY-MM-DD.db` по дате в имени, а не по mtime: имя - источник истины, копии переживают перенос между каталогами. Живая база `/data/reminder.db` и ее WAL/SHM-файлы лежат вне подкаталога, под удаление не попадают никогда; посторонние файлы в `/data/backups` retention не трогает. Отсутствие или пустота каталога копий - штатные случаи, обрабатываются без ошибок.

---

## Acceptance Criteria

- [ ] AC1: Сценарий «расписание»: Дано: стек поднят, в контейнере работает crond с crontab 03:00, часовой пояс контейнера Europe/Moscow. Когда: наступает 03:00 Europe/Moscow. Тогда: в `./data/backups` появляется копия `reminder-YYYY-MM-DD.db` с сегодняшней московской датой.
- [ ] AC2: Ручной запуск через override entrypoint (`docker compose run --rm --entrypoint /app/backup.sh sqlite-backup`) немедленно создает копию сегодняшней даты - приемка тикета 13 проходит без ожидания расписания.
- [ ] AC3: Сценарий «консистентность»: Дано: в базе есть платежи, сделана копия. Когда: копию восстанавливают как живую базу (шаги - Testing Strategy). Тогда: база открывается, все платежи и их поля на месте, `PRAGMA integrity_check` возвращает ok.
- [ ] AC4: Сценарий «провал проверки»: Дано: запись копии прерывается или источник поврежден (обрезанный файл). Когда: прогон завершен. Тогда: копии этой даты в каталоге нет, временный файл убран, в логе ERROR, копии прошлых дней целы.
- [ ] AC5: Сценарий «нет источника»: Дано: файла `/data/reminder.db` нет. Когда: запущен бэкап. Тогда: копия не создается, в логе ERROR, retention не выполнялся.
- [ ] AC6: Сценарий «граница окна»: Дано: в `./data/backups` лежат копии с датами today-30 и today-29. Когда: выполнен успешный прогон. Тогда: копия today-30 удалена, копии today-29 и сегодняшняя остаются.
- [ ] AC7: Retention удаляет только файлы шаблона `reminder-YYYY-MM-DD.db` в `/data/backups`: посторонние файлы каталога, живая база `/data/reminder.db` и ее WAL/SHM-файлы остаются на месте после любого прогона.
- [ ] AC8: Повторный запуск в тот же день оставляет в каталоге одну копию этой даты: существующая заменяется атомарно, дублей и потерянных дней нет.
- [ ] AC9: Копии переживают пересоздание стека: после `docker compose down` и `up -d` файлы в `./data/backups` на месте (том хоста `./data`).
- [ ] AC10: `poetry run pytest` и `poetry run ruff check .` проходят без ошибок.
- [ ] AC11: Code reviewed

---

## Norms

- N1: тулинг проекта - Python 3.12 + Poetry (решение 01/Q4); прикладного Python-кода тикет не добавляет, проверки проекта остаются `poetry run pytest` (тесты вызывают `backup.sh` subprocess'ом) и `ruff check .`.
- N2: логи - на английском, в `docker compose logs sqlite-backup`: INFO с именем копии после успешного прогона, ERROR при провале копии или проверки; интерфейсных текстов нет, контейнер с владельцем не общается.
- N3: конфигурация - env со значениями по умолчанию внутри скрипта (`DB_PATH`, `BACKUP_DIR`, `BACKUP_RETENTION_DAYS`), переопределяется через `environment` сервиса; расписание - crontab-файл в репозитории (03:00, решение Q1); секретов контейнер не получает.
- N4: часовой пояс контейнера Europe/Moscow независимо от `TZ` хоста (норма N4 спеки 0007); дата в имени копии - московская календарная.

Автоматизировано:
- [ ] `poetry run pytest` проходит
- [ ] `ruff check .` без замечаний

---

## Safeguards

- S1: удаление достижимо только для файлов ровно шаблона `reminder-YYYY-MM-DD.db` в `/data/backups`, и только после успешной копии с пройденной `PRAGMA integrity_check`: живая база, WAL/SHM-файлы и посторонние файлы недостижимы для retention при любом сбое.
- S2: провал любого шага (копия, проверка, отсутствие источника) никогда не уменьшает существующий набор копий: сбойный день отменяет только retention и оставляет копии прошлых дней нетронутыми.

Проверка:
- [ ] прогон с поврежденным источником: копии прошлых дней и живая база целы, ERROR в логе
- [ ] после прогона из `./data` удалены только копии старше 30 слотов

---

## Implementation Steps

**Step 1:** Контейнер-cron
- Files: `backup/Dockerfile`, `backup/crontab`
- Action: Create
- Details: `FROM alpine:3.20` (версия фиксируется), `apk add --no-cache sqlite tzdata`; `COPY backup.sh /app/backup.sh`, crontab в `/etc/crontabs/root` со строкой `0 3 * * * /app/backup.sh`; entrypoint `crond -f -S -l 8` - передний план, логи crond и задания в docker logs; `TZ=Europe/Moscow`.

**Step 2:** Скрипт бэкапа
- Files: `backup/backup.sh`
- Action: Create
- Details: env с дефолтами (`DB_PATH=/data/reminder.db`, `BACKUP_DIR=/data/backups`, `BACKUP_RETENTION_DAYS=30`); `mkdir -p "$BACKUP_DIR"`; `sqlite3 .backup` во временный файл `reminder-$(date +%F).db.tmp`; `PRAGMA integrity_check` - не `ok` → удалить временный файл, ERROR, отказ без retention; успех → атомарное переименование на место, INFO, retention: удалить по дате в имени файлы шаблона `reminder-YYYY-MM-DD.db` старше 30 слотов; отсутствие источника или ошибка sqlite3 → ERROR и отказ без retention.

**Step 3:** Сервис compose
- Files: `docker-compose.yml`, `.env.example`
- Action: Modify
- Details: сервис `sqlite-backup`: `build: ./backup`, volume `./data:/data`, `environment: TZ=Europe/Moscow` и `${BACKUP_RETENTION_DAYS:-30}`, `restart: unless-stopped`, без depends_on - бэкапу не нужны Redis, Kafka и бот; `.env.example` документирует новые переменные со значениями по умолчанию, без секретов.

**Step 4:** Тесты
- Files: `tests/test_backup_script.py`
- Action: Create
- Details: pytest запускает `backup.sh` subprocess'ом с env, указывающим на временные источник и каталог копий (нужен установленный `sqlite3` CLI; при его отсутствии - явный skip с пометкой); кейсы: успех (копия, integrity ok, совпадение данных источника), идемпотентность дня, граница retention (today-29 хранится, today-30 удалена), посторонние файлы не трогаются, поврежденный источник, отсутствие источника; прогон `poetry run pytest`, `ruff check .`.

**Step 5:** Ручные проверки живого стека (тикет 13)
- Files: -
- Action: Verify
- Details: `docker compose up -d` - сервис running, crond активен; ручной прогон (AC2); следующей ночью - копия по расписанию (AC1); восстановление копии по процедуре из Testing Strategy (AC3); `down`/`up` - копии целы (AC9).

---

## Testing Strategy

### Unit Tests
- [ ] Успешный прогон: копия с московской датой появилась, `PRAGMA integrity_check` = ok, число строк и данные совпали с источником.
- [ ] Идемпотентность дня: второй прогон того же дня - в каталоге одна копия этой даты.
- [ ] Retention: копия today-30 удалена, today-29 и today остаются; посторонние файлы и имена не по шаблону не тронуты.
- [ ] Негативные: поврежденный источник - копии нет, ERROR, старые копии целы; отсутствие источника - копии нет, ERROR, retention не выполнялся.
- Coverage target: все ветви `backup.sh` (успех, провал проверки, отсутствие источника, пустой каталог копий).

### Ручная проверка (живой стек, тикет 13)
- [ ] Сервис `sqlite-backup` running, crond в логах; ночью в 03:00 Europe/Moscow появляется копия.
- [ ] Ручной прогон через override entrypoint: копия в `./data/backups`, integrity ok.
- [ ] Восстановление: `docker compose down` → удалить `reminder.db`, `reminder.db-wal`, `reminder.db-shm` → скопировать копию на место `reminder.db` → `docker compose up -d` → база открывается, платежи на месте.
- [ ] `docker compose down`/`up -d`: копии в `./data/backups` целы.

---

## Notes

### Design Decisions (ответы grilling - дословно в тикете и decisions.md)

- Q1 (время): 03:00 Europe/Moscow - ночной минимум записи в базу; консистентность от времени не зависит, Online Backup API безопасен во время записи.
- Q2 (образ): alpine + busybox crond + shell-скрипт - контейнер без Python; cron в отдельном контейнере, celery-beat тикета 07 не вовлекается («отдельный контейнер-cron» в тикете и PRD §5).
- Q3 (автопроверка): `PRAGMA integrity_check` после каждой копии; провал - копия удаляется, ERROR в лог, retention пропускается.
- Q4 (расположение): подкаталог `/data/backups` внутри volume `./data`, имя `reminder-YYYY-MM-DD.db`; retention удаляет только файлы этого шаблона - живая база вне каталога.
- Копия пишется во временный файл и атомарно переименовывается на место (сверх ответов, закрывает S2): прерванная перезапись существующей копии невозможна, повторный запуск дня всегда оставляет каталог в согласованном виде.

### Допущения

- «Копии за 30 дней» = сегодняшняя и 29 предыдущих дат (30 слотов); удаление по дате в имени, не по mtime.
- Порядок шагов строгий: копия → проверка → retention; провал любого шага отменяет retention.
- Имена `backup/` в репозитории, скрипта `backup.sh` и сервиса `sqlite-backup` - рекомендации; обязательный контракт - R1-R3.
- Восстановление - ручная процедура (Testing Strategy), автоматического самовосстановления нет: PRD требует консистентную копию, не восстановление.
- `.backup` копирует файл целиком: будущая таблица `events` (тикет 09) попадает в копии без изменений этого тикета; Kafka и dead-letter Redis не бэкапируются - Kafka журнал и не восстанавливается (КР-2), dead-letter закреплен persistence AOF (спека 0008).
- Версия alpine фиксируется в Dockerfile (`alpine:3.20` на момент спеки) - деталь реализации.
- Тесты требуют установленного `sqlite3` CLI в среде прогона; при его отсутствии модуль помечает skip явно, а не падает.

### Code Examples

```bash
# backup/backup.sh - каркас, значения из env
DB_PATH="${DB_PATH:-/data/reminder.db}"
BACKUP_DIR="${BACKUP_DIR:-/data/backups}"
BACKUP_RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-30}"

dest="$BACKUP_DIR/reminder-$(date +%F).db"   # дата контейнера = Europe/Moscow
tmp="$dest.tmp"

sqlite3 "$DB_PATH" ".backup '$tmp'"           # Online Backup API: консистентно при WAL
sqlite3 "$tmp" "PRAGMA integrity_check;"      # ожидается ok
# ok -> mv "$tmp" "$dest" (атомарно), retention, INFO
# не ok или ошибка -> rm "$tmp", ERROR, отказ без retention
```

```yaml
# docker-compose.yml - сервис (сервисы bot/redis/celery - спеки 0001, 0007)
services:
  sqlite-backup:
    build: ./backup
    volumes:
      - ./data:/data
    environment:
      TZ: Europe/Moscow
      BACKUP_RETENTION_DAYS: ${BACKUP_RETENTION_DAYS:-30}
    restart: unless-stopped
```

```
# backup/crontab - расписание (решение Q1), TZ контейнера Europe/Moscow
0 3 * * * /app/backup.sh
```

### References

- `docs/PRD.md`: раздел 5 (WAL, volume `./data`, «ежедневный `sqlite3 .backup` по cron (отдельный контейнер), копии за 30 дней»), КР-2 (Kafka - журнал), КР-3 (compose для всего стека).
- Спеки: `0001-scaffold-owner-only-bot.md` (volume `./data`, `/data/reminder.db`, WAL, `.env.example`, compose-конвенции), `0007-reminders-scan-send.md` (норма N4 таймзоны, прецедент ручного запуска для приемки), `0008-delivery-reliability.md` (persistence Redis для dead-letter - вне бэкапов).
- Тикеты: `.scratch/reminder/issues/12-sqlite-backup-cron.md` (чек-лист, Grilling log), 09 (таблица `events` - копируется вместе с базой), 13 (приемочный прогон, восстановление копии).
- Решения проекта: `.scratch/reminder/decisions.md` (12/Q1-Q4, конвенции спек, тулинг 01/Q4).
