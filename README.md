# Walkie · НИР 3

Walkie подбирает пешеходный маршрут по интересам и доступному времени. Для прогулки с друзьями можно сравнить варианты и собрать голоса.

## Проверка за несколько минут

1. Откройте [инструкцию iOS](apps/walkie_ios/README.md) и запустите локальный тест на симуляторе iPhone. Сервер для встроенных примеров не нужен.
2. Выполните команды ниже из корня репозитория с Python 3.11+. [Сверьте JSON с таблицей](docs/AUDIT.md). Контрольные значения включают 204 выдачи, 92 старта и 22 повторных старта из 92. Скрипт генерирует тестовый набор QA по контрольным итогам. Исходная выгрузка участников в репозиторий не входит.
3. Откройте [локальную панель](http://127.0.0.1:8765/?sample=pilot#route). Переключите вкладки проекта, Route и Together. Для остановки нажмите Ctrl+C.

```sh
python3 apps/walkie_admin/audit.py
python3 -m unittest discover -s apps/walkie_admin
python3 -m unittest discover -s apps/walkie_rehearsal
python3 -m unittest discover -s experiments/walkie_together
python3 apps/walkie_admin/server.py --data-dir "$(mktemp -d)"
```

Тесты для закрытых данных пропускаются без локальных файлов. Для [WalkieCore](apps/walkie_ios/Packages/WalkieCore) на Mac запустите `swift test --package-path apps/walkie_ios/Packages/WalkieCore`. Для отдельной проверки [API](apps/walkie_backend/openapi.yml) с тестовыми интеграциями выполните `cd apps/walkie_backend` и `docker compose up --build`. Проверка готовности доступна на порту 8000 по пути /healthz. [Полевой стенд](experiments/walkie_field_lab/README.md) предназначен для навигационных тестов.

## Версии и вклад

[Срез 6 ноября](https://github.com/s1zzen/Walkie-iOS/commit/d0251410a0e1a74b109ab07c3b27dd4aee81e6d2) содержал клиент и стенд. [Декабрьское обновление](https://github.com/s1zzen/Walkie-iOS/commit/16fd4c116ea58057f1269b75d4aa195bc3a30882) объединяет исходники клиента, сервера, экспериментов и панели. Внутренний TestFlight на 19 декабря 2026 года — **0.1.0 (5)**. Для сводки за 1 ноября — 18 декабря номер исследовательской сборки не подтверждён. Коммит включает последующие изменения аналитики и не является точной копией сборки 5.

* Андрей Давыдов отвечал за постановку Together, [автономный модуль экспериментов](experiments/walkie_together/together.py), [тесты](experiments/walkie_together/test_together.py) и требования к аналитике.
* Сергей Баскаков отвечал за [Route](apps/walkie_backend/src/walkie_api/services/routes.py), [клиент](apps/walkie_ios/Walkie), [сервер](apps/walkie_backend/src/walkie_api), [панель](apps/walkie_admin/analytics.js) и [сверочный расчёт](apps/walkie_admin/audit.py).

[Путь приглашения, ограничения и формулы](docs/AUDIT.md) · [Протокол](apps/walkie_backend/protocol.yaml) · [Схема базы](apps/walkie_backend/src/walkie_api/db/models.py)
