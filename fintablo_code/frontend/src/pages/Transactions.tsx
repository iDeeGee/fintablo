import { useCallback, useEffect, useMemo, useState } from "react";
import { api, fmtMoney, hasPerm, monthStartIso, todayIso, type User } from "../api";

interface Tx {
  id: number;
  bank_account: number;
  bank_account_name: string;
  counterparty_display: string;
  currency_code: string;
  operation_date: string;
  amount: string;
  amount_in_rub: string | null;
  direction: string;
  purpose: string;
  is_internal_transfer: boolean;
  origin: string;
  classification_status: string;
  classification_method: string;
  categories: { category_id: number; code: string; name: string; amount: string }[];
  allocated_amount: string;
}

const CLASSIFICATION_STATUS_LABELS: Record<string, string> = {
  UNCLASSIFIED: "Не классифицирована",
  PENDING: "Требует проверки",
  PARTIALLY_CLASSIFIED: "Частично распределена",
  CLASSIFIED: "Распределена",
  CONFIRMED: "Подтверждена",
};
const CLASSIFICATION_METHOD_LABELS: Record<string, string> = { MANUAL: "вручную", AUTO: "автоматически" };
const ORIGIN_LABELS: Record<string, string> = { BANK: "Выписка банка", ONEC: "1С", MANUAL: "Ручной ввод" };

interface InvoiceParty { name: string; inn: string; kpp: string }
interface InvoiceLine { name: string; quantity: string; unit: string; price_net: string; amount_net: string; vat_rate: string; vat_amount: string; amount_gross: string }
interface InvoiceData {
  available: boolean;
  reason?: string;
  invoice_no?: string;
  invoice_date?: string;
  seller?: InvoiceParty;
  buyer?: InvoiceParty;
  seller_bank?: string;
  lines?: InvoiceLine[];
  total_net?: string;
  total_vat?: string;
  total_gross?: string;
  currency_code?: string;
  operation_id?: number;
  basis?: string;
}

interface Category { id: number; code: string; name: string; category_type: string; is_active: boolean }
interface Account { id: number; name: string; legal_entity: number; currency: string }

export default function Transactions({ user }: { user: User }) {
  const [items, setItems] = useState<Tx[]>([]);
  const [accounts, setAccounts] = useState<Account[]>([]);
  const [categories, setCategories] = useState<Category[]>([]);
  const [error, setError] = useState("");
  const [success, setSuccess] = useState("");
  const [loading, setLoading] = useState(false);
  const [dateFrom, setDateFrom] = useState(monthStartIso(0));
  const [dateTo, setDateTo] = useState(todayIso());
  const [search, setSearch] = useState("");
  const [direction, setDirection] = useState("");
  const [unclassifiedOnly, setUnclassifiedOnly] = useState(false);
  const [selected, setSelected] = useState<Tx | null>(null);
  const [invoiceTx, setInvoiceTx] = useState<Tx | null>(null);
  const [invoice, setInvoice] = useState<InvoiceData | null>(null);
  const [allocRows, setAllocRows] = useState<{ category_id: string; amount: string }[]>([{ category_id: "", amount: "" }]);
  const [classifyReason, setClassifyReason] = useState("");

  const canClassify = hasPerm(user, "transactions.classify");
  const canCreate = hasPerm(user, "transactions.create");

  // Форма ручной операции
  const [manual, setManual] = useState({
    bank_account: "", currency: "RUB", operation_date: todayIso(), amount: "", direction: "EXPENSE",
    purpose: "", counterparty_name: "", counterparty_inn: "", comment: "",
  });

  const load = useCallback(async () => {
    setError("");
    setLoading(true);
    try {
      const params = new URLSearchParams({ date_from: dateFrom, date_to: dateTo });
      if (search) params.set("q", search);
      if (direction) params.set("direction", direction);
      if (unclassifiedOnly) params.set("unclassified", "1");
      const [txs, accs, cats] = await Promise.all([
        api.get<Tx[]>(`/api/transactions/?${params.toString()}`),
        api.get<Account[]>("/api/bank-accounts/"),
        api.get<Category[]>("/api/categories/"),
      ]);
      setItems(txs);
      setAccounts(accs);
      setCategories(cats);
      if (accs.length && !manual.bank_account) {
        setManual((m) => ({ ...m, bank_account: String(accs[0].id), currency: (accs[0] as Account & { currency_code?: string }).currency_code || accs[0].currency || "RUB" }));
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка загрузки операций");
    } finally {
      setLoading(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dateFrom, dateTo, search, direction, unclassifiedOnly]);

  useEffect(() => { void load(); }, [load]);

  const allocTotal = useMemo(
    () => allocRows.reduce((sum, r) => sum + (Number(r.amount) || 0), 0),
    [allocRows],
  );

  function openClassify(tx: Tx) {
    setSelected(tx);
    const existing = tx.categories.length
      ? tx.categories.map((c) => ({ category_id: String(c.category_id), amount: c.amount }))
      : [{ category_id: "", amount: tx.amount }];
    setAllocRows(existing);
    setClassifyReason("");
    setError("");
    setSuccess("");
  }

  async function submitClassify() {
    if (!selected) return;
    setError(""); setSuccess("");
    try {
      await api.post(`/api/transactions/${selected.id}/classify/`, {
        allocations: allocRows.filter((r) => r.category_id && r.amount).map((r) => ({ category_id: Number(r.category_id), amount: r.amount })),
        reason: classifyReason || "Классификация из интерфейса",
      });
      setSuccess(`Операция #${selected.id} классифицирована.`);
      setSelected(null);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка классификации");
    }
  }

  async function submitManual(e: React.FormEvent) {
    e.preventDefault();
    setError(""); setSuccess("");
    const account = accounts.find((a) => String(a.id) === manual.bank_account);
    try {
      await api.post("/api/transactions/", {
        legal_entity: account?.legal_entity,
        bank_account: Number(manual.bank_account),
        currency: manual.currency,
        operation_date: manual.operation_date,
        amount: manual.amount,
        direction: manual.direction,
        purpose: manual.purpose,
        counterparty_name: manual.counterparty_name,
        counterparty_inn: manual.counterparty_inn,
        comment: manual.comment,
      });
      setSuccess("Ручная операция создана.");
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка создания операции");
    }
  }

  async function openInvoice(tx: Tx) {
    setError(""); setSuccess("");
    setInvoiceTx(tx);
    setInvoice(null);
    try {
      const data = await api.get<InvoiceData>(`/api/transactions/${tx.id}/invoice-data/`);
      setInvoice(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка загрузки счёта-фактуры");
      setInvoiceTx(null);
    }
  }

  async function autoClassify(tx: Tx) {
    setError(""); setSuccess("");
    try {
      const res = await api.post<{ detail: string }>(`/api/transactions/${tx.id}/auto-classify/`, {});
      setSuccess(res.detail);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка автоклассификации");
    }
  }

  const suitableCategories = selected
    ? categories.filter((c) => c.is_active && c.category_type === (selected.direction === "INCOME" ? "INCOME" : "EXPENSE"))
    : [];

  return (
    <div>
      <h1>Финансовые операции</h1>
      {error && <div className="error">{error}</div>}
      {success && <div className="success">{success}</div>}

      <div className="panel">
        <div className="filters">
          <div className="field"><label>С даты</label><input type="date" value={dateFrom} onChange={(e) => setDateFrom(e.target.value)} /></div>
          <div className="field"><label>По дату</label><input type="date" value={dateTo} onChange={(e) => setDateTo(e.target.value)} /></div>
          <div className="field grow"><label>Поиск по назначению платежа</label><input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Например: квас, сырьё, налог" /></div>
          <div className="field">
            <label>Направление</label>
            <select value={direction} onChange={(e) => setDirection(e.target.value)}>
              <option value="">Все</option><option value="INCOME">Поступления</option><option value="EXPENSE">Списания</option>
            </select>
          </div>
          <div className="field">
            <label><input type="checkbox" style={{ width: "auto" }} checked={unclassifiedOnly} onChange={(e) => setUnclassifiedOnly(e.target.checked)} /> Только нераспределённые</label>
          </div>
          <button className="secondary" onClick={() => void load()} disabled={loading} aria-busy={loading}>
            {loading && <span className="spinner" aria-hidden="true" />}
            {loading ? "Обновление…" : "Обновить"}
          </button>
          {loading && <span className="muted" role="status">Обновляем список операций…</span>}
        </div>
        <table>
          <thead>
            <tr><th>Дата</th><th>Счёт</th><th>Контрагент</th><th>Назначение</th><th>Статья / статус</th><th className="num">Сумма</th><th className="num">В RUB</th><th>Источник</th><th>Действия</th></tr>
          </thead>
          <tbody>
            {items.map((tx) => (
              <tr key={tx.id} className="clickable" onClick={() => canClassify && openClassify(tx)}>
                <td>{tx.operation_date}</td>
                <td>{tx.bank_account_name}</td>
                <td>{tx.counterparty_display || "—"}</td>
                <td>{tx.purpose}</td>
                <td>
                  {tx.is_internal_transfer ? <span className="badge warn">Внутренний перевод</span> :
                    tx.categories.length ? tx.categories.map((c) => <span className="badge" key={c.code}>{c.name}: {fmtMoney(c.amount, tx.currency_code)}</span>) : <span className="badge warn">Не распределена</span>}
                  <div className="muted">
                    {CLASSIFICATION_STATUS_LABELS[tx.classification_status] || tx.classification_status}
                    {tx.classification_method ? ` · ${CLASSIFICATION_METHOD_LABELS[tx.classification_method] || tx.classification_method}` : ""}
                  </div>
                </td>
                <td className={`num ${tx.direction === "INCOME" ? "income-text" : "expense-text"}`}>{tx.direction === "INCOME" ? "+" : "−"}{fmtMoney(tx.amount, tx.currency_code)}</td>
                <td className="num">{fmtMoney(tx.amount_in_rub)}</td>
                <td>{ORIGIN_LABELS[tx.origin] || tx.origin}</td>
                <td onClick={(e) => e.stopPropagation()}>
                  <div className="row-actions">
                    <button className="secondary" onClick={() => void openInvoice(tx)}>Счёт-фактура</button>
                    {canClassify && <button className="secondary" onClick={() => openClassify(tx)}>Классифицировать</button>}
                    {canClassify && !tx.is_internal_transfer && <button className="secondary" onClick={() => void autoClassify(tx)}>Авто</button>}
                  </div>
                </td>
              </tr>
            ))}
            {items.length === 0 && <tr><td colSpan={9} className="muted">Операции за период не найдены.</td></tr>}
          </tbody>
        </table>
      </div>

      {selected && (
        <div className="panel">
          <h2>Классификация операции #{selected.id} — {fmtMoney(selected.amount, selected.currency_code)}</h2>
          <p className="small">{selected.operation_date} · {selected.purpose} · {selected.counterparty_display}</p>
          <p className="small">Распределено: {fmtMoney(selected.allocated_amount, selected.currency_code)} из {fmtMoney(selected.amount, selected.currency_code)}. Полное распределение должно равняться сумме операции; частичное даст статус «частично распределена».</p>
          {allocRows.map((row, idx) => (
            <div className="filters" key={idx}>
              <div className="field grow">
                <label>Статья доходов/расходов</label>
                <select value={row.category_id} onChange={(e) => setAllocRows(allocRows.map((r, i) => i === idx ? { ...r, category_id: e.target.value } : r))}>
                  <option value="">— выберите статью —</option>
                  {suitableCategories.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
                </select>
              </div>
              <div className="field">
                <label>Сумма ({selected.currency_code})</label>
                <input type="number" step="0.01" min="0" value={row.amount} onChange={(e) => setAllocRows(allocRows.map((r, i) => i === idx ? { ...r, amount: e.target.value } : r))} />
              </div>
              <button className="secondary" type="button" onClick={() => setAllocRows(allocRows.filter((_, i) => i !== idx))}>Удалить строку</button>
            </div>
          ))}
          <p className="small">Итого по строкам: {fmtMoney(String(allocTotal), selected.currency_code)}</p>
          <div className="row-actions">
            <button className="secondary" type="button" onClick={() => setAllocRows([...allocRows, { category_id: "", amount: "" }])}>Добавить статью (смешанный платёж)</button>
          </div>
          <div className="field" style={{ marginTop: 10 }}>
            <label>Причина изменения классификации</label>
            <input value={classifyReason} onChange={(e) => setClassifyReason(e.target.value)} placeholder="Например: уточнение назначения платежа" />
          </div>
          <div className="row-actions">
            <button onClick={() => void submitClassify()}>Сохранить классификацию</button>
            <button className="secondary" onClick={() => setSelected(null)}>Отмена</button>
          </div>
        </div>
      )}

      {invoiceTx && (
        <div className="panel">
          <h2>Счёт-фактура к операции #{invoiceTx.id} — {fmtMoney(invoiceTx.amount, invoiceTx.currency_code)}</h2>
          <p className="small">{invoiceTx.operation_date} · {invoiceTx.purpose} · {invoiceTx.counterparty_display || "—"}</p>
          {!invoice ? (
            <p className="muted">Загрузка счёта-фактуры…</p>
          ) : !invoice.available ? (
            <div className="muted">{invoice.reason || "Счёт-фактура недоступен для этой операции."}</div>
          ) : (
            <>
              <p className="small">
                <strong>СЧЁТ-ФАКТУРА № {invoice.invoice_no} от {invoice.invoice_date}</strong>
              </p>
              <p className="small">
                <strong>Продавец:</strong> {invoice.seller?.name} · ИНН {invoice.seller?.inn || "—"} · КПП {invoice.seller?.kpp || "—"}
                <br /><span className="muted">Банковские реквизиты продавца: {invoice.seller_bank}</span>
              </p>
              <p className="small">
                <strong>Покупатель:</strong> {invoice.buyer?.name} · ИНН {invoice.buyer?.inn || "—"} · КПП {invoice.buyer?.kpp || "—"}
              </p>
              <p className="small"><strong>Основание:</strong> {invoice.basis || "—"}</p>
              <table>
                <thead>
                  <tr>
                    <th>Наименование товара (работы, услуги)</th><th>Ед.</th><th>Кол-во</th>
                    <th className="num">Цена без НДС</th><th className="num">Стоимость без НДС</th>
                    <th>Ставка НДС</th><th className="num">Сумма НДС</th><th className="num">Всего с НДС</th>
                  </tr>
                </thead>
                <tbody>
                  {(invoice.lines || []).map((line, idx) => (
                    <tr key={idx}>
                      <td>{line.name}</td><td>{line.unit}</td><td>{line.quantity}</td>
                      <td className="num">{fmtMoney(line.price_net, invoice.currency_code)}</td>
                      <td className="num">{fmtMoney(line.amount_net, invoice.currency_code)}</td>
                      <td>{line.vat_rate}</td>
                      <td className="num">{fmtMoney(line.vat_amount, invoice.currency_code)}</td>
                      <td className="num">{fmtMoney(line.amount_gross, invoice.currency_code)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <p className="small">
                <strong>Итого без НДС:</strong> {fmtMoney(invoice.total_net, invoice.currency_code)} ·{" "}
                <strong>В том числе НДС:</strong> {fmtMoney(invoice.total_vat, invoice.currency_code)} ·{" "}
                <strong>Всего к оплате:</strong> {fmtMoney(invoice.total_gross, invoice.currency_code)}
              </p>
            </>
          )}
          <div className="row-actions">
            {invoice?.available && (
              <a className="button-link" href={`/api/transactions/${invoiceTx.id}/invoice-pdf/`}>Скачать счёт-фактуру в PDF</a>
            )}
            <button className="secondary" onClick={() => { setInvoiceTx(null); setInvoice(null); }}>Закрыть</button>
          </div>
        </div>
      )}

      {canCreate && (
        <div className="panel">
          <h2>Ручное создание операции (CFO)</h2>
          <form onSubmit={submitManual}>
            <div className="form-grid">
              <div className="field"><label>Счёт</label>
                <select value={manual.bank_account} onChange={(e) => { const acc = accounts.find((a) => String(a.id) === e.target.value) as (Account & { currency_code?: string }) | undefined; setManual({ ...manual, bank_account: e.target.value, currency: acc?.currency_code || acc?.currency || manual.currency }); }} required>
                  <option value="">— счёт —</option>
                  {accounts.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
                </select>
              </div>
              <div className="field"><label>Валюта</label>
                <select value={manual.currency} onChange={(e) => setManual({ ...manual, currency: e.target.value })}>
                  <option>RUB</option><option>USD</option><option>EUR</option><option>BYN</option>
                </select>
              </div>
              <div className="field"><label>Дата</label><input type="date" value={manual.operation_date} onChange={(e) => setManual({ ...manual, operation_date: e.target.value })} required /></div>
              <div className="field"><label>Направление</label>
                <select value={manual.direction} onChange={(e) => setManual({ ...manual, direction: e.target.value })}>
                  <option value="INCOME">Поступление</option><option value="EXPENSE">Списание</option>
                </select>
              </div>
              <div className="field"><label>Сумма (положительная)</label><input type="number" step="0.01" min="0" value={manual.amount} onChange={(e) => setManual({ ...manual, amount: e.target.value })} required /></div>
              <div className="field"><label>Назначение платежа</label><input value={manual.purpose} onChange={(e) => setManual({ ...manual, purpose: e.target.value })} required /></div>
              <div className="field"><label>Контрагент</label><input value={manual.counterparty_name} onChange={(e) => setManual({ ...manual, counterparty_name: e.target.value })} /></div>
              <div className="field"><label>ИНН контрагента</label><input value={manual.counterparty_inn} onChange={(e) => setManual({ ...manual, counterparty_inn: e.target.value })} /></div>
              <div className="field"><label>Комментарий / причина создания (обязательно)</label><input value={manual.comment} onChange={(e) => setManual({ ...manual, comment: e.target.value })} required /></div>
            </div>
            <button type="submit">Создать операцию</button>
          </form>
        </div>
      )}
    </div>
  );
}
