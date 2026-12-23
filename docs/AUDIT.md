# Проверка НИР 3

## Матрица готовности

| Сценарий | Реализация | Что проверяется отдельно |
|---|---|---|
| Route | [iOS](../apps/walkie_ios/Walkie/Infrastructure/API/LiveRoutesAPI.swift), [HTTP](../apps/walkie_backend/src/walkie_api/routers/routes.py), [версии плана](../apps/walkie_backend/src/walkie_api/services/generation.py) | Для реальных улиц нужны каталог и [граф OSRM](../apps/walkie_backend/docs/walking_routes.md) |
| Together | [Групповой API](../apps/walkie_backend/src/walkie_api/routers/groups.py), [правила](../apps/walkie_backend/src/walkie_api/services/groups.py), [варианты](../apps/walkie_backend/src/walkie_api/services/group_planning.py) | Путь из iOS по ссылке проверяется на отдельном стенде. Сквозная привязка рабочего API к TG13 не подтверждена |
| Pro | [Показ](../apps/walkie_ios/Walkie/Features/Profile/ProfileView.swift), [фиксация клика](../apps/walkie_backend/src/walkie_api/services/account.py) | Клик выражает намерение. Продаж в сводке нет |

## От запроса до прогулки

Примеры показывают тела запросов и сокращённые ответы [OpenAPI](../apps/walkie_backend/openapi.yml). Для защищённых методов нужна пользовательская сессия. См. [модели БД](../apps/walkie_backend/src/walkie_api/db/models.py), [миграции](../apps/walkie_backend/migrations/versions), [зависимости](../apps/walkie_backend/pyproject.toml) и [пустой шаблон](../apps/walkie_backend/.env.example).

```http
POST /v1/routes
{"id":"00000000-0000-4000-8000-000000000001","origin":"new_walk"}

201
{"id":"00000000-0000-4000-8000-000000000001","status":"draft","joint":false}

POST /v1/me/pro-intent
{"request_id":"00000000-0000-4000-8000-000000000002","entry":"profile"}

200
{"in_early_access":true,"intent_at":"2026-01-01T10:00:00Z"}
```

[Сервис маршрутов](../apps/walkie_backend/src/walkie_api/services/routes.py) сохраняет черновик и контекст. При повторном запуске передают новый id, origin=restart и previous_route_id. Для копирования ответов используется params_change. После запроса генерации клиент получает 202 и запрашивает результат. [Планировщик](../apps/walkie_backend/src/walkie_core/planning/pipeline.py) использует [веса интересов](../apps/walkie_backend/src/walkie_core/planning/scoring.py), [время переходов](../apps/walkie_backend/src/walkie_core/planning/travel.py) и [сборку плана](../apps/walkie_backend/src/walkie_core/planning/builder.py) в пределах бюджета времени. Результат сохраняется как версия.

В рабочем API организатор вызывает POST /v1/groups. Друг отвечает через PUT /participation или POST /decline относительно /v1/groups/{groupId}. Для выбора используются GET /variants, PUT /vote с телом `{"variant_number":1}` и GET /result. Организатор вызывает POST /start. Сервер регистрирует group_created, group_joined, group_declined и group_vote.

## Как проверить одно приглашение

1. На [экране стенда](../apps/walkie_ios/Walkie/Features/Planning/RehearsalView.swift) организатор создаёт группу. [Сервер стенда](../apps/walkie_rehearsal/server.py) обрабатывает POST /session с action=group, назначает условие и создаёт ссылки friend1 и friend2. В таблице invitations хеш токена связан с владельцем и ролью.
2. Друг открывает [страницу](../apps/walkie_rehearsal/study.js) и отправляет `{"action":"answer","value":"yes"}`. Сервер проверяет роль и окно ответа, сохраняет answers[role]. Повторный ответ не добавляет второго получателя. В [test_group](../apps/walkie_rehearsal/test_rehearsal.py) после двух одинаковых ответов, голосования и выбора остаётся один ответ.
3. [Модуль Андрея](../experiments/walkie_together/together.py) назначает Г1 и Г3 независимо. [Отчётность](../experiments/walkie_together/reporting.py) и [словари событий](../experiments/walkie_together/contracts) описывают автономный модуль. Сервер стенда реализует свои правила. Записи стенда не подмешиваются к итогам.
4. В итоговой таблице один организатор задаёт TG13__assignment_id, TG13__route_factor и TG13__invite_factor. Для каждого из двух друзей invite__assignment_id совпадает с назначением организатора в той же company_id. Пара с invite__recipient_key уникальна. Один сохранённый ответ даёт единицу в invite__answer_saved, включая отказ. При отсутствии обоих ответов компания остаётся в знаменателе с нулём. Г1 берёт TG13__start24. Это правила чтения итоговых полей. Исходный журнал назначений с отметками времени не подтверждён, даты не реконструировались.

## События и выгрузка

[Очередь клиента](../apps/walkie_ios/Walkie/Infrastructure/API/TelemetryQueue.swift) отправляет route_received, route_shown, pro_shown и pro_not_now через POST /v1/events. [Сервер](../apps/walkie_backend/src/walkie_api/services/events.py) игнорирует конфликт по идентификатору события. События generation_finished, [walk_start](../apps/walkie_backend/src/walkie_api/services/walks.py) и первый pro_subscribe_tap формируются на сервере. На стенде Together повторные записи ограничены ключом события в SQLite.

[SQL прогулок](../apps/walkie_admin/walk_view.sql) → [чтение](../apps/walkie_admin/walk_records.py) → [HTTP панели](../apps/walkie_admin/server.py) → [таблицы](../apps/walkie_admin/analytics.js). Для готовой выборки работает [отдельный обработчик](../apps/walkie_admin/pilot_dashboard.py). [Скрипт сверки](../apps/walkie_admin/audit.py) читает готовые признаки, а не восстанавливает их из сырых событий.

```sh
python3 apps/walkie_admin/audit.py > /tmp/walkie-check.json
cat /tmp/walkie-check.json
```

Без аргументов скрипт генерирует тестовые строки QA по контрольным итогам. Пример проверяет формулы и не подтверждает полевые наблюдения. Не используйте связи между столбцами демо для новых выводов. Локальный файл Walkie_207_2026-11-01_2026-12-18.csv внутри является XLSX. Для закрытой сверки экспортируйте лист «Данные» в CSV UTF-8 с запятыми и передайте путь первым аргументом. Исходная таблица и QA-журналы не входят в репозиторий.

| Проверка | Ожидаемые итоги |
|---|---|
| Проект | 207 записей, 204 выдачи, 92 старта, повтор за 14 суток 22/92 |
| Pro | 172 показа, нажатия среди увидевших 28/172 (16,28 %), среди получивших маршрут 28/204 (13,73 %), продаж 0 |
| Route | И1 выход A/B 27/69 и 39/69. И2 прохождение B/C 32/69 и 35/69. И3 только R3.intent при 99 и 199 ₽ даёт 4/17 и 3/16 |
| Число мест | Отдельный срез стартов для 3, 5 и 8 точек даёт 32/69, 38/69 и 22/69 |
| Г1 | Один и три маршрута дают 18/35 и 17/34 стартов |
| Г3 | Ссылка и интерактив дают 30 ответов на 35 компаний и 35 на 34. Это средние числа ответов, не проценты |
| Г2 | G2.intent, 299 ₽, 16 компаний. Подписка A даёт 2/9 кликов, разовая покупка B даёт 1/7. Отдельно G2.intent_checkout даёт 7/19 |

Для Г1 и Г3 используются одни и те же 69 компаний. В порядке «компании / старты / ответы» ячейки A (один, ссылка) дают 18/7/19, B (один, интерактив) 17/11/17, C (три, ссылка) 17/6/11, D (три, интерактив) 17/11/18.

* Г1 в процентных пунктах равна 100 × ((6/17 − 7/18) + (11/17 − 11/17)) / 2 = −1,80.
* Г3 в ответах на компанию равна ((17/17 − 19/18) + (18/17 − 11/17)) / 2 = +0,178.

В обоих случаях две разности получают равные веса независимо от размера ячеек.
