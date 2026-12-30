# REST API и контракт интеграции с 1С

База: `/api/`. Веб-интерфейс работает по сессии Django (cookie + CSRF,
same-origin через Nginx :9393). Внешние системы (1С) - по заголовку
`X-API-Key: <ключ подключения>` (создаётся администратором) либо токену.
Ответы - JSON. Ошибки: `{"detail": "..."}` или построчные `errors`.

## 1. Аутентификация и пользователи

| Метод | Путь | Доступ | Назначение |
|---|---|---|---|
| POST | `/api/auth/login/` | гость | `{username, password}` → `{totp_required: bool}`; при включённой 2FA сессия не открывается до второго шага |
| POST | `/api/auth/totp/verify/` | шаг 1 | `{code}` (TOTP или резервный код) |
| POST | `/api/auth/logout/` | авторизован | выход |
| GET | `/api/auth/me/` | авторизован | текущий пользователь, роли, разрешения |
| POST | `/api/auth/totp/setup/` | авторизован | начать подключение TOTP → `{otpauth_uri, secret}` (секрет пока не подтверждён) |
| POST | `/api/auth/totp/confirm/` | авторизован | `{code}` → включение 2FA + резервные коды (показываются один раз) |
| DELETE | `/api/auth/totp/` | ADMIN или свой с подтверждением паролем | отключение 2FA (аудит) |
| GET/POST | `/api/users/` | `users.manage` | список/создание пользователей (в ответе также `totp_enabled`) |
| PATCH/DELETE | `/api/users/{id}/` | `users.manage` | редактирование (в т.ч. `role_ids`, `is_active`) / удаление с аудитом `user_deleted`; удалить текущего пользователя и единственного активного администратора нельзя (400) |
| POST | `/api/users/{id}/totp-setup/` | `users.manage` | начать включение 2FA выбранному пользователю → `{otpauth_uri, username}` (из Администрирования) |
| POST | `/api/users/{id}/totp-confirm/` | `users.manage` | `{code}` → включить 2FA пользователю + одноразовые резервные коды |
| POST | `/api/users/{id}/set_password/` | `users.manage` | сброс пароля пользователя (минимум 8 символов) |
| GET | `/api/roles/` | `users.manage`/`roles.manage` | роли и матрица разрешений |

## 2. Справочники и счета

| Метод | Путь | Доступ | Назначение |
|---|---|---|---|
| GET/POST/PATCH | `/api/bank-accounts/` | просмотр / `users.manage`,`transactions.create` | банковские счета; при создании банк можно указать полем `bank` (id) **или** `bank_name` (найдётся/создастся по наименованию), `legal_entity` необязателен (подставляется единственное активное юрлицо); дубль номера счёта у юрлица - 400 с русским текстом |
| DELETE | `/api/bank-accounts/{id}/` | `users.manage`,`transactions.create` | ручное удаление с аудитом `bank_account_deleted`; если по счёту есть операции/выписки/снимки - 400 с перечнем истории (счёт нужно деактивировать, `is_active=false`) |
| GET | `/api/bank-accounts/balances/` | авторизован | остатки по счетам (расчётный/банк/1С) на дату |
| GET/POST/PATCH | `/api/counterparties/` | просмотр / CFO | контрагенты |
| GET/POST/PATCH | `/api/categories/` | просмотр / CFO | статьи доходов/расходов (иерархия) |
| GET/POST/PATCH/DELETE | `/api/classification-rules/` | `classification.rules.manage` | правила автоклассификации |
| GET/POST | `/api/exchange-rates/` | просмотр / CFO | исторические курсы; POST - ручное обновление из ЦБ |
| GET | `/api/currencies/` | авторизован | справочник валют |

## 3. Операции, классификация, распределения

| Метод | Путь | Доступ | Назначение |
|---|---|---|---|
| GET | `/api/transactions/?date_from&date_to&account&currency&counterparty&category&direction&q&classification_status&page&page_size` | `transactions.view` | реестр операций с фильтрами и поиском по назначению |
| POST | `/api/transactions/` | `transactions.create` (CFO) | ручная операция; причина/комментарий обязательны, пишутся в аудит |
| GET | `/api/transactions/{id}/` | `transactions.view` | карточка: источники, распределения, оценки, история |
| POST | `/api/transactions/{id}/classify/` | `transactions.classify` | `{allocations:[{category_id, amount, comment}], reason}` - атомарно, контроль суммы и типа статьи; статус → CLASSIFIED/CONFIRMED при полном распределении |
| POST | `/api/transactions/{id}/reclassify/` | `transactions.classify` | смена распределения с историей (старое/новое, автор, причина) |
| POST | `/api/transactions/{id}/auto-classify/` | `transactions.classify` | применить правила (если включено и нет ручного подтверждения) |
| GET | `/api/transactions/{id}/history/` | `transactions.view` | история классификации и распределений |
| GET | `/api/transactions/{id}/invoice-data/` | `transactions.view`/`dashboard.view` | данные счёта-фактуры для предпросмотра: `{available, invoice_no, invoice_date, seller, buyer, seller_bank, lines[], total_net, total_vat, total_gross, currency_code, basis}`; при недоступности - `{available:false, reason}` (внутренний перевод, нет контрагента, операция отменена) |
| GET | `/api/transactions/{id}/invoice-pdf/` | `transactions.view`/`dashboard.view` | скачивание счёта-фактуры в PDF (`application/pdf`, `invoice-{id}.pdf`); недоступен - 400 с русской причиной |

Продавец/покупатель счёта-фактуры определяются направлением операции
(поступление: продавец - организация, списание: продавец - контрагент),
строки - распределениями по статьям в досье операции, суммы - с НДС
(20% до 2026 года, 22% с 2026 года). В интерфейсе статусы классификации
и источник операции показываются по-русски, у кнопки обновления списка
операций есть индикатор загрузки.

Внутренние переводы (`is_internal_transfer=true`) нельзя распределять по
обычным статьям; они связываются через `internal_transfer_pairs` при импорте
(совпадение суммы/даты/контрагента-своего-счёта - эвристика + ручное подтверждение).

## 4. Импорт банковских выписок

| Метод | Путь | Доступ | Назначение |
|---|---|---|---|
| POST | `/api/statements/preview/` | `statements.import` | multipart `file` + `bank_account_id`: разбор XML/CSV/HTML/XLSX, возвращает строки и ошибки без записи |
| POST | `/api/statements/import/` | `statements.import` | multipart `file` + `bank_account_id`: запись immutable-строк и операций, дедупликация по fingerprint/банковскому ID, отчёт `{imported, duplicates, errors}` |
| GET | `/api/statements/imports/` | просмотр | журнал импортов (статусы, счётчики) |
| POST | `/api/statements/imports/{id}/cancel/` | `statements.import` | отмена ошибочного импорта с аудитом (операции помечаются отменёнными, исходные строки не удаляются) |

Ожидаемые колонки универсального формата (CSV/XLSX/HTML-таблица/XML-строки):
`operation_date, amount, direction (INCOME/EXPENSE или +/-), purpose,
counterparty_name, counterparty_inn, bank_operation_id (необязательно),
currency_code (необязательно - валюта счёта)`. Неизвестные колонки сохраняются
в `raw_data` строки выписки.

## 5. Аналитика и бюджеты

| Метод | Путь | Доступ | Назначение |
|---|---|---|---|
| GET | `/api/dashboard/?date_from&date_to&base_currency=RUB` | `dashboard.view` | остатки по счетам, доходы/расходы/чистый поток (без внутренних переводов), по категориям, по валютам, динамика по дням/месяцам |
| GET | `/api/reports/cashflow/?...` | `analytics.view` | отчёт о движении денежных средств |
| GET | `/api/reports/by-category/?...` | `analytics.view` | доходы/расходы по статьям |
| GET | `/api/reports/plan-fact/?budget_id=...` | `budgets.view` | план/факт: план, факт (по распределениям, RUB), отклонение и % |
| GET | `/api/reports/export/?type=...&format=csv|xlsx` | `analytics.view` | экспорт отчёта |
| GET/POST/PATCH | `/api/budgets/` | `budgets.view/create/edit` | бюджеты (месячные, RUB; в демо-базе - помесячно за полные 2025 и 2026 годы) |
| POST | `/api/budgets/{id}/approve/` | `budgets.approve` (CEO) | утверждение; утверждённый бюджет редактируется только новой версией |
| POST | `/api/budgets/{id}/new-version/` | `budgets.create` | новая версия бюджета (DRAFT) |
| GET | `/api/budgets/{id}/plan-fact-pdf/` | `budgets.view` | скачивание отчёта «План / факт» по бюджету в PDF (кнопка «Скачать в PDF» в «Действиях» раздела Бюджетирование) |

## 6. Интеграция с 1С (mock-контракт, FR-INT)

Заголовок `X-API-Key`. Все приёмы идемпотентны: ключ идемпотентности -
`(connection, entity_type, external_id)`; повторный POST того же объекта
возвращает `200 {status:"duplicate"}` и пишет запись в журнал запуска,
не создавая вторую операцию.

| Метод | Путь | Назначение |
|---|---|---|
| POST | `/api/integrations/1c/counterparties/` | приём контрагентов `[{external_id, name, inn, kpp}]` |
| POST | `/api/integrations/1c/transactions/` | приём банковских операций/платёжных документов `[{external_id, bank_account_number, operation_date, amount, direction, currency_code, purpose, counterparty_external_id|inn|name}]` |
| POST | `/api/integrations/1c/balances/` | приём остатков `[{bank_account_number, balance_date, balance_amount, currency_code}]` → снимок ONEC |
| POST | `/api/integrations/1c/categories/` | приём статей доходов/расходов |
| GET | `/api/integrations/1c/export/transactions/?since=ISO` | выгрузка для 1С (обратное направление; изменение документов 1С не выполняется) |
| GET | `/api/integrations/runs/` | журналы запусков синхронизации (ADMIN/CFO) |
| GET/POST | `/api/integrations/connections/` | подключения и ключи (ADMIN/CFO, ключи показываются один раз при создании) |

Пример тела запроса операции из 1С:

```json
{
  "external_id": "9f2c1e44-0001",
  "bank_account_number": "40702810400000000001",
  "operation_date": "2026-12-01",
  "amount": "250000.00",
  "direction": "INCOME",
  "currency_code": "RUB",
  "purpose": "Оплата по счету 101 за квас",
  "counterparty_inn": "7701234567",
  "counterparty_name": "ООО Торговая компания"
}
```

## 7. Служебные

| Метод | Путь | Доступ | Назначение |
|---|---|---|---|
| GET | `/api/audit/?event_type&date_from&date_to` | `audit.view` | журнал аудита (чтение списка; записи отдельно не изменяются) |
| POST | `/api/audit/clear/` | `system.settings.manage` | очистка журнала за период: `{period:"all"|"7"|"30"|"90"|"180"|"365"|"custom", date_from, date_to}` → `{deleted, period, period_label}`; после очистки пишется одна запись `audit_cleared` |
| GET/PATCH | `/api/system/settings/` | `system.settings.manage` | настройки (`auto_classification_enabled`, бэкап и т.д.) |
| POST | `/api/system/backup/` | `system.backups.manage` | ручной запуск резервного копирования |
| GET | `/api/system/backups/` | `system.backups.manage` | история копий с контрольными суммами |
