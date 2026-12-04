# Взаимодействие сервисов Trackadero Console

## Общая архитектура

```
console-api-gateway (:8000)
├── console-service (:8002)      — рекламодатели, бюджеты, пользователи, роли, пермишены
├── reports-service (:8004)      — отчеты, дашборд метрики/приезды
├── trips-service (:8005)        — trip facts, вычисление поездок
├── campaigns-service (:8006)    — кампании (Hybrid, Eskimi), креативы
├── profile-service (:8001)      — профили пользователей, Cognito
└── report-builder (:3000)       — генерация XLSX отчетов (NestJS)
```

## Базы данных

### PostgreSQL (RDS)

Все сервисы используют один RDS-инстанс `shared-dev-db.cpg6i8e4kz9k.eu-west-1.rds.amazonaws.com`, каждый со своей базой:

| Сервис | БД | Ключевые таблицы |
|--------|----|-----------------|
| console-service | console_service_db | advertiser, advertiser_budget, media_plan, legal_entities, legal_entity_users, advertiser_roles, user_advertiser_roles |
| reports-service | reports_service_db | reports (ADVERTISER_SUMMARY, MEDIA, STOPOVER), advertiser_reports, places |
| campaigns-service | campaigns_service_db | campaign, eskimi_campaign, hybrid_campaign, campaign_group, incrementality_test |
| profile-service | profile_service_db | users, invites |

### ClickHouse

Используется reports-service и trips-service для аналитики. БД: `reports_service_db`. Ключевые таблицы:

| Таблица | Назначение |
|---------|-----------|
| `events` | Сессии (impressions, clicks, reach). Поля: `source`, `payload_js.advertiserid`, `payload_js.dept_country`, `payload_js.impressionscount`, `payload_js.clickscount` |
| `trip_facts` | Поездки. Поля: `vid`, `advertiserid` (Hybrid ID, не UUID), `timestamp_identifier`, `track_timestamps[]`, `track_lats[]`, `track_lons[]`, `dept_countries[]`, `campaignids[]`, `source` |
| `countries` | Справочник стран. Поля: `id` (Hybrid country ID), `CountryEn` |

## Аутентификация и авторизация

### Поток аутентификации

```
Client → JWT (Authorization: Bearer) → console-api-gateway
  │
  ├─ middlewares/auth.py: валидация JWT через AWS Cognito JWKS
  │   → request.state.user_id (Cognito sub)
  │
  ├─ services/user_service.py: резолв профиля
  │   GET profile-service /users/by-cognito-id/{cognito_id}
  │   → {id: profile_id, is_superadmin: bool, email, ...}
  │
  └─ Заголовки для downstream сервисов:
      X-Request-Cognito-User-Id: <cognito_sub>
      X-Request-Profile-Id: <profile_id>
      X-Request-Is-Superadmin: <true|false>
```

### Модель ролей и пермишенов

```
profile-service: users (profile_id, cognito_id, is_superadmin)
                    │
console-service:    │
  legal_entity_users (profile_id → legal_entity_id, is_admin)
        │
  user_advertiser_roles (legal_entity_user_id → advertiser_role_id, advertiser_id, dsp[])
        │
  advertiser_roles (id, name, permissions JSON, dsp[], advertiser_id nullable)
```

**Три уровня доступа:**
1. **Superadmin** (is_superadmin=true в profile-service) — полный доступ ко всему
2. **LE Admin** (is_admin=true в legal_entity_users) — доступ ко всем advertiser'ам своего юрлица
3. **User** — доступ только к advertiser'ам, назначенным через user_advertiser_roles

### Резолв пермишенов

```
GET console-service /permissions-by-uid/{profile_id}
→ {
    legal_entities: [{
      legal_entity_id, is_admin,
      advertisers: {
        <advertiser_uuid>: {
          roles: [{id, name}],
          permissions: ["Campaigns.read", "MediaPlan.read", ...],
          dsp: ["hybrid", "eskimi"]
        }
      },
      global_permissions: [...]
    }]
  }
```

### Резолв allowed advertiser_ids

```
GET console-service /report-scope-by-uid/{profile_id}
→ { advertiser_ids: ["uuid1", "uuid2"] }
```

- LE Admin: все advertiser'ы юрлица
- User: только advertiser_id из user_advertiser_roles

### DSP-фильтрация (per-user)

Поле `dsp: list[str]` на `user_advertiser_roles` определяет какие DSP-провайдеры видит пользователь для каждого advertiser'а.

```
console-api-gateway:
  ReportScopeService.get_allowed_advertiser_dsp_map(request)
  → None (superadmin, нет ограничений)
  → {advertiser_id: ["hybrid"]} (user видит только Hybrid для этого advertiser'а)
  → {advertiser_id: None} (LE admin, нет ограничений)
```

**Где применяется DSP-фильтр:**
- `GET /campaigns` — фильтр campaign.provider по dsp_map
- `GET /dashboard/metrics` — передается как `advertiser_dsp_map` query param в reports-service, фильтрует кампании в `_fetch_campaigns_for_dashboard`
- `GET /reports/*` — фильтр по `report.dsp_variant` (both/hybrid/eskimi)
- `GET /whoami` — возвращает `dsps: {advertiser_id: [dsp_list]}`

### Guard Middleware (permission checks)

```
console-api-gateway middlewares/guard.py:
  check_permission(request, "Campaigns.read", advertiser_id)
    1. Superadmin? → разрешить
    2. LE Admin для advertiser'а? → разрешить
    3. Есть правило в permissions для advertiser_id? → разрешить/запретить
```

Используется в: media_plan (MediaPlan.read/create), advertiser_budget (MediaPlan.read), а также в кампаниях, креативах и аудиториях (spec 1287).

Кампании, креативы и аудитории проверяются через `services/campaign_access.py`
(`require_advertiser`, `require_campaign`, `require_creative_set`, `require_creative`, `require_rule`).
Порядок: superadmin (без вызовов в console-service) -> scope advertiser'а -> правило -> DSP-фильтр.
403 приходит как `Access denied. Required permission: <rule>`. Admin в матрице = LE Admin.

| Правило | Эндпоинты |
|---------|-----------|
| `Campaigns.read` | `GET /campaigns[/{pk}]`, `/campaigns/{pk}/custom-impression-tracking\|exchange-ids\|entities\|optimisation\|creatives`, `/campaigns/by-advertiser-id/{id}` (+ DSP-фильтр), `/campaigns/report/breakdown/*`, `GET /advertisers/{id}/creative-sets`, `GET /creative-sets/{id}[/creatives]`, `GET /creatives/{id}`, `GET /audience/behavioural[/{id}]` |
| `Campaigns.create` | `POST /eskimi/campaigns`, `/hybrid/campaigns`, `/campaigns` (по `body.advertiser_id`), `POST /advertisers/{id}/creative-sets`, `POST /creative-sets/{id}/creatives`, `POST /audience/behavioural\|dmp` |
| `Campaigns.update` | `PATCH /eskimi\|hybrid/campaigns/{pk}`, `PATCH /campaigns/{pk}`, `POST /campaigns/{pk}/entities/*/activate\|deactivate`, `POST /campaigns/{pk}/optimisation/action`, `POST\|DELETE /campaigns/{id}/creatives[/{creative_id}]`, `PATCH /creative-sets/{id}`, `PATCH /creatives/{id}`, `POST /creatives/{id}/assets/upload\|push`, `POST /audience/behavioural\|dmp/{id}` |
| `Campaigns.delete` | `DELETE /creative-sets/{id}`, `DELETE /creatives/{id}`, `DELETE /audience/behavioural\|dmp/{id}` |
| `MapCampaigns.read` / `.edit` / `.archive` | `GET /campaigns/desync` / `POST\|DELETE /campaigns/sync` / `POST /campaigns/archive` (без advertiser-контекста) |

Дополнительно: `POST /campaigns/sync` проверяет `MapCampaigns.edit` на каждый `advertiser_id` из тела;
`POST /creatives/{id}/assets/push` применяет DSP-фильтр по `body.provider`; campaigns-service при
create/patch кампании отклоняет (422) аудитории `targeting.audiences` другого рекламодателя.

Только superadmin: `POST /campaigns/test-from-media-plan`, `POST /hybrid/campaigns/sync`, `GET /campaigns/integrations`,
`GET /audience/{id}/dmp-ids`, флаг `demo` в теле кампании. `campaign-groups` пока без проверки скоупа.

## Цепочки вызовов

### GET /whoami

```
console-api-gateway
  ├─ profile-service: GET /users/by-cognito-id/{cognito_id}
  │   → {id, email, is_superadmin, ...}
  │
  ├─ console-service: GET /permissions-by-uid/{profile_id}
  │   → legal_entities с advertisers, permissions, dsp
  │
  └─ Сборка ответа:
      → user_profile + legal_entities + dsps: {adv_id: [dsp_list]}
```

### GET /advertisers

```
console-api-gateway
  ├─ Superadmin: GET console-service /advertisers (все)
  │
  └─ Non-admin:
      ├─ GET console-service /report-scope-by-uid/{profile_id}
      │   → allowed advertiser_ids
      └─ GET console-service /advertisers?advertiser_id=[allowed_ids]
```

### GET /campaigns

```
console-api-gateway
  ├─ Superadmin: GET campaigns-service /campaigns (все)
  │
  └─ Non-admin:
      ├─ ReportScopeService → allowed advertiser_ids
      ├─ ReportScopeService → dsp_map
      ├─ Для каждого advertiser_id:
      │   ├─ GuardMiddleware.check_permission("Campaigns.read", adv_id)
      │   └─ GET campaigns-service /campaigns/by-advertiser-id/{adv_id}
      └─ Фильтр: campaign.provider.lower() in dsp_map[adv_id]
```

`GET /campaigns/by-advertiser-id/{id}` в шлюзе доступен только суперадмину (`require_superadmin`) и DSP-фильтр не применяет: пользователь с DSP-ограничением получает 403 и не видит ни основную, ни контрольную кампанию.

### Audiences (behavioural, Eskimi)

```
console-api-gateway routes/eskimi_audiences.py
  ├─ GET /audience/interests?provider=eskimi&view=flat|tree&include_inactive=
  │   ├─ только валидный JWT (справочник общий для всех)
  │   └─ campaigns-service читает таблицу dsp_interest, в Eskimi не ходит
  │       (наполнение: python jobs/sync_interests.py --provider eskimi, cron раз в сутки)
  │
  ├─ GET /audience/behavioural?advertiser_id=...
  │   ├─ не-суперадмин без advertiser_id → 422 на шлюзе
  │   └─ check_permission("Campaigns.read", advertiser_id)
  │
  ├─ GET|POST|DELETE /audience/behavioural/{id}
  │   ├─ шлюз сначала GET в campaigns-service за advertiserId аудитории
  │   ├─ check_permission("Campaigns.read" | "Campaigns.create" | "Campaigns.update" | "Campaigns.delete", advertiserId)
  │   └─ advertiserId = null (legacy-строка) → доступна только суперадмину
  │
  └─ POST /audience/behavioural
      └─ check_permission("Campaigns.create", body.advertiserId)

campaigns-service routes/eskimi_audiences.py
  ├─ валидация interestIds по dsp_interest и country по dsp_country → 422 до вызова DSP
  ├─ POST audience/behavioural/create в Eskimi (внешние ID интересов), затем
  │   запись eskimi_behavioural_audience + eskimi_behavioural_audience_interest
  └─ DELETE: 409, если аудиторию использует не архивная Eskimi-кампания
      (targeting.audiences.include/exclude)
```

Все ID интересов и аудиторий в нашем API - внутренние PK; внешние ID Eskimi
подставляются только в payload к DSP.

### Создание/редактирование кампании: раздельные DTO по DSP (spec 0555-separate-dto)

Два поколения роутов на один и тот же реестр `campaign`; права - `Campaigns.create` / `Campaigns.update` (spec 1287), флаг `demo` - только superadmin.

```
console-api-gateway routes/provider_campaign_write.py (новые)
  ├─ POST/PATCH /eskimi/campaigns[/{campaign_pk}]  → Gateway*Eskimi*Body
  ├─ POST/PATCH /hybrid/campaigns[/{campaign_pk}]  → Gateway*Hybrid*Body
  ├─ campaign_access (Campaigns.create по body.advertiser_id / Campaigns.update по кампании),
  │   extra="forbid", без provider в теле (путь задаёт DSP)
  └─ без response_model: ответ проксируется как есть (без вырезания полей)
        │ POST/PATCH + X-Request-* заголовки, json exclude_unset
        ▼
campaigns-service routes/provider_campaign_write.py
  ├─ Eskimi*CampaignCreate/PatchBody, Hybrid*CampaignCreate/PatchBody
  │   (services/campaign_write/bodies.py, extra="forbid")
  ├─ PATCH на кампанию другого провайдера → 404 "Campaign {pk} is not
  │   an/a <Provider> campaign" (get_provider_campaign_or_404)
  └─ create/patch_eskimi_campaign, create/patch_hybrid_campaign
      (services/campaign_write/eskimi.py, hybrid.py - без сравнений провайдера,
      тело уже типизировано по DSP)

console-api-gateway routes/campaigns_registry.py (старые, deprecated=True)
  ├─ POST /campaigns, PATCH /campaigns/{campaign_pk}
  └─ единственный вход для Trackadero-кампаний (своего DTO у Trackadero нет)
        ▼
campaigns-service routes/campaigns_registry.py → create/patch_internal_campaign
  → services/campaign_write/legacy.py (create/patch_legacy_campaign)
      ├─ provider = body.provider or Trackadero
      ├─ PATCH: body.provider задан и != текущего провайдера кампании
      │   → 422 "Changing campaign provider is not supported"
      ├─ reject_foreign_fields + to_provider_body → эскимо/hybrid.py как выше,
      │   либо trackadero.py (работает на старом теле, DSP не участвует)
      └─ log_data_flow("campaign.legacy_route.used", method, provider, campaign_id)
          - по этим событиям видно, когда старые роуты можно удалять
```

### Incremental lift кампания Eskimi (spec 0555-incrementality-test-creation)

`POST /eskimi/campaigns` с блоком `incrementality` создаёт пару: основную и тестовую (контрольную) кампании.

```
console-api-gateway routes/provider_campaign_write.py
  └─ GatewayEskimiCampaignCreateBody.incrementality {testCreativeId, audiencePct, startDelayDays}
     (extra="forbid"; доступ как у POST /eskimi/campaigns; в PATCH блока нет)
        ▼
campaigns-service create_eskimi_campaign
  ├─ валидация тела: тестовый креатив в creative_ids, остаётся >= 1 другой,
  │   date_from + delay <= date_to, нет demo
  ├─ create основной (без тестового креатива) -> Eskimi campaign/banner/create
  ├─ create тестовой (date_from + N дней, бюджет x X%, только тестовый креатив,
  │   остальное как у основной) -> Eskimi; строка incrementality_test (status=scheduled)
  └─ status=approve: approve тестовой, затем approve основной; commit
      отказ до approve - без commit, лог incrementality.create.orphan;
      отказ approve основной - best-effort stop тестовой, orphan, 502
```

- Отложенный старт: Eskimi стартует тестовую сам по `dates.from` (`auto_start=1`), отдельной джобы нет.
- PATCH основной зеркалится в тестовую (только переданные поля, основная главнее; `date_from` сдвигается на задержку, бюджет пересчитывается по `audience_pct`, статусы pending/approve/active -> stop/approve/start). Тестовую можно менять напрямую - основная не затрагивается.
- Списки `GET /campaigns`, `/campaigns/by-advertiser-id/{id}`, `POST /campaigns/by-advertiser-ids` по умолчанию не содержат тестовые кампании; шлюз параметр `include_incrementality_tests` не прокидывает. Следствие: агрегаты reports-service (читают те же эндпоинты без флага) не видят затраты, показы и приезды тестовой кампании. Исключение - маппинг ингеста сессий, он передаёт флаг (см. "Ингест сессий").
- Детали campaigns-service (код: `services/incrementality_service.py`, `services/campaign_write/eskimi.py`):
  - Тестовая строится `build_test_body` и создаётся теми же функциями, что основная; бюджет = сумма основной x `audiencePct`/100, half-up до целого (`amount` целое). Результат < 1 - 422 (а не подмена на 1: иначе искажается доля X%).
  - Зеркалирование main -> test: уходят только переданные в патче поля, кроме `creative_ids`. Имя зеркалится с суффиксом `INCREMENTALITY_TEST_NAME_SUFFIX` (осознанное расширение R3/R6, где имя указано только для create). Статус тестовой решается до пуша основной: `approve` при уже одобренной тестовой пропускается, непригодная к approve/start тестовая даёт 422 до любого пуша.
  - `creative_ids` тестовой обязаны остаться `[test_creative_id]`, тестовый креатив нельзя добавить в основную (в том числе через `POST /campaigns/{id}/creatives`).
  - Архивация: основная архивирует и тестовую; пакет `POST /campaigns/archive` с тестовой без основной целиком отклоняется 409 до начала архивации.
  - Конфиг: `INCREMENTALITY_DEFAULT_DELAY_DAYS` (14), `INCREMENTALITY_MAX_AUDIENCE_PCT` (50), `INCREMENTALITY_TEST_NAME_SUFFIX`. События `log_data_flow`: `incrementality.create.start|complete|orphan`, `incrementality.mirror.complete|failed`. Миграция `h8i9j0k1l2m3_incrementality_test.py`.
- В ответах `incrementality` и `incrementality_role`; поля объявлены в `CampaignResponse` шлюза, иначе `response_model` их вырежет.

### Incremental lift кампания Hybrid (spec 1471-hybrid-incrementality-test-creation)

`POST /hybrid/campaigns` с тем же блоком `incrementality` создаёт пару по правилам Eskimi; провайдер-специфика спрятана в адаптере `services/incrementality_providers.py` (`provider_for(campaign)`).

```
console-api-gateway GatewayHybridCampaignCreateBody.incrementality
        ▼
campaigns-service create_hybrid_campaign -> _create_hybrid_pair
  ├─ валидация: правила Eskimi, старт контрольной = start_at + N (строго < end_at),
  │   каждая сумма бюджета после x X% >= 1
  ├─ create+push контрольной ПЕРВОЙ (startAt + N дней, budget/totalAmount x X%,
  │   только тестовый креатив, имя + суффикс) -> DspAds/AddOrUpdate
  ├─ create+push основной (без тестового креатива)
  └─ строка incrementality_test (status=scheduled), commit
      отказ на контрольной - 502, без commit (уже принятое объявление ставится на паузу);
      отказ на основной - DisablePerAd объявлений контрольной (best effort),
      rollback, лог incrementality.create.orphan, 502
```

- Контрольная идёт первой: в Hybrid нет модерации, а будущий `startAt` не даёт "сироте" тратить бюджет. Откат - пауза (`DisablePerAd`), не `DeleteOne` (необратим).
- Отложенный старт делает сам Hybrid по `startAt`, джобы запуска нет. В Hybrid сравниваются `full-info` пары: отличаются только `startDate`, `multiPriceLimitations` (бюджет), `campaignName` и объявления.
- Отличие правила статусов (`status_mirror_rule` с параметром провайдера): при `approve`/`active` основной контрольная в тесте `scheduled` тоже получает `active` (у Eskimi её запускает джоба). Дальше статус Hybrid-теста при зеркалировании меняется по правилам Eskimi и ведётся джобой контроля (spec 1471-hybrid-incrementality-reach-control; до неё статус был заморожен в `scheduled`).
- Статус в Hybrid - только `isAvailable` в полном payload (`false` лишь у `draft`), поэтому `pending`/`stopped` и архивация не выключают основную в DSP; это существующий дефект Hybrid-статусов, не incrementality. Объявление контрольной при остановке теста (архивация, стоп при `paused_by_limit`) выключается отдельным `DisablePerAd` после push.
- Зеркалирование и прямые патчи - как у Eskimi: `start_at` сдвигается на задержку, бюджет и имя пересчитываются, `creative_ids` не зеркалятся; патч контрольной на основную не влияет.
- Архивация: `PATCH is_archived=true` основной архивирует обе. `POST /campaigns/archive` работает по снимку `hybrid_campaign`, у кампаний, созданных через `/hybrid/campaigns`, снимка нет до синка ("not found"); контрольная без основной - 409 в обоих путях.
- Джоба контроля X% (ниже) по умолчанию обрабатывает только Hybrid-тесты, см. "Hybrid в джобе контроля".

#### Контроль X% аудитории (spec 0555-incrementality-reach-control)

Джоба `campaigns-service/jobs/incrementality_controller.py` (внешний cron раз в час) держит охват тестовой кампании в пределах `audience_pct` от охвата основной.

```
cron -> jobs/incrementality_controller.py [--dry-run] [--test-id N ...]
  ├─ pg_try_advisory_lock(INCREMENTALITY_JOB_LOCK_KEY) на отдельном соединении
  │   (занят -> выход 0, событие incrementality_controller.skipped_locked)
  ├─ выборка id тестов: status не finished/failed, основная провайдера из --provider, не в архиве и не demo
  └─ для каждого теста (строка перечитывается SELECT ... FOR UPDATE):
      ├─ Eskimi: GET campaign/status/get (основная, тестовая),
      │   GET report/totals x2 (охват каждой отдельно, окно test_start_date..сегодня)
      ├─ decide(facts) - чистая функция в services/incrementality_control.py
      ├─ POST campaign/stop|start/{test} (только тестовая; основную джоба не трогает)
      └─ UPDATE incrementality_test (status, last_*) + INSERT incrementality_test_event
```

- Статусы теста: `scheduled`, `running`, `paused_by_limit`, `paused_by_main`, `finished`, `failed`; `finished` и `failed` конечные. Каждое решение (включая "ничего не делать") - строка `incrementality_test_event` (`action`, `reason`, охваты, доля, статусы DSP, `dry_run`).
- Гистерезис: остановка при доле `>= audience_pct - INCREMENTALITY_STOP_MARGIN_PCT`, возобновление при `<= audience_pct - INCREMENTALITY_RESUME_GAP_PCT`; между порогами для `running` и `paused_by_limit` действий нет, а тест в `scheduled` или `paused_by_main` (тестовая остановлена не лимитом) возобновляется и там: `start`, если тестовая `stopped`, статус `running`. Пока `reach_main < INCREMENTALITY_MIN_MAIN_REACH`, решение по доле не принимается. Без прочитанного статуса DSP (`dsp_error`) или без охвата (`reach_unavailable`) действие не выполняется; обе причины пишутся событием `error` и дают код выхода 1.
- `paused_by_limit` переживает остановку и повторный запуск основной: ручной `PATCH` основной в `pending`/`active`/`approve` статус не зеркалит и такую тестовую не запускает (при `pending` вызывается идемпотентный `stop` тестовой на случай ручного запуска), возобновляет её только джоба по порогу. Из `running`/`paused_by_main` ручной `active` основной тестовую запускает, из `paused_by_main` тест возвращается в `running`; `pending` переводит `scheduled`/`running` в `paused_by_main`.
- `PATCH is_archived=true` основной переводит тест в `finished` (`finished_at`) и останавливает тестовую в DSP (для Hybrid - `DisablePerAd` объявления тестовой после push); `status` из того же патча в тестовую не зеркалится. Жёсткая архивация (`POST /campaigns/archive`) удаляет `campaign`, а строка теста и её журнал событий удаляются каскадом.
- Блокировки: джоба перечитывает каждый тест `FOR UPDATE` и держит строку на время вызовов Eskimi по нему; `PATCH` основной и тестовой берёт строку теста `FOR UPDATE` первой, поэтому не пересекается с прогоном по этому тесту. Ожидание в PATCH ограничено `INCREMENTALITY_PATCH_LOCK_TIMEOUT_MS` (5000, `0` - без ограничения), при превышении 409 "The incrementality test is being evaluated, retry shortly". Ожидание блокировки в самой джобе не ограничено.
- Настройки (env): `INCREMENTALITY_STOP_MARGIN_PCT` (1.0, >= 0), `INCREMENTALITY_RESUME_GAP_PCT` (2.0, строго больше STOP_MARGIN), `INCREMENTALITY_MIN_MAIN_REACH` (1000, >= 1), `INCREMENTALITY_JOB_LOCK_KEY` (125001), `INCREMENTALITY_PATCH_LOCK_TIMEOUT_MS` (5000). Неверные значения - джоба не стартует (код 1). При создании теста `audiencePct` должен быть строго больше `INCREMENTALITY_RESUME_GAP_PCT`, иначе порог возобновления недостижим (422).
- Локальная проверка без реального Eskimi: эмулятор `tools/eskimi_emulator/` (`ESKIMI_API_BASE` в env процесса джобы), сценарии в его `README.md`.
- Код выхода 1, если хотя бы один тест обработан с ошибкой (в том числе нет охвата в отчёте). Ответ карточки кампании дополнен `last_ratio_pct`, `last_reach_main`, `last_reach_test`, `last_checked_at` (объявлены и в `CampaignResponse` шлюза).
- Миграция `i9j0k1l2m3n4_incrementality_control.py` (поверх `h8i9j0k1l2m3`): колонки `last_*`, `finished_at`, CHECK на статусы, таблица `incrementality_test_event`. Расписание cron в репозитории не описано, его настраивает DevOps.

#### Hybrid в джобе контроля (spec 1471-hybrid-incrementality-reach-control)

Флаг `--provider {hybrid,eskimi}` повторяемый, по умолчанию `hybrid` (интеграция с Eskimi приостановлена): `active_tests_stmt` фильтрует тесты по `Campaign.provider` основной (`Hybrid`/`Eskimi`, регистр campaigns-service). Тест провайдера, не выбранного флагом, отбрасывается одной строкой лога, как и прочие неактивные `--test-id`. `--provider hybrid --provider eskimi` обрабатывает оба, поведение Eskimi как в 0555. Раннер работает через адаптер провайдера (`provider_for(main)`: `dsp_status`, `reach`, `pause_test`, `resume_test`, `report_today`), `decide()` и пороги общие.

```
cron -> jobs/incrementality_controller.py [--provider hybrid|eskimi ...] [--dry-run] [--test-id N ...]
  └─ Hybrid-тест:
      ├─ GET /api/Campaigns/{id}/full-info (основная; контрольная + её ads[adId].isAvailable)
      │   -> active / stopped / expired_date / deleted ("Campaign not found", нет объявления)
      ├─ GET historical-runtime-info x2: dateFrom = test_start_date,
      │   dateTo = сегодня по HYBRID_REPORT_TZ (Europe/Moscow) + 1 день (dateTo исключающий)
      ├─ decide(facts, stop_test)
      └─ GET DspAds/DisablePerAd | EnablePerAd ?id=<adId контрольной> (основную не трогает)
```

- Чтение статуса и охвата идёт на `HYBRID_DSP_API_BASE` (по умолчанию prod), запись Disable/EnablePerAd - на `HYBRID_DSP_WRITE_API_BASE` (по умолчанию stage). Для проверки на stage оба переключаются на stage env-переменными процесса джобы.
- adId контрольной - `provider_bindings["Hybrid"]["adId"]` креатива `test_creative_id`. Повторные Disable/EnablePerAd Hybrid принимает как успех (проверено на stage, тикет 03).
- Полный push (любой PATCH основной или контрольной) включает объявление контрольной (`isAvailable=true` для всех статусов кроме `draft`); паузу джобы возвращает следующий запуск, окно до часа.
- Ручная остановка: `stopTest` (gateway, alias) / `stop_test` в PATCH основной Hybrid-кампании, колонка `incrementality_test.stop_test` (миграция `c9d0e1f2a3b4`). `true` - только отдельным патчем (с другими полями 422), push не делает, `DisablePerAd` до commit, ошибка Hybrid - 502 без сохранения; `false` разрешён вместе с другими полями. Пока признак стоит, джоба не включает контрольную, выключает крутящуюся, пишет событие `manual_stop` и warning (и при сбое чтения охвата: причина остается `manual_stop`, ошибка уходит в `error`), статус теста не меняет. Удалённая в Hybrid контрольная при флаге переводит тест в `failed` (`test_unstartable`), проверка идёт раньше ветки `manual_stop`. На контрольной 409, без теста 422, на `finished`/`failed` 409. Поле отдаётся в блоке `incrementality` GET кампании (и в `CampaignResponse` шлюза).
- Повторный STOP при `paused_by_limit` и крутящейся контрольной (в мёртвой зоне и в warmup) делается только для Hybrid: раннер выставляет `ControlFacts.push_undoes_pause` из `adapter.stops_after_push`; Eskimi ведёт себя как в 0555.
- Hybrid `dsp_status` контрольной: у контрольной одно объявление, и `campaign.isAvailable` в full-info повторяет его состояние (на stage `DisablePerAd` и `EnablePerAd` меняют оба флага). Поэтому выключенная кампания или объявление при неистёкшем сроке - `stopped` (возобновляемый статус), нет объявления в `ads` - `deleted`, срок прошёл - `expired_date`. Выключение кампании мимо консоли от паузы джобы не отличить, отдельной ветки для него нет.
- Миграция `d0e1f2a3b4c5`: добавляет `incrementality_test_event.dry_run`, если её нет (`i9j0k1l2m3n4` выходит рано на БД, созданной `create_all`); downgrade пустой.
- Описание поведения для менеджеров и QA: `docs/hybrid-incrementality-control.md`.

### Креативы Eskimi: только из консоли (TRDR-1313)

Наборы, собранные в кабинете Eskimi, к кампании не подключаются: поля
`external_creative_set_ids` и роута синка больше нет (ADR 0001 campaigns-service).
Все креативы приходят из консоли, набор кампании создаёт наш push. Видео-креативы
(IBV и VAST) - см. `docs/eskimi-video-creative-flow.md`.

### GET /media-plan/

```
console-api-gateway
  ├─ Superadmin: GET console-service /media-plan/ (все)
  │
  ├─ Non-admin + advertiser_id:
  │   ├─ GuardMiddleware.check_permission("MediaPlan.read", advertiser_id)
  │   └─ GET console-service /media-plan/?advertiser_id=...
  │
  └─ Non-admin без advertiser_id:
      ├─ ReportScopeService → allowed advertiser_ids
      └─ Для каждого: GET console-service /media-plan/?advertiser_id=...
```

### GET /advertiser-budget/

```
console-api-gateway
  ├─ Superadmin: GET console-service /advertiser-budget/ (все)
  │
  ├─ Non-admin + advertiser_id:
  │   ├─ GuardMiddleware.check_permission("MediaPlan.read", adv_id)
  │   └─ GET console-service /advertiser-budget/?advertiser_id=...
  │
  └─ Non-admin без advertiser_id:
      ├─ ReportScopeService → allowed advertiser_ids
      └─ Для каждого: check MediaPlan.read + GET console-service /advertiser-budget/?advertiser_id=...
```

### Dashboard Metrics

```
GET /dashboard/metrics?period-from=...&period-to=...&advertiser=UUID
│
├─ console-api-gateway
│   ├─ _apply_dashboard_scope → валидация + фильтр advertiser_ids
│   ├─ ReportScopeService → dsp_map
│   ├─ params["advertiser_dsp_map"] = JSON(dsp_map)
│   └─ Проксирует в reports-service
│
└─ reports-service (controllers/get_dashboard_metrics.py)
    │
    ├─ console-service: бюджеты с дневной разбивкой
    │   POST /internal/advertiser-budget/overlapping
    │   → budget_day_keys: Set[(date, advertiser_id, country_id)]
    │   → daily planned values (impressions, budget, conversions)
    │
    ├─ campaigns-service: кампании рекламодателей
    │   POST /campaigns/by-advertiser-ids {advertiser_ids: [...]}
    │   → {adv_id: [{campaign_id, provider, origin}]}
    │   → Фильтрация по dsp_map (если передан)
    │
    ├─ campaigns-service: actual impressions/clicks/reach per day (DSP stats)
    │   POST /hybrid/runtime-info, GET /eskimi/campaign-report-by-date
    │   → {(date, campaign_id, country): {impressions, clicks, reach}}
    │
    ├─ PostgreSQL (reports): conversions из ADVERTISER_SUMMARY отчетов
    │   report.print.trips_by_country → {country_id: {date: count}}
    │   Фильтрация по budget_day_keys
    │   ⚠️ Ключи: str(report.advertiser_id) для совпадения с budget_day_keys (UUID→str fix)
    │   → {(date, advertiser_id, country_id): conversions_count}
    │
    ├─ ClickHouse: reach per budget slice
    │   → unique vid count per (advertiser, country, date_range)
    │
    ├─ console-service: budget_base_map (CPM/CPA per advertiser)
    │   → actual_budget = cpm * impressions / 1000 или cpa * conversions
    │
    └─ Сборка ответа: для каждого бюджета, для каждого дня
        → planned vs actual (impressions, clicks, reach, conversions, budget)
```

- Контрольные (тестовые) кампании incrementality-теста исключены из всех агрегатов дашборда (spec 0555-incrementality-test-stats, R4): кампании берутся из `/campaigns/by-advertiser-ids` без флага `include_incrementality_tests`, поэтому показы, клики, охват и затраты контроля в `media-stats/daily` не запрашиваются. Затраты считаются по ставке медиаплана (CPM x показы), показы контроля увеличили бы счёт клиенту. Регрессионный тест: `reports-service/tests/unit/controllers/test_incrementality_control_excluded.py`.
- `get_actual_metrics` (`controllers/get_dashboard_metrics.py:154`) нигде не вызывается и фильтрует сессии `events` только по `advertiserid`. После R5 сессии контроля лежат в `events` с настоящим `advertiserid`, поэтому при подключении функции нужен фильтр `campaignid IN (...)` по кампаниям из списка без флага.

### Dashboard Arrivals

```
GET /dashboard/arrivals?period-from=...&period-to=...&advertiser=UUID&conversion-mode=false
│
├─ console-api-gateway → reports-service
│
└─ reports-service (controllers/get_dashboard_arrivals.py)
    │
    ├─ conversion_mode=false:
    │   ├─ campaigns-service: campaign_ids + providers для advertiser UUID
    │   │   GET /campaigns/by-advertiser-id/{uuid}
    │   │
    │   └─ ClickHouse: запрос trip_facts
    │       WHERE first_track_ts IN period
    │       AND (campaignids, source) match кампаниям
    │       GROUP BY round(lat, cluster_accuracy), round(lon, cluster_accuracy)
    │       → [{lat, lon, num, country_en, country_id}, ...]
    │
    └─ conversion_mode=true:
        ├─ console-service: бюджеты (budget_day_keys)
        ├─ PostgreSQL (reports): ADVERTISER_SUMMARY → conversion_dates
        ├─ trips-service: трипы по conversion_dates
        └─ ClickHouse: trip_facts батчами по 200 → geo clusters
```

- Приезды считаются только по `(campaignids, source)` кампаний из `/campaigns/by-advertiser-id/{uuid}` без флага, поэтому приезды аудитории контрольной кампании incrementality-теста в дашборд не попадают (spec 0555-incrementality-test-stats, R4). То же для live/freeze, media plan summary (отбор по `media_plan_id`: контроль наследует медиаплан основной, но в список не приходит), stopover, flowave (`sessions_daily_agg` по `campaignid`) и снапшотов `report_trip_facts`.
- Флаг `include_incrementality_tests` передаёт только `get_campaigns_dest_place_mapping` (ингест сессий). Поведенческие тесты в `test_incrementality_control_excluded.py`: фейковый campaigns-service отдаёт контроль только с флагом, а тесты проверяют, что id контроля не попадает в SQL ClickHouse, `campaign_ids` для trips-service, тела `media-stats/daily` и Eskimi reports, а затраты дашборда и media performance равны затратам одной основной кампании. Если контроллер начнёт передавать флаг, соответствующий тест упадёт.
- Если у отчёта advertiser/media plan summary нет кампаний session-source (`_campaign_clause` -> `(False, {})`), статистика пустая: `get_advertiser_summary_stats` отдаёт нулевую статистику без запроса в ClickHouse, а заморозка `report_trip_facts` только чистит старый снапшот и ничего не вставляет. Раньше в этом случае запрос шёл без фильтра по кампании и рекламодателю и считал трипы всех рекламодателей. Так же уже работали flowave (`resolve_trip_base`) и trips-service (пустой список -> None).
- Остаточный эффект: VID, видевший и основную, и контрольную кампанию, даёт одну строку `trip_facts` с обоими id в `campaignids`. Трип засчитывается основной, но сессии контроля входят в `session_points` (метрики "сессий на трип", страна первой сессии), а `last_campaignid` может указывать на контроль. Решение - в спеке lift (PRD §4 исключает такие VID из lift).

### Reports (Media/Stopover/Advertiser-Summary)

```
GET /reports/media (или /stopover, /advertiser-summary)
│
├─ console-api-gateway
│   ├─ ReportScopeService → allowed advertiser_ids
│   ├─ Фильтр: report.advertiser_id in allowed
│   ├─ ReportScopeService → dsp_map
│   └─ Фильтр: report.dsp_variant == user_variant
│       (both→оба DSP, hybrid→только hybrid, eskimi→только eskimi)
│
└─ reports-service: GET /advertiser-summary/ (или /media/, /stopover/)
    → [{id, type, advertiser_id, dsp_variant, date_start, date_end, status, print, ...}]
```

### Reports XLSX Export

```
GET /reports/media/{report_id}/xlsx
│
├─ console-api-gateway → reports-service
│
└─ reports-service
    ├─ build_media_report_json (пересчет данных)
    ├─ enrich_print_for_report_builder
    └─ POST report-builder (:3000) /media/build-report
        → XLSX binary response
        ⚠️ report-builder валидирует advertiser_id как @IsString (было @IsMongoId до фикса)
```

### Назначение ролей

```
POST /roles/profile-roles
│
├─ console-api-gateway
│   ├─ UserService.get_current_user_info → проверка авторизации
│   └─ UserRoleService.set_user_roles
│       → PUT console-service /users/{profile_id}/roles
│         body: {roles: [{id, advertiser_id, dsp}, ...]}
│
└─ console-service
    ├─ Валидация: роли существуют, advertiser'ы доступны
    ├─ Удаление ролей, отсутствующих в новом наборе
    ├─ Создание новых назначений (UserAdvertiserRole с dsp)
    └─ Обновление dsp у существующих назначений
```

### Ингест сессий (jobs/ingest.py)

```
python jobs/ingest.py --type sessions_general --date DD-MM-YYYY [--end-date DD-MM-YYYY]

reports-service controllers/sessions_controller.py
  ├─ _load_media_campaign_mapping / _load_stopover_campaign_mapping
  │   └─ services/campaigns_by_advertiser_services.py get_campaigns_dest_place_mapping
  │       ├─ PostgreSQL advertiser_reports (type MEDIA | STOPOVER) -> advertiser_ids
  │       ├─ console-service GET /advertisers -> place_id (dest_place)
  │       └─ campaigns-service POST /campaigns/by-advertiser-ids?include_incrementality_tests=true
  │           -> {campaign_id: (place_id, campaign_id, advertiser_id)}
  └─ ClickHouse: чистка партиции дня, INSERT в events с LEFT JOIN по маппингу
      -> campaignid, advertiserid, dest_place; дальше trip_facts, sessions_daily_agg
```

- Маппинг включает тестовые (контрольные) кампании incrementality-теста (spec 0555-incrementality-test-stats, R5). Без флага campaigns-service их не отдаёт, и сессии контроля легли бы в `events` с пустыми `campaignid`/`advertiserid`/`dest_place` и выпали бы из `trip_facts`. Привязка делается только в момент ингеста: потерянные дни восстанавливаются лишь перезаливкой сессий, а эти данные нужны для расчёта lift.
- Флаг передаёт только маппинг ингеста (`CampaignsService.get_campaigns_by_advertiser_id(s)`, по умолчанию `False`, query-параметр уходит только при `True`). Все агрегаты reports-service (дашборд, отчёты, затраты и показы) вызывают клиент без флага и фильтруют по `campaignid` из списков без тестовых, поэтому сессии и приезды контроля в них не попадают.

### Аналитика Hybrid: разрезы и сводка (spec XXXX-hybrid-campaign-breakdowns)

Статистика Hybrid-кампаний по разрезам (объявления, SSP, домены/приложения, гео,
устройства, инвентарь) хранится в PostgreSQL campaigns-service (таблицы
`hybrid_*_stats`) и наполняется из ClickHouse `events`; на read-пути Hybrid DSP
не вызывается.

Синк (cron у DevOps, расписание в репозитории не хранится):

```
python jobs/sync_hybrid_breakdown_stats.py --days-back 2
# бэкфилл истории (разовый): --date-from <сегодня минус 365> --date-to <вчера>

cron -> campaigns-service jobs/sync_hybrid_breakdown_stats.py
  ├─ Hybrid-кампании из реестра campaign (provider = Hybrid, не demo)
  ├─ день-за-днем, 7 разрезов (campaign, ads, ssps, sites, geo, devices, inventory):
  │   reports-service: GET /internal/hybrid-stats/daily?date=&breakdown=
  │   → ClickHouse events: сессии дня по (campaignids, source)
  │   → идемпотентный upsert hybrid_{ads,ssps,sites,geo,devices,inventory,campaign}_stats
  ├─ день без данных (нет партиции) - пропуск с warning (hybrid_breakdowns.day_empty)
  └─ диапазон глубже HYBRID_BREAKDOWN_MAX_HISTORY_DAYS (365) - отказ с exit 2
```

Суточный прогон запускается после ингеста сессий за «вчера» (`jobs/ingest.py`
выше): `--days-back 2` повторно переписывает «вчера» идемпотентным upsertом,
поэтому недогрузка паркетов в S3 к моменту ночного синка закрывается сама,
без второго расписания. События прогона: `hybrid_breakdowns.start`, `.day_empty`,
`.db_upsert.complete`, `.complete` (data_flow_log + stdout).

Чтение (страница аналитики Hybrid-кампании):

```
GET /campaigns/report/breakdown/{tab}?campaign_pk&date_from&date_to
│
├─ console-api-gateway routes/campaigns_registry.py
│   ├─ campaign_access.require_campaign("Campaigns.read", campaign_pk)
│   ├─ тестовая кампания incrementality-теста: downstream 409 передается как есть
│   └─ ветвление по провайдеру кампании:
│       ├─ Eskimi → /eskimi/campaigns/report/breakdown/{tab} (как раньше)
│       └─ Hybrid → словарь имен вкладок (creatives→ads, exchanges→ssps,
│           placements→inventory, остальные один в один)
│           → /hybrid/campaigns/report/breakdown/{tab}
│
└─ campaigns-service routes/hybrid_campaign_breakdowns.py
    ├─ PostgreSQL: таблицы hybrid_*_stats за период (Hybrid DSP не вызывается);
    │   пустой период - пустой список, не ошибка
    └─ reach за период: reports-service GET /internal/hybrid-stats/reach
        → ClickHouse sessions_daily_agg / stopover_sessions_daily_agg
```

Вкладки: ads, ssps, sites, geo, devices, inventory; сводка -
`GET /campaigns/report/summary` (итоги за период + уникальный reach, дни не
суммируются). 409 тестовой кампании содержит `original_campaign_id`; в ads
оригинала строки контроля приходят в блоке `test_rows`.

### Генерация отчетов (Cron Job)

```
python jobs/create_report.py --type advertiser_summary --range weekly

reports-service:
  ├─ console-service: GET все advertiser_ids
  │
  └─ Для каждого advertiser + date_range:
      ├─ Создает 3 варианта: dsp_variant = both / hybrid / eskimi
      │
      ├─ create_advertiser_summary_report:
      │   ├─ Удаляет дубликаты (same adv_id + date range)
      │   ├─ Наследует фильтры от последнего APPROVED отчета
      │   ├─ Проверяет advertiser_reports (STOPOVER type → stopover filters)
      │   │   ⚠️ .limit(1) на scalar_one_or_none (фикс дублей)
      │   └─ Считает stats из ClickHouse → report.print
      │
      ├─ create_media_report:
      │   ├─ Проверяет advertiser_reports (MEDIA type) ⚠️ .limit(1)
      │   ├─ Проверяет наличие бюджетов в периоде
      │   └─ build_media_report_json → stats в print
      │
      └─ create_stopover_report:
          ├─ Проверяет advertiser_reports (STOPOVER type) ⚠️ .limit(1)
          ├─ Проверяет наличие бюджетов
          └─ build_stopover_report_json → stats в print
```

## Маппинг идентификаторов

### Advertiser ID

Три формата ID рекламодателя в разных контекстах:

| Где | Формат | Пример |
|----|--------|--------|
| console-service, reports (PostgreSQL) | UUID | `3e0b3d68-3360-4074-a176-20283a78638b` |
| ClickHouse trip_facts.advertiserid | Hybrid Mongo ID | `66aa47067bc72f3cdc3b4b9f` |
| ClickHouse events (Eskimi) | UUID (свой) | `78c83690-99cb-407e-ad7b-843b1c383752` |

Маппинг: UUID → campaigns-service (`/campaigns/by-advertiser-id/{uuid}`) → campaign_ids + provider → ClickHouse фильтр по `(campaignids, source)`.

### Country ID

Hybrid Mongo ID формат: `535d61c000006400020000c7`, `535d61c0000064000200003d` и т.д. Используется в:
- console-service: `advertiser_budget.hybrid_country_id`
- ClickHouse: `trip_facts.dept_countries[]`, `events.payload_js.dept_country`
- reports (PostgreSQL): `report.print.trips_by_country` ключи, `report.setting.dept_country_id`
- campaigns-service: `campaign.origin`

## Известные нюансы и фиксы

### UUID vs String в dashboard metrics

В `get_conversions_per_day` (reports-service) ключи budget_day_keys содержат advertiser_id как строки (из HTTP-ответа console-service), а `report.advertiser_id` — UUID из SQLAlchemy. Необходимо приведение через `str()` при построении ключей и сравнении.

### Дубли в advertiser_reports

Таблица `advertiser_reports` не имеет UNIQUE constraint на `(advertiser_id, type)`. Запросы с `scalar_one_or_none()` падают при дублях. Фикс: `.limit(1)` перед `scalar_one_or_none()`.

### Ключевое расхождение: Arrivals vs Conversions

**Arrivals (conversion_mode=false):**
- Источник: ClickHouse trip_facts напрямую
- Фильтры: период + кампании рекламодателя (ВСЕ кампании, ВСЕ страны)
- Не использует budget_day_keys

**Conversions (metrics):**
- Источник: PostgreSQL reports.print.trips_by_country (ADVERTISER_SUMMARY)
- Фильтры: период + budget_day_keys (только страны с бюджетами)
- Еженедельные снимки, могут отставать от ClickHouse

**Типичные причины расхождений:**
1. Фильтр по странам: Arrivals — ВСЕ страны, conversions — только бюджетные
2. Снимок vs живые данные: Отчеты еженедельно, trip_facts обновляется непрерывно
3. Eskimi vs Hybrid: Eskimi-кампании могут генерировать impressions (events), но не trip_facts

### report-builder валидация

report-builder (NestJS) валидирует `advertiser_id` через `@IsString()`. Ранее использовался `@IsMongoId()`, который отклонял UUID-формат после миграции reports-service на UUID.

### DSP casing

- console-service хранит DSP в lowercase: `"hybrid"`, `"eskimi"`
- campaigns-service хранит provider в capitalized: `"Hybrid"`, `"Eskimi"`, `"Trackadero"`
- При сравнении: `campaign.provider.lower() in dsp_list`
