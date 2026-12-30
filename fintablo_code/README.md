# Финансовое табло

Система финансового мониторинга предприятия:

- backend: Django и Django REST Framework;
- frontend: React, TypeScript и Vite;
- база данных: PostgreSQL;
- запуск: Docker Compose, интерфейс отдаёт Nginx на порту 9393.

Документация проекта лежит в соседнем каталоге `../fintablo_doc/`:
спецификация (`Specification.md`), архитектура, описание API,
инструкции по установке и тестированию.

## Запуск через Docker

```bash
cp .env.example .env
# задать секреты в .env, затем:
docker compose up -d --build
docker compose exec backend python manage.py seed_demo
docker compose exec backend python manage.py update_exchange_rates
```

Приложение будет доступно по адресу http://localhost:9393/.

## Запуск без Docker (для разработки)

Backend:

```bash
cd backend
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python manage.py migrate
python manage.py seed_demo
python manage.py runserver 127.0.0.1:8000
```

На Windows вместо `source .venv/bin/activate` используется
`.venv\Scripts\activate`. Без переменных `POSTGRES_*` backend
автоматически работает на SQLite.

Frontend (второй терминал):

```bash
cd frontend
npm install
npm run dev
```

Адрес для разработки: http://127.0.0.1:5173 (API проксируется на порт 8000).

## Учётные записи после seed_demo

| Пользователь | Роль | Пароль |
|---|---|---|
| admin | ADMIN | из `ADMIN_PASSWORD` в `.env` |
| ceo | CEO | ceo12345 |
| cfo | CFO | cfo12345 |
| coo | COO | coo12345 |
| analyst | ANALYST | analyst12345 |

Демо-пароли нужны только для первичной проверки, их нужно сменить.
Команда `seed_demo` идемпотентна и добавляет недостающие данные при
повторном запуске: счета, статьи, контрагентов, правила классификации,
историю курсов, бюджеты за 2025 и 2026 годы и операции за эти годы
с источниками «выписка банка», «1С» и «ручной ввод».

## Что умеет система

- вход по логину и паролю, двухфакторная аутентификация TOTP, роли и аудит;
- банковские счета и остатки по банку, 1С и расчётные;
- импорт выписок в форматах XML, CSV, HTML и XLSX с предпросмотром
  и журналом импортов;
- классификация операций по правилам и вручную, распределение одной
  операции по нескольким статьям;
- курсы валют Банка России и пересчёт операций в рубли;
- бюджетирование по месяцам, план и факт, утверждение бюджета;
- счёт-фактура по финансовой операции и его скачивание в PDF;
- отчёт план/факт по бюджету в PDF, экспорт отчётов в CSV и XLSX;
- интеграция с 1С по REST API с API-ключом;
- резервное копирование и архивирование файлов.

Примеры выписок для импорта: `backend/apps/finance/fixtures/examples/`.

## Тесты

```bash
cd backend
python manage.py test apps.users apps.finance
```

## Структура

```
backend/config/          настройки и маршруты
backend/apps/users/      пользователи, роли, TOTP, аудит
backend/apps/finance/    счета, выписки, операции, бюджеты, аналитика
backend/apps/platform/   интеграция с 1С, настройки, резервные копии
frontend/src/pages/      страницы интерфейса
deploy/systemd/          таймеры фоновых задач
docker-compose.yml       сервисы db, backend и frontend
```
