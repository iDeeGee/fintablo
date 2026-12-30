# Развёртывание «Финансового табло» (fintablo_deploy)

Самодостаточный пакет, развёрнут на текущей VM (`ubserv71`, Ubuntu 24.04)
через Docker Compose, как в `fintablo_doc/DEPLOYMENT.md`.

## Доступ

- Приложение: http://172.16.20.176:9393/
- Health backend: http://172.16.20.176:9393/health/ → `{"status":"ok",...}`

## Структура

```
fintablo_deploy/
├── fintablo_code/          # копия кода (точка запуска compose)
│   ├── docker-compose.yml  # db + backend + frontend(Nginx :9393)
│   ├── .env                # боевые секреты, права 0600, НЕ коммитить
│   ├── backend/            # Django + DRF + Gunicorn
│   ├── frontend/           # React + TS + Vite -> Nginx
│   └── deploy/systemd/     # юниты (путь исправлен, НЕ установлены)
├── fintablo_doc/           # копия документации (TZ, API, DEPLOYMENT...)
├── logs/seed_demo.log      # вывод первого seed_demo, права 0600 (одноразовый ключ 1С внутри)
└── README_DEPLOY.md        # этот файл
```

## Учётные записи

- `admin` - пароль из `fintablo_deploy/fintablo_code/.env` (`ADMIN_PASSWORD`):
  `grep ^ADMIN_PASSWORD= fintablo_code/.env` (выполнять на хосте, не пересылать открытым текстом).
- Демо-пользователи после `seed_demo`: `ceo`, `cfo`, `coo`, `analyst`
  с паролями вида `<логин>12345` (например `ceo12345`) - только для проверки,
  сменить/отключить перед боевой эксплуатацией.
- Одноразовый API-ключ mock-интеграции 1С, созданный при `seed_demo`, - в `logs/seed_demo.log`.

## Команды (из каталога fintablo_code)

```bash
cd /home/adming/fintablo/fintablo_deploy/fintablo_code
docker compose up -d --build                 # сборка и запуск
docker compose ps                            # состояние (db - healthy)
docker compose logs -f backend               # логи backend
docker compose exec backend python manage.py seed_demo              # идемпотентно
docker compose exec backend python manage.py update_exchange_rates  # курсы ЦБ РФ
docker compose down                          # остановить (данные в томах pgdata/media/backups сохраняются)
```

## Что сделано при развёртывании

- Сгенерированы боевые секреты в `.env` (0600): `DJANGO_SECRET_KEY`,
  `POSTGRES_PASSWORD`, `TOTP_ENCRYPTION_KEY` (Fernet), `ADMIN_PASSWORD`, `ONEC_API_KEY`.
  В `.env` также добавлен `CORS_ALLOWED_ORIGINS` с `http://172.16.20.176:9393`.
- В копии `backend/Dockerfile` увеличен таймаут pip (`--timeout 120 --retries 10`) -
  первая сборка упала на `Read timed out` при скачивании с PyPI.
- В копии systemd-юнитов `WorkingDirectory` исправлен на реальный путь пакета.
  Сами таймеры по согласованному варианту **не устанавливались** - только HTTP :9393.
- Выполнено: миграции, `seed_demo` (153 операции, 4 счёта), `update_exchange_rates` (54 курса).

## Проверка после развёртывания

- `GET /` → 200, `GET /health/` → 200.
- Логин `admin` по флоу SPA (CSRF → `/api/auth/login/`) → 200, роль `ADMIN`.
- `/api/dashboard/` → 200; `/api/bank-accounts/` → 4; `/api/transactions/` → 153.

## Следующие шаги при необходимости

- Установить systemd-таймеры из `fintablo_code/deploy/systemd/`
  (backup 01:00 ежедневно, rates 09:00 ежедневно, archive еженедельно).
- HTTPS-терминация на Nginx, смена демо-паролей, проверка `backup_database`.

## Актуализация от 30.12.2026 (все доработки одним пакетом)

Кратко о доработках:

- Подпись организации - «ООО Прибой»; вводные описания разделов убраны;
  в интерфейсе только русские названия статей/статусов/ролей.
- Счета: создание по наименованию банка, ручное удаление с аудитом
  (счёт с историей удалить нельзя). Операции: русские статусы/источники,
  индикатор обновления списка.
- Данные `seed_demo`: операции за 2025-2026 (1266 шт., источники
  BANK/ONEC/MANUAL), бюджеты помесячно за полные 2025 и 2026 годы (24),
  синтетический журнал импортов. Повторный `seed_demo` дозаполняет базу
  идемпотентно.
- Счёт-фактура по операции: предпросмотр + скачивание PDF; план/факт
  бюджета - скачивание в PDF из «Действий». Для PDF используются
  reportlab и шрифты DejaVu из `backend/fonts/` (уже в образе).
- Администрирование: включение 2FA (TOTP) по пользователю, редактирование
  и удаление пользователей, очистка журнала аудита за выбранный период.
