import { useCallback, useEffect, useState } from "react";
import { api, fmtMoney, hasPerm, type User } from "../api";

interface Category { id: number; code: string; name: string; category_type: string; is_active: boolean }
interface BudgetItem { category: number; category_code?: string; planned_amount: string; currency_code?: string }
interface Budget { id: number; name: string; period_start: string; period_end: string; status: string; version: number; currency_code: string; items: BudgetItem[] }
interface PlanFactRow { category_code: string; category_name: string; planned: string; fact: string; deviation: string; deviation_pct: string | null }

const BUDGET_STATUS_LABELS: Record<string, string> = { DRAFT: "Проект", APPROVED: "Утверждён", CLOSED: "Закрыт" };

export default function Budgets({ user }: { user: User }) {
  const [budgets, setBudgets] = useState<Budget[]>([]);
  const [categories, setCategories] = useState<Category[]>([]);
  const [selectedId, setSelectedId] = useState<string>("");
  const [rows, setRows] = useState<PlanFactRow[]>([]);
  const [error, setError] = useState("");
  const [success, setSuccess] = useState("");
  const [form, setForm] = useState({ name: "", period_start: "", period_end: "" });
  const [itemRows, setItemRows] = useState<{ category: string; planned_amount: string }[]>([{ category: "", planned_amount: "" }]);
  const [legalEntity, setLegalEntity] = useState<number | undefined>(undefined);
  const canCreate = hasPerm(user, "budgets.create");
  const canApprove = hasPerm(user, "budgets.approve");

  const load = useCallback(async () => {
    setError("");
    try {
      const [bds, cats, accounts] = await Promise.all([
        api.get<Budget[]>("/api/budgets/"),
        api.get<Category[]>("/api/categories/"),
        api.get<{ legal_entity: number }[]>("/api/bank-accounts/"),
      ]);
      setBudgets(bds);
      setCategories(cats);
      if (accounts.length) setLegalEntity(accounts[0].legal_entity);
      if (bds.length && !selectedId) setSelectedId(String(bds[0].id));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка загрузки бюджетов");
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => { void load(); }, [load]);

  useEffect(() => {
    if (!selectedId) return;
    api.get<{ rows: PlanFactRow[] }>(`/api/budgets/${selectedId}/plan_fact/`)
      .then((d) => setRows(d.rows))
      .catch((err) => setError(err instanceof Error ? err.message : "Ошибка план/факт"));
  }, [selectedId, budgets]);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setError(""); setSuccess("");
    try {
      await api.post("/api/budgets/", {
        legal_entity: legalEntity,
        name: form.name,
        period_start: form.period_start,
        period_end: form.period_end,
        currency_code: "RUB",
        items: itemRows.filter((r) => r.category && r.planned_amount).map((r) => ({
          category: Number(r.category), planned_amount: r.planned_amount, currency_code: "RUB",
        })),
      });
      setSuccess("Бюджет создан в статусе DRAFT.");
      setForm({ name: "", period_start: "", period_end: "" });
      setItemRows([{ category: "", planned_amount: "" }]);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка создания бюджета");
    }
  }

  async function act(id: number, actionName: string) {
    setError(""); setSuccess("");
    try {
      await api.post(`/api/budgets/${id}/${actionName}/`, {});
      setSuccess(actionName === "approve" ? "Бюджет утверждён." : "Создана новая версия бюджета (DRAFT).");
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка действия с бюджетом");
    }
  }

  const leafCategories = categories.filter((c) => c.is_active);

  return (
    <div>
      <h1>Бюджетирование</h1>
      {error && <div className="error">{error}</div>}
      {success && <div className="success">{success}</div>}

      <div className="panel">
        <h2>Бюджеты предприятия</h2>
        <table>
          <thead><tr><th>Название</th><th>Период</th><th>Статус</th><th>Версия</th><th>Действия</th></tr></thead>
          <tbody>
            {budgets.map((b) => (
              <tr key={b.id} className="clickable" onClick={() => setSelectedId(String(b.id))} style={String(b.id) === selectedId ? { background: "#eef3f8" } : undefined}>
                <td>{b.name}</td><td>{b.period_start} — {b.period_end}</td><td>{BUDGET_STATUS_LABELS[b.status] || b.status}</td><td>v{b.version}</td>
                <td onClick={(e) => e.stopPropagation()}>
                  <div className="row-actions">
                    {canApprove && b.status === "DRAFT" && <button onClick={() => void act(b.id, "approve")}>Утвердить (CEO)</button>}
                    {canCreate && <button className="secondary" onClick={() => void act(b.id, "new_version")}>Новая версия</button>}
                    <a className="button-link secondary" href={`/api/budgets/${b.id}/plan-fact-pdf/`}>Скачать в PDF</a>
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="panel">
        <h2>План / факт</h2>
        <div className="field" style={{ maxWidth: 360 }}>
          <label>Бюджет</label>
          <select value={selectedId} onChange={(e) => setSelectedId(e.target.value)}>
            <option value="">— выберите —</option>
            {budgets.map((b) => <option key={b.id} value={b.id}>{b.name} ({b.period_start})</option>)}
          </select>
        </div>
        <table>
          <thead><tr><th>Статья</th><th className="num">План (RUB)</th><th className="num">Факт (RUB)</th><th className="num">Отклонение</th><th className="num">Отклонение %</th></tr></thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.category_code}>
                <td>{r.category_name}</td>
                <td className="num">{fmtMoney(r.planned)}</td>
                <td className="num">{fmtMoney(r.fact)}</td>
                <td className="num">{fmtMoney(r.deviation)}</td>
                <td className="num">{r.deviation_pct === null ? "н/д" : `${Number(r.deviation_pct).toLocaleString("ru-RU")}%`}</td>
              </tr>
            ))}
            {rows.length === 0 && <tr><td colSpan={5} className="muted">Выберите бюджет предприятия.</td></tr>}
          </tbody>
        </table>
        <p><a href={`/api/reports/export/?type=plan-fact&format=csv`}>Экспорт план/факт (CSV по последнему утверждённому бюджету)</a></p>
      </div>

      {canCreate && (
        <div className="panel">
          <h2>Создать бюджет (CFO)</h2>
          <form onSubmit={submit}>
            <div className="form-grid">
              <div className="field"><label>Название</label><input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} required placeholder="Бюджет 01.2027" /></div>
              <div className="field"><label>Начало периода</label><input type="date" value={form.period_start} onChange={(e) => setForm({ ...form, period_start: e.target.value })} required /></div>
              <div className="field"><label>Окончание периода</label><input type="date" value={form.period_end} onChange={(e) => setForm({ ...form, period_end: e.target.value })} required /></div>
            </div>
            {itemRows.map((row, idx) => (
              <div className="filters" key={idx}>
                <div className="field grow">
                  <label>Статья</label>
                  <select value={row.category} onChange={(e) => setItemRows(itemRows.map((r, i) => i === idx ? { ...r, category: e.target.value } : r))}>
                    <option value="">— статья —</option>
                    {leafCategories.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
                  </select>
                </div>
                <div className="field"><label>План, RUB</label><input type="number" step="0.01" min="0" value={row.planned_amount} onChange={(e) => setItemRows(itemRows.map((r, i) => i === idx ? { ...r, planned_amount: e.target.value } : r))} /></div>
                <button className="secondary" type="button" onClick={() => setItemRows(itemRows.filter((_, i) => i !== idx))}>Удалить</button>
              </div>
            ))}
            <div className="row-actions">
              <button className="secondary" type="button" onClick={() => setItemRows([...itemRows, { category: "", planned_amount: "" }])}>Добавить статью</button>
              <button type="submit">Создать проект бюджета</button>
            </div>
          </form>
        </div>
      )}
    </div>
  );
}
