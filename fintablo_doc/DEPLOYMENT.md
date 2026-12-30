# Установка и запуск

Инструкция рассчитана на чистый сервер с Ubuntu Server 24.04 и каталог
проекта `fintablo_deploy`. Все команды выполняются на сервере от обычного
пользователя с `sudo`, если не указано иное.

## 1. Что нужно

- Ubuntu Server 24.04, от 2 ГБ оперативной памяти (рекомендуется 4 ГБ);
- доступ в интернет на время установки (скачивание образов Docker,
  пакетов Python и npm, курсов валют);
- свободный порт 9393.

Структура каталога:

```
fintablo_deploy/
  fintablo_code/     код приложения, запуск Docker Compose - отсюда
  fintablo_doc/      документация
```

## 2. Установить Docker

```bash
sudo apt update
sudo apt install -y docker.io docker-compose-v2
sudo systemctl enable --now docker
sudo usermod -aG docker $USER
```

После этого нужно перелогиниться (выйти и зайти снова), чтобы новый
пользователь попал в группу docker. Проверка:

```bash
docker --version
docker compose version
docker ps
```

Если `docker ps` ругается на права, выполните команды через `sudo docker ...`
или перелогиньтесь.

## 3. Скопировать проект на сервер

Например, через `scp` с рабочей машины:

```bash
scp -r fintablo_deploy <пользователь>@<IP_СЕРВЕРА>:~/
```

Дальше все команды выполняются в каталоге `fintablo_code`:

```bash
cd ~/fintablo_deploy/fintablo_code
```

## 4. Создать файл .env с секретами

```bash
cp .env.example .env
chmod 600 .env
```

Сгенерируйте значения командами ниже и впишите их в `.env`
(редактор - любой, например `nano .env`):

```bash
# DJANGO_SECRET_KEY и POSTGRES_PASSWORD:
openssl rand -hex 32
openssl rand -hex 24

# TOTP_ENCRYPTION_KEY (ключ Fernet, 32 байта в base64url):
openssl rand -base64 32 | tr '+/' '-_'

# ONEC_API_KEY:
openssl rand -hex 24
```

Пароль администратора `ADMIN_PASSWORD` придумайте сами
(минимум 8 символов) или сгенерируйте так же через `openssl rand -hex 16`.

Обязательные переменные в `.env`:

| Переменная | Что указать |
|---|---|
| `DJANGO_SECRET_KEY` | случайная строка из шага выше |
| `DJANGO_DEBUG` | `0` |
| `DJANGO_ALLOWED_HOSTS` | IP или домен сервера, например `<IP_СЕРВЕРА>,localhost,127.0.0.1` |
| `CORS_ALLOWED_ORIGINS` | `http://<IP_СЕРВЕРА>:9393,http://localhost:9393` |
| `POSTGRES_DB`, `POSTGRES_USER` | имена базы и пользователя, например `fintablo` |
| `POSTGRES_PASSWORD` | случайный пароль из шага выше |
| `TOTP_ENCRYPTION_KEY` | ключ Fernet из шага выше |
| `ADMIN_USERNAME` | логин первого администратора, например `admin` |
| `ADMIN_PASSWORD` | пароль первого администратора |
| `ONEC_API_KEY` | ключ для mock-интеграции с 1С из шага выше |

Файл `.env` уже добавлен в `.gitignore` и в репозиторий не попадает.
Менять `TOTP_ENCRYPTION_KEY` после включения двухфакторной аутентификации
нельзя - все настроенные TOTP перестанут работать.

## 5. Собрать и запустить

```bash
docker compose up -d --build
docker compose ps
```

Первый запуск занимает несколько минут: скачиваются образы и пакеты.
Должно получиться три контейнера, у `db` статус `(healthy)`.
Backend при старте сам выполняет миграции базы данных.

Если сборка оборвалась по сети, просто повторите команду - слои,
которые успели скачаться, повторно не загружаются.

## 6. Первичное наполнение базы

```bash
docker compose exec backend python manage.py seed_demo
docker compose exec backend python manage.py update_exchange_rates
```

`seed_demo` создаёт администратора (пароль - из `ADMIN_PASSWORD`),
демо-пользователей, счета, статьи, бюджеты за 2025 и 2026 годы
и операции за эти годы. Повторный запуск безопасен: недостающие
данные добавляются, дубли не создаются.

Команда курсов валют ходит в интернет на сайт Банка России. Если сети
нет, она завершится с ошибкой, но система продолжит работать на курсах,
которые положил `seed_demo`.

Вывод первого `seed_demo` содержит одноразовый API-ключ подключения 1С -
сохраните его в надёжном месте, повторно он не показывается.

## 7. Проверить, что всё работает

С самого сервера:

```bash
curl http://localhost:9393/health/
```

Ожидаемый ответ:

```json
{"status": "ok", "service": "fintablo-backend"}
```

В браузере откройте `http://<IP_СЕРВЕРА>:9393/` и войдите под
администратором из `.env`. Демо-учётки для проверки: `ceo`, `cfo`,
`coo`, `analyst` с паролями вида `<логин>12345` (например `ceo12345`) -
перед боевым использованием их нужно сменить или отключить.

Если включён файрвол `ufw`, откройте порт только для своей сети:

```bash
sudo ufw allow 9393/tcp
```

## 8. Повседневная эксплуатация

Все команды - из каталога `fintablo_code`:

```bash
docker compose ps        # состояние контейнеров
docker compose logs -f backend   # логи backend
docker compose restart   # перезапуск без пересборки
docker compose down      # остановить (данные в томах сохраняются)
docker compose up -d --build     # пересобрать после обновления кода
```

После обновления кода и пересборки полезно повторно выполнить
`seed_demo` - она идемпотентна и дозаполняет новые справочники и данные.

Фоновые задачи (курсы валют, резервные копии, архивирование) запускаются
командами управления Django вручную или по расписанию. Готовые systemd-юниты
лежат в `fintablo_code/deploy/systemd/`. Перед установкой замените в них
`WorkingDirectory` на абсолютный путь каталога `fintablo_code` на своём
сервере, затем:

```bash
sudo cp deploy/systemd/fintablo-* /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now fintablo-rates.timer fintablo-backup.timer fintablo-archive.timer
```

Резервную копию вручную: `docker compose exec backend python manage.py backup_database` -
копия и контрольная сумма пишутся в том `backups`.

## 9. Если что-то не работает

- Порт 9393 занят: `sudo ss -tlnp | grep 9393` - остановить другой сервис
  или поменять порт в `docker-compose.yml` (проброс `9393:80` у frontend).
- Нет прав на Docker: перелогиниться после `usermod` (шаг 2) или
  временно выполнять команды через `sudo`.
- Контейнер `backend` падает: смотреть `docker compose logs backend --tail=100`,
  чаще всего причина - опечатка в `.env` (пароль базы, ключ TOTP, хосты).
- Забыт пароль администратора:
  `docker compose exec backend python manage.py changepassword admin`.
- Сборка долго висит на скачивании пакетов: проверить интернет и повторить
  `docker compose up -d --build`.

## 10. После установки

- Сменить пароли демо-пользователей или отключить их.
- Включить двухфакторную аутентификацию администратору: раздел
  «Администрирование», действие «Включить 2FA (TOTP)» у пользователя.
- Настроить по расписанию обновление курсов и резервное копирование
  (шаг 8).
- Система работает по HTTP и рассчитана на доверенную локальную сеть.
  Для доступа из интернета перед ней нужен HTTPS-прокси с сертификатом.
