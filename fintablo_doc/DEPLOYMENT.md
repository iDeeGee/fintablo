# Инструкция по развёртыванию и эксплуатации

## 1. Целевой сервер

VM: Ubuntu Server 24.04, 4 vCPU, 4 GB RAM, 200 GB, IP `172.16.20.176`, порт `9393`.
Доступ из локальной сети предприятия; машина имеет доступ в интернет
(для курсов ЦБ РФ и загрузки образов при установке).

## 2. Развёртывание Docker Compose (основной способ)

Фактическое развёртывание выполнено из самодостаточного пакета
`fintablo_deploy/` (копия кода - `fintablo_deploy/fintablo_code/`,
документация - `fintablo_deploy/fintablo_doc/`, инструкция пакета -
`fintablo_deploy/README_DEPLOY.md`) на VM `ubserv71` с тем же IP `172.16.20.176`.
Подпись организации в интерфейсе - «ООО Прибой».

```bash
cd /home/adming/fintablo/fintablo_deploy/fintablo_code
# .env уже создан с боевыми секретами (права 0600): DJANGO_SECRET_KEY,
# POSTGRES_PASSWORD, TOTP_ENCRYPTION_KEY (Fernet), ADMIN_PASSWORD, ONEC_API_KEY;
# при чистой установке: cp .env.example .env и задать все секреты явно,
# а также CORS_ALLOWED_ORIGINS с http://172.16.20.176:9393
docker compose up -d --build
docker compose exec backend python manage.py migrate        # также выполняется при старте backend
docker compose exec backend python manage.py seed_demo      # администратор + первичное наполнение
docker compose exec backend python manage.py update_exchange_rates || true
```

`seed_demo` идемпотентна: при повторном запуске на уже наполненной базе она
дозаполняет бюджеты за полные 2025-2026 годы, синтетический журнал импортов,
историю курсов с декабря 2024 года, исторические операции 2025-2026 годов
и разнообразие источников операций. Поэтому после обновлений достаточно
пересобрать стек и повторно выполнить `seed_demo`.

Проверка: `http://172.16.20.176:9393/` → экран входа; `/health/` →
`{"status":"ok","service":"fintablo-backend"}`.
Администратор по умолчанию: логин `admin`, пароль - из `.env`
(`ADMIN_PASSWORD`, при первом запуске также печатается в вывод `seed_demo`;
файл первого запуска пакета сохранён в `fintablo_deploy/logs/seed_demo.log`, 0600).
Пароль и TOTP администратор обязан сменить при первом входе в боевой эксплуатации.
Демо-пользователи `ceo/cfo/coo/analyst` имеют пароли `<логин>12345` - только для проверки.

Состав compose: `db` (PostgreSQL 16, том `pgdata`), `backend` (Gunicorn,
миграции при старте), `frontend` (Nginx: статика React + прокси `/api/`),
тома `media` и `backups` (рекомендуется - на сетевое хранилище).
В `backend/Dockerfile` для медленных сетей задан pip с таймаутом 120 с
и 10 повторами. PDF-документы (счёт-фактура, план/факт) генерируются
reportlab со шрифтами DejaVu из `backend/fonts/` - новых системных
пакетов не требуется, достаточно пересборки образа.

## 3. Локальная проверка без Docker (разработка)

Backend (SQLite автоматически, если не задан `DATABASE_URL`):

```bash
cd fintablo_code/backend
python -m venv .venv && source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python manage.py migrate
python manage.py seed_demo
python manage.py runserver 127.0.0.1:8000
```

Frontend (dev-сервер Vite с прокси на backend):

```bash
cd fintablo_code/frontend
npm install
npm run dev    # http://127.0.0.1:5173, API проксируется на :8000
```

## 4. Фоновые задачи (systemd timers на VM или cron)

| Команда | Расписание (по умолчанию) | Назначение |
|---|---|---|
| `python manage.py update_exchange_rates` | ежедневно 09:00 | Курсы ЦБ РФ |
| `python manage.py backup_database` | ежедневно 01:00 | Резервная копия БД+файлов, контрольная сумма, хранение 90 дней (настраиваемо) |
| `python manage.py archive_old_files` | еженедельно | Архив исходных файлов старше заданного периода: манифест + контрольная сумма, финансовые данные не удаляются |

Пример systemd-юнитов - в `fintablo_code/deploy/systemd/` (timer+service на каждую команду).
В развёрнутом пакете `WorkingDirectory` юнитов исправлен на
`/home/adming/fintablo/fintablo_deploy/fintablo_code`, но сами юниты
**не установлены** (по согласованному объёму развёрнут только HTTP :9393);
установка - отдельным шагом перед боевой эксплуатацией.

## 5. Резервное копирование и восстановление

- Настройки: периодичность, время, глубина хранения, место хранения - раздел
  «Настройки» / `system_settings`, ключевые параметры также в `.env`.
- Каждая копия: файл(ы), SHA-256, манифест состава, запись в `backup_runs`.
- Восстановление (PostgreSQL): остановка backend → `pg_restore`/подгрузка дампа →
  миграции → старт → проверка табло и контрольных остатков. Для SQLite-окружения
  достаточно восстановить файл БД и каталог файлов.
- Раз в квартал - тестовое восстановление на отдельную БД, запись с типом `VERIFY`.

## 6. Права PostgreSQL для аудита (прод-усиление)

Прикладной роли приложения запретить UPDATE/DELETE на `audit_logs`
(миграции выполняет отдельная роль). Обычные записи аудита приложением
не изменяются; единственное штатное удаление - очистка журнала
(`POST /api/audit/clear/`, право `system.settings.manage`, с записью
`audit_cleared` о самой очистке). Если будет применён REVOKE ниже,
очистка через UI работать не будет - выполнять её отдельной ролью
и учитывать это в регламенте. Перед боевой эксплуатацией выполнить:

```sql
REVOKE UPDATE, DELETE ON audit_logs FROM fintablo_app;
```

## 7. Подготовка к внешней публикации (будущее)

HTTPS на Nginx (сертификат предприятия/Let's Encrypt по политике ИТ),
firewall (только 443 наружу, 9393 - внутри), HSTS, усиление rate-limit на
входе, отдельная политика ключей 1С. Код приложения не меняется:
переключаются только Nginx/окружение (`DJANGO_SECURE_SSL_REDIRECT=true` и т.п.).

## 8. Подключение реальной 1С:КА 2.5 (будущее)

1. В 1С опубликовать HTTP-сервис приёма/выгрузки по контракту `API.md`
   (или использовать готовый обмен, адаптировав поля).
2. В системе: создать подключение «1С:КА 2.5» (ADMIN/CFO), получить API-ключ.
3. Настроить ключ в 1С, выполнить пробную синхронизацию, проверить журнал
   `integration_sync_runs/records` и отсутствие дублей в реестре операций.
