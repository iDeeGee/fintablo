"""Адаптеры банковских выписок: XML, CSV, HTML, XLSX -> единая структура строки.

Каждая строка результата: operation_date (date), amount (Decimal, положительная),
direction (INCOME/EXPENSE), purpose, counterparty_name, counterparty_inn,
bank_operation_id, currency_code, payer_details, recipient_details, raw_data.
Ошибки строк не отбрасывают весь файл: возвращаются построчно с номером строки.
"""
import csv
import io
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
from xml.etree import ElementTree

ALIASES = {
    "operation_date": ["дата", "дата операции", "дата проводки", "date", "operation_date", "operationdate"],
    "amount": ["сумма", "сумма операции", "сумма платежа", "amount", "sum"],
    "direction": ["направление", "тип операции", "приход/расход", "direction", "type"],
    "purpose": ["назначение", "назначение платежа", "описание", "purpose", "description"],
    "counterparty_name": ["контрагент", "наименование контрагента", "плательщик", "получатель",
                          "counterparty", "counterparty_name", "payer", "recipient", "name"],
    "counterparty_inn": ["инн", "инн контрагента", "inn", "counterparty_inn"],
    "bank_operation_id": ["id операции", "идентификатор операции", "номер документа", "№ документа",
                          "bank_operation_id", "operation_id", "id"],
    "currency_code": ["валюта", "код валюты", "currency", "currency_code"],
    "payer_details": ["плательщик", "payer_details"],
    "recipient_details": ["получатель", "recipient_details"],
}
_REVERSE = {alias: field for field, aliases in ALIASES.items() for alias in aliases}


def _norm_key(key):
    return re.sub(r"\s+", " ", str(key or "").strip().lower()).strip("`\"'")


def map_row(raw_row):
    mapped = {}
    for key, value in raw_row.items():
        field = _REVERSE.get(_norm_key(key))
        if field and field not in mapped:
            mapped[field] = value
    return mapped


def parse_amount(value):
    if value is None or (isinstance(value, str) and not value.strip()):
        raise InvalidOperation("пустая сумма")
    if isinstance(value, (int, float)):
        return Decimal(str(value))
    text = str(value).replace("\xa0", "").replace(" ", "").replace(",", ".")
    text = re.sub(r"[^0-9.\-]", "", text)
    return Decimal(text)


def parse_date_value(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    for fmt in ("%d.%m.%Y", "%Y-%m-%d", "%d/%m/%Y", "%Y-%m-%dT%H:%M:%S", "%d.%m.%y", "%Y%m%d"):
        try:
            return datetime.strptime(text[:19] if fmt.endswith("%S") else text, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Не распознана дата: {text!r}")


def normalize_row(mapped, raw, rownum, default_currency):
    errors = []
    try:
        operation_date = parse_date_value(mapped.get("operation_date"))
    except Exception as exc:  # noqa: BLE001 - построчная ошибка импорта
        errors.append({"row": rownum, "message": f"дата: {exc}"})
        return None, errors
    try:
        raw_amount = parse_amount(mapped.get("amount"))
    except Exception as exc:  # noqa: BLE001
        errors.append({"row": rownum, "message": f"сумма: {exc}"})
        return None, errors
    direction_raw = str(mapped.get("direction") or "").strip().lower()
    if direction_raw in ("income", "credit", "поступление", "приход", "входящий", "дт") or direction_raw.startswith("поступ"):
        direction = "INCOME"
    elif direction_raw in ("expense", "debit", "списание", "расход", "исходящий", "кт") or direction_raw.startswith("спис"):
        direction = "EXPENSE"
    elif raw_amount < 0:
        direction = "EXPENSE"
    elif raw_amount > 0:
        direction = "INCOME"
    else:
        errors.append({"row": rownum, "message": "сумма равна нулю"})
        return None, errors
    amount = abs(raw_amount)
    purpose = str(mapped.get("purpose") or "").strip()
    row = {
        "operation_date": operation_date,
        "amount": amount,
        "direction": direction,
        "purpose": purpose,
        "counterparty_name": str(mapped.get("counterparty_name") or "").strip()[:255],
        "counterparty_inn": re.sub(r"\D", "", str(mapped.get("counterparty_inn") or ""))[:12],
        "bank_operation_id": str(mapped.get("bank_operation_id") or "").strip()[:100],
        "currency_code": (str(mapped.get("currency_code") or "").strip().upper() or default_currency)[:3],
        "payer_details": str(mapped.get("payer_details") or "").strip(),
        "recipient_details": str(mapped.get("recipient_details") or "").strip(),
        "raw_data": {str(k): (str(v) if not isinstance(v, (str, int, float, bool)) else v) for k, v in raw.items()},
    }
    return row, errors


def parse_csv(content_bytes, default_currency):
    text = None
    for encoding in ("utf-8-sig", "cp1251", "utf-8"):
        try:
            text = content_bytes.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise ValueError("Не удалось определить кодировку CSV")
    sample = text[:4096]
    try:
        delimiter = csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
    except csv.Error:
        delimiter = ";" if sample.count(";") > sample.count(",") else ","
    reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
    rows, errors = [], []
    for idx, raw in enumerate(reader, start=2):
        if raw is None or all(v in (None, "") for v in raw.values()):
            continue
        row, errs = normalize_row(map_row(raw), raw, idx, default_currency)
        errors.extend(errs)
        if row:
            rows.append(row)
    return rows, errors


def parse_xlsx(content_bytes, default_currency):
    import openpyxl

    workbook = openpyxl.load_workbook(io.BytesIO(content_bytes), read_only=True, data_only=True)
    sheet = workbook.active
    all_rows = list(sheet.iter_rows(values_only=True))
    if not all_rows:
        return [], [{"row": 1, "message": "Пустой файл"}]
    header_idx = 0
    for i, cells in enumerate(all_rows[:5]):
        keys = [_norm_key(c) for c in cells if c is not None]
        if any(k in _REVERSE for k in keys) and any("сумма" in k or "amount" in k for k in keys):
            header_idx = i
            break
    headers = [str(c) if c is not None else f"col{j}" for j, c in enumerate(all_rows[header_idx])]
    rows, errors = [], []
    for idx, cells in enumerate(all_rows[header_idx + 1:], start=header_idx + 2):
        if all(c is None for c in cells):
            continue
        raw = {headers[j]: cells[j] for j in range(min(len(headers), len(cells)))}
        row, errs = normalize_row(map_row(raw), raw, idx, default_currency)
        errors.extend(errs)
        if row:
            rows.append(row)
    return rows, errors


def _localname(tag):
    return tag.rsplit("}", 1)[-1].lower() if isinstance(tag, str) else ""


def parse_xml(content_bytes, default_currency):
    root = ElementTree.fromstring(content_bytes)
    # Ищем элементы-контейнеры операций; если не найдены — все элементы с текстовыми потомками-листьями.
    containers = [el for el in root.iter() if _localname(el.tag) in ("operation", "record", "строка", "операция", "transaction", "line")]
    if not containers:
        containers = [el for el in root.iter() if el is not root and len(el) > 0]
    rows, errors = [], []
    for idx, el in enumerate(containers, start=2):
        raw = {}
        for child in el.iter():
            if child is el:
                continue
            if len(child) == 0 and (child.text or "").strip():
                raw[_localname(child.tag)] = child.text.strip()
        # Атрибуты контейнера тоже могут нести поля.
        for key, value in el.attrib.items():
            raw.setdefault(_localname(key), value)
        if not raw:
            continue
        row, errs = normalize_row(map_row(raw), raw, idx, default_currency)
        errors.extend(errs)
        if row:
            rows.append(row)
    if not rows and not errors:
        errors.append({"row": 1, "message": "В XML не найдены строки операций. Ожидаются элементы operation/record с полями даты и суммы."})
    return rows, errors


class _TableParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tables = []
        self._table = None
        self._row = None
        self._cell = None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self._table = []
        elif tag == "tr" and self._table is not None:
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._cell is not None and self._row is not None:
            self._row.append(" ".join("".join(self._cell).split()))
            self._cell = None
        elif tag == "tr" and self._row is not None and self._table is not None:
            if any(self._row):
                self._table.append(self._row)
            self._row = None
        elif tag == "table" and self._table is not None:
            if self._table:
                self.tables.append(self._table)
            self._table = None


def parse_html(content_bytes, default_currency):
    text = content_bytes.decode("utf-8-sig", errors="replace")
    parser = _TableParser()
    parser.feed(text)
    rows, errors = [], []
    if not parser.tables:
        return [], [{"row": 1, "message": "В HTML не найдена таблица выписки"}]
    # Таблица с заголовком, содержащим дату и сумму.
    table = None
    for candidate in parser.tables:
        if candidate and any(_norm_key(c) in _REVERSE for c in candidate[0]):
            table = candidate
            break
    if table is None:
        table = parser.tables[0]
    if len(table) < 2:
        return [], [{"row": 1, "message": "Таблица выписки пуста"}]
    headers = table[0]
    for idx, cells in enumerate(table[1:], start=2):
        raw = {headers[j]: cells[j] for j in range(min(len(headers), len(cells)))}
        row, errs = normalize_row(map_row(raw), raw, idx, default_currency)
        errors.extend(errs)
        if row:
            rows.append(row)
    return rows, errors


def detect_format(file_name, content_bytes):
    name = (file_name or "").lower()
    if name.endswith(".xlsx"):
        return "XLSX"
    if name.endswith(".csv"):
        return "CSV"
    if name.endswith(".xml"):
        return "XML"
    if name.endswith(".html") or name.endswith(".htm"):
        return "HTML"
    head = content_bytes[:2048].lstrip()
    if head.startswith(b"PK\x03\x04"):
        return "XLSX"
    if head.startswith(b"<"):
        return "XML" if b"<?xml" in head[:20].lower() or b"<statement" in head.lower() or b"<operations" in head.lower() else "HTML"
    return "CSV"


PARSERS = {"CSV": parse_csv, "XLSX": parse_xlsx, "XML": parse_xml, "HTML": parse_html}


def parse_statement(file_name, content_bytes, default_currency):
    fmt = detect_format(file_name, content_bytes)
    parser = PARSERS[fmt]
    rows, errors = parser(content_bytes, default_currency)
    return fmt, rows, errors
