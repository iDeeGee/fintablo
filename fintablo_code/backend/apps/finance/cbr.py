"""Курсы Банка России: XML_daily.asp / XML_dynamic.asp (https://www.cbr.ru/development/dws/)."""
import ssl
import urllib.request
from datetime import date

import certifi
from decimal import Decimal
from xml.etree import ElementTree

from .models import Currency, ExchangeRate

DAILY_URL = "https://www.cbr.ru/scripts/XML_daily.asp"
DYNAMIC_URL = "https://www.cbr.ru/scripts/XML_dynamic.asp"


def _decimal(text):
    return Decimal(str(text).replace(",", ".").strip())


def fetch_daily(on_date=None):
    """Возвращает список словарей курсов на дату (или текущую). Сеть может быть недоступна —
    исключение пробрасывается вызывающему коду, который фиксирует ошибку и продолжает работу."""
    url = DAILY_URL
    if on_date:
        url += f"?date_req={on_date.strftime('%d/%m/%Y')}"
    request = urllib.request.Request(url, headers={"User-Agent": "Fintablo/1.0"})
    context = ssl.create_default_context(cafile=certifi.where())
    with urllib.request.urlopen(request, timeout=20, context=context) as response:
        content = response.read()
    root = ElementTree.fromstring(content)
    rate_date_text = root.get("Date") or ""
    try:
        dd, mm, yyyy = rate_date_text.split(".")
        rate_date = date(int(yyyy), int(mm), int(dd))
    except Exception:  # noqa: BLE001
        rate_date = on_date or date.today()
    rows = []
    for valute in root.findall("Valute"):
        code_el = valute.find("CharCode")
        nominal_el = valute.find("Nominal")
        value_el = valute.find("Value")
        if code_el is None or value_el is None:
            continue
        code = (code_el.text or "").strip().upper()
        nominal = _decimal(nominal_el.text) if nominal_el is not None and nominal_el.text else Decimal("1")
        rate_value = _decimal(value_el.text)
        rows.append(
            {
                "currency_code": code,
                "rate_date": rate_date,
                "nominal": nominal,
                "rate_value": rate_value,
                "rate_per_unit": rate_value / nominal,
                "source": "CBR",
            }
        )
    return rows


def upsert_rates(rows):
    saved = 0
    for row in rows:
        currency, _ = Currency.objects.get_or_create(
            code=row["currency_code"], defaults={"name": row["currency_code"]}
        )
        ExchangeRate.objects.update_or_create(
            currency=currency,
            rate_date=row["rate_date"],
            source=row["source"],
            defaults={
                "nominal": row["nominal"],
                "rate_value": row["rate_value"],
                "rate_per_unit": row["rate_per_unit"],
            },
        )
        saved += 1
    return saved


def refresh_daily(on_date=None):
    rows = fetch_daily(on_date)
    return upsert_rates(rows)
