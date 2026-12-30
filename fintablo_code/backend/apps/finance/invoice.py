"""Счёт-фактура по финансовой операции и его PDF-представление.

Счёт-фактура формируется из самой операции: продавец/покупатель определяются
направлением платежа (поступление — продавец мы, списание — продавец контрагент),
строки — распределениями операции по статьям (при их отсутствии — назначение платежа),
суммы указаны с НДС, ставка НДС зависит от даты операции (20% до 2026 года, 22% с 2026 года).
"""
import io
from datetime import date
from decimal import Decimal
from pathlib import Path

from django.conf import settings

ZERO = Decimal("0")


def _money(value):
    cents = Decimal(value).quantize(Decimal("0.01"))
    text = f"{cents:,.2f}".replace(",", " ")
    return text.replace(".", ",")


def _vat_rate(on_date):
    return Decimal("0.22") if on_date >= date(2026, 1, 1) else Decimal("0.20")


def build_invoice_data(tx):
    """Структурированные данные счёта-фактуры или {"available": False, "reason": ...}."""
    if tx.status != tx.Status.ACTIVE:
        return {"available": False, "reason": "Операция отменена, счёт-фактура для неё недоступен."}
    if tx.is_internal_transfer:
        return {"available": False, "reason": "Для внутреннего перевода между своими счетами счёт-фактура не оформляется."}

    counterparty = tx.counterparty
    cp_name = (counterparty.name if counterparty else "") or tx.counterparty_name or ""
    cp_inn = (counterparty.inn if counterparty else "") or tx.counterparty_inn or ""
    cp_kpp = counterparty.kpp if counterparty else ""
    if not cp_name.strip():
        return {"available": False, "reason": "Не указан контрагент операции — счёт-фактуру сформировать нельзя."}

    org = tx.legal_entity
    org_data = {"name": org.name, "inn": org.inn or "", "kpp": org.kpp or ""}
    cp_data = {"name": cp_name, "inn": cp_inn, "kpp": cp_kpp or ""}
    if tx.direction == tx.Direction.INCOME:
        seller, buyer = org_data, cp_data
        seller_bank = f"{tx.bank_account.bank.name}, счёт {tx.bank_account.account_number}"
    else:
        seller, buyer = cp_data, org_data
        seller_bank = "реквизиты счёта продавца не указаны"

    rate = _vat_rate(tx.operation_date)
    allocations = list(tx.allocations.select_related("category").order_by("id"))
    if allocations:
        raw_lines = [(a.category.name, a.amount) for a in allocations]
    else:
        raw_lines = [(tx.purpose or "Оплата по финансовой операции", tx.amount)]

    lines = []
    total_net = total_vat = total_gross = ZERO
    for name, gross in raw_lines:
        gross = Decimal(gross)
        net = (gross / (Decimal("1") + rate)).quantize(Decimal("0.01"))
        vat = gross - net
        lines.append({
            "name": name,
            "quantity": "1",
            "unit": "шт",
            "price_net": str(net),
            "amount_net": str(net),
            "vat_rate": f"{int(rate * 100)}%",
            "vat_amount": str(vat),
            "amount_gross": str(gross),
        })
        total_net += net
        total_vat += vat
        total_gross += gross

    return {
        "available": True,
        "invoice_no": f"СФ-{tx.pk:06d}",
        "invoice_date": tx.operation_date.isoformat(),
        "seller": seller,
        "buyer": buyer,
        "seller_bank": seller_bank,
        "lines": lines,
        "total_net": str(total_net),
        "total_vat": str(total_vat),
        "total_gross": str(total_gross),
        "currency_code": tx.currency_id,
        "operation_id": tx.pk,
        "basis": tx.purpose or "",
    }


def _register_fonts():
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    fonts_dir = Path(settings.BASE_DIR) / "fonts"
    pdfmetrics.registerFont(TTFont("DejaVu", str(fonts_dir / "DejaVuSans.ttf")))
    pdfmetrics.registerFont(TTFont("DejaVu-Bold", str(fonts_dir / "DejaVuSans-Bold.ttf")))


def render_invoice_pdf(data):
    """PDF счёта-фактуры (A4) на базе reportlab и шрифтов DejaVu (кириллица)."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    _register_fonts()

    normal = ParagraphStyle("normal", fontName="DejaVu", fontSize=10, leading=14)
    small = ParagraphStyle("small", fontName="DejaVu", fontSize=8.5, leading=12)
    title = ParagraphStyle("title", fontName="DejaVu-Bold", fontSize=14, leading=18, alignment=1)

    def party(caption, party_data):
        inn = party_data.get("inn") or "—"
        kpp = party_data.get("kpp") or "—"
        return Paragraph(f"<b>{caption}:</b> {party_data['name']}<br/>ИНН {inn} &nbsp; КПП {kpp}", normal)

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4, leftMargin=14 * mm, rightMargin=14 * mm,
                            topMargin=14 * mm, bottomMargin=14 * mm,
                            title=f"Счёт-фактура {data['invoice_no']}", author=data["seller"]["name"])
    story = [
        Paragraph("СЧЁТ-ФАКТУРА", title),
        Paragraph(f"№ {data['invoice_no']} от {data['invoice_date']}", ParagraphStyle("sub", parent=normal, alignment=1)),
        Spacer(1, 8),
        party("Продавец", data["seller"]),
        Paragraph(f"Банковские реквизиты продавца: {data['seller_bank']}", small),
        Spacer(1, 4),
        party("Покупатель", data["buyer"]),
        Spacer(1, 4),
        Paragraph(f"<b>Основание:</b> {data['basis'] or '—'}", small),
        Spacer(1, 8),
    ]

    header = ["№", "Наименование товара (работы, услуги)", "Ед.", "Кол-во",
              "Цена без НДС", "Стоимость без НДС", "Ставка НДС", "Сумма НДС", "Всего с НДС"]
    rows = [[Paragraph(f"<b>{h}</b>", small) for h in header]]
    for idx, line in enumerate(data["lines"], start=1):
        rows.append([
            Paragraph(str(idx), small),
            Paragraph(line["name"], small),
            Paragraph(line["unit"], small),
            Paragraph(line["quantity"], small),
            Paragraph(_money(line["price_net"]), small),
            Paragraph(_money(line["amount_net"]), small),
            Paragraph(line["vat_rate"], small),
            Paragraph(_money(line["vat_amount"]), small),
            Paragraph(_money(line["amount_gross"]), small),
        ])
    rows.append([
        Paragraph("", small), Paragraph("<b>Итого</b>", small), Paragraph("", small), Paragraph("", small),
        Paragraph("", small), Paragraph(f"<b>{_money(data['total_net'])}</b>", small),
        Paragraph("", small), Paragraph(f"<b>{_money(data['total_vat'])}</b>", small),
        Paragraph(f"<b>{_money(data['total_gross'])}</b>", small),
    ])
    table = Table(rows, repeatRows=1, colWidths=[22, 170, 30, 38, 62, 72, 52, 62, 72])
    table.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eef3f8")),
        ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#eef3f8")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ALIGN", (4, 1), (-1, -1), "RIGHT"),
        ("ALIGN", (0, 0), (3, -1), "CENTER"),
    ]))
    story.append(table)
    story.append(Spacer(1, 8))
    story.append(Paragraph(
        f"<b>Всего к оплате (с НДС): {_money(data['total_gross'])} {data['currency_code']}</b> "
        f"(без НДС: {_money(data['total_net'])}; в том числе НДС: {_money(data['total_vat'])})", normal))
    story.append(Spacer(1, 18))
    seller_short = data["seller"]["name"]
    story.append(Paragraph(f"Руководитель организации продавца ({seller_short}): ______________________", normal))
    story.append(Spacer(1, 10))
    story.append(Paragraph("Главный бухгалтер: ______________________", normal))
    doc.build(story)
    return buffer.getvalue()


def render_plan_fact_pdf(budget, rows):
    """PDF-отчёт «План / факт» по бюджету: таблица статей с итогами."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    _register_fonts()

    normal = ParagraphStyle("pf_normal", fontName="DejaVu", fontSize=10, leading=14)
    small = ParagraphStyle("pf_small", fontName="DejaVu", fontSize=9, leading=12)
    title = ParagraphStyle("pf_title", fontName="DejaVu-Bold", fontSize=14, leading=18, alignment=1)
    status_labels = {"DRAFT": "Проект", "APPROVED": "Утверждён", "CLOSED": "Закрыт"}

    def pct_or_dash(value):
        if value is None:
            return "н/д"
        return f"{Decimal(str(value)).quantize(Decimal('0.01'))}".replace(".", ",") + "%"

    total_planned = sum((Decimal(str(r["planned"])) for r in rows), ZERO)
    total_fact = sum((Decimal(str(r["fact"])) for r in rows), ZERO)
    total_deviation = total_fact - total_planned
    total_pct = (total_deviation / total_planned * Decimal("100")) if total_planned else None

    header = ["Статья", "План (RUB)", "Факт (RUB)", "Отклонение (RUB)", "Отклонение, %"]
    table_rows = [[Paragraph(f"<b>{h}</b>", small) for h in header]]
    for row in rows:
        table_rows.append([
            Paragraph(row["category_name"], small),
            Paragraph(_money(row["planned"]), small),
            Paragraph(_money(row["fact"]), small),
            Paragraph(_money(row["deviation"]), small),
            Paragraph(pct_or_dash(row["deviation_pct"]), small),
        ])
    table_rows.append([
        Paragraph("<b>Итого</b>", small),
        Paragraph(f"<b>{_money(total_planned)}</b>", small),
        Paragraph(f"<b>{_money(total_fact)}</b>", small),
        Paragraph(f"<b>{_money(total_deviation)}</b>", small),
        Paragraph(f"<b>{pct_or_dash(total_pct)}</b>", small),
    ])

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer, pagesize=A4, leftMargin=14 * mm, rightMargin=14 * mm,
        topMargin=14 * mm, bottomMargin=14 * mm,
        title=f"План/факт: {budget.name}", author="Финансовое табло",
    )
    story = [
        Paragraph("План / факт исполнения бюджета", title),
        Spacer(1, 6),
        Paragraph(f"<b>{budget.name}</b>", normal),
        Paragraph(
            f"Период: {budget.period_start.isoformat()} — {budget.period_end.isoformat()} · "
            f"Статус: {status_labels.get(budget.status, budget.status)} · Версия: {budget.version}", normal),
        Spacer(1, 8),
    ]
    table = Table(table_rows, repeatRows=1, colWidths=[190, 85, 85, 85, 70])
    table.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eef3f8")),
        ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#eef3f8")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
    ]))
    story.append(table)
    doc.build(story)
    return buffer.getvalue()
