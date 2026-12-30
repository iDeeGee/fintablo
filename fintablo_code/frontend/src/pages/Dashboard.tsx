import { useCallback, useEffect, useState } from "react";
import { api, fmtMoney } from "../api";

interface AccountBalance {
  account_id: number;
  name: string;
  account_number: string;
  bank_name: string;
  currency_code: string;
  balance_calculated: string;
  balance_calculated_rub: string | null;
  balance_bank: string | null;
  balance_onec: string | null;
}

interface DashboardData {
  date_from: string;
  date_to: string;
  total_balance_rub: string;
  income_rub: string;
  expense_rub: string;
  net_cashflow_rub: string;
  internal_transfers_rub: string;
  unvalued_count: number;
  accounts: AccountBalance[];
  by_category: { category_type: string; code: string; name: string; amount_rub: string }[];
  dynamics: { period: string; income_rub: string; expense_rub: string; net_rub: string }[];
}

const PRESETS: Record<string, [string, string]> = {
  month: ["", ""],
};

function presetRange(preset: string): [string, string] {
  const now = new Date();
  const iso = (d: Date) => d.toISOString().slice(0, 10);
  const start = new Date(now.getFullYear(), now.getMonth(), 1);
  if (preset === "week") {
    const s = new Date(now);
    s.setDate(now.getDate() - 6);
    return [iso(s), iso(now)];
  }
  if (preset === "quarter") {
    const qStart = new Date(now.getFullYear(), Math.floor(now.getMonth() / 3) * 3, 1);
    return [iso(qStart), iso(now)];
  }
  if (preset === "year") {
    return [`${now.getFullYear()}-01-01`, iso(now)];
  }
  if (preset === "prevmonth") {
    const prev = new Date(now.getFullYear(), now.getMonth() - 1, 1);
    const end = new Date(now.getFullYear(), now.getMonth(), 0);
    return [iso(prev), iso(end)];
  }
  return [iso(start), iso(now)];
}

export default function Dashboard() {
  const [preset, setPreset] = useState("month");
  const [dateFrom, setDateFrom] = useState(() => presetRange("month")[0]);
  const [dateTo, setDateTo] = useState(() => presetRange("month")[1]);
  const [data, setData] = useState<DashboardData | null>(null);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    setError("");
    try {
      const res = await api.get<DashboardData>(`/api/dashboard/?date_from=${dateFrom}&date_to=${dateTo}`);
      setData(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка загрузки табло");
    }
  }, [dateFrom, dateTo]);

  useEffect(() => {
    void load();
  }, [load]);

  function applyPreset(value: string) {
    setPreset(value);
    if (value !== "custom") {
      const [f, t] = presetRange(value);
      setDateFrom(f);
      setDateTo(t);
    }
  }

  const expenses = (data?.by_category || []).filter((c) => c.category_type === "EXPENSE");
  const incomes = (data?.by_category || []).filter((c) => c.category_type === "INCOME");
  const maxExpense = Math.max(1, ...expenses.map((c) => Number(c.amount_rub)));
  const maxIncome = Math.max(1, ...incomes.map((c) => Number(c.amount_rub)));

  return (
    <div>
      <h1>Финансовое табло</h1>
      {error && <div className="error">{error}</div>}

      <div className="panel">
        <div className="filters">
          <div className="field">
            <label>Период</label>
            <select value={preset} onChange={(e) => applyPreset(e.target.value)}>
              <option value="week">Неделя</option>
              <option value="month">Текущий месяц</option>
              <option value="prevmonth">Прошлый месяц</option>
              <option value="quarter">Квартал</option>
              <option value="year">Год</option>
              <option value="custom">Произвольный</option>
            </select>
          </div>
          <div className="field">
            <label>С даты</label>
            <input type="date" value={dateFrom} onChange={(e) => { setDateFrom(e.target.value); setPreset("custom"); }} />
          </div>
          <div className="field">
            <label>По дату</label>
            <input type="date" value={dateTo} onChange={(e) => { setDateTo(e.target.value); setPreset("custom"); }} />
          </div>
          <button className="secondary" onClick={() => void load()}>Обновить</button>
          <a className="small" href={`/api/reports/export/?type=transactions&format=csv&date_from=${dateFrom}&date_to=${dateTo}`}>Экспорт операций CSV</a>
          <a className="small" href={`/api/reports/export/?type=transactions&format=xlsx&date_from=${dateFrom}&date_to=${dateTo}`}>Экспорт операций XLSX</a>
        </div>
      </div>

      {!data ? (
        <p className="muted">Загрузка…</p>
      ) : (
        <>
          <div className="cards">
            <div className="card">
              <div className="label">Остаток денежных средств (RUB)</div>
              <div className="value">{fmtMoney(data.total_balance_rub)}</div>
            </div>
            <div className="card">
              <div className="label">Поступления за период</div>
              <div className="value income">{fmtMoney(data.income_rub)}</div>
            </div>
            <div className="card">
              <div className="label">Расходы за период</div>
              <div className="value expense">{fmtMoney(data.expense_rub)}</div>
            </div>
            <div className="card">
              <div className="label">Чистый денежный поток</div>
              <div className="value" style={{ color: Number(data.net_cashflow_rub) >= 0 ? "var(--income)" : "var(--expense)" }}>
                {fmtMoney(data.net_cashflow_rub)}
              </div>
              <div className="muted">Внутренние переводы: {fmtMoney(data.internal_transfers_rub)}</div>
            </div>
          </div>

          {data.unvalued_count > 0 && (
            <div className="error">Часть валютных операций ({data.unvalued_count}) пока не оценена в RUB: отсутствуют исторические курсы. Обновите курсы ЦБ в разделе «Настройки».</div>
          )}

          <div className="panel">
            <h2>Банковские счета</h2>
            <table>
              <thead>
                <tr><th>Счёт</th><th>Банк</th><th>Валюта</th><th className="num">Расчётный остаток</th><th className="num">Остаток банка</th><th className="num">Остаток 1С</th><th className="num">В RUB</th></tr>
              </thead>
              <tbody>
                {data.accounts.map((a) => (
                  <tr key={a.account_id}>
                    <td>{a.name}<div className="muted">{a.account_number}</div></td>
                    <td>{a.bank_name}</td>
                    <td>{a.currency_code}</td>
                    <td className="num">{fmtMoney(a.balance_calculated, a.currency_code)}</td>
                    <td className="num">{fmtMoney(a.balance_bank, a.currency_code)}</td>
                    <td className="num">{fmtMoney(a.balance_onec, a.currency_code)}</td>
                    <td className="num">{fmtMoney(a.balance_calculated_rub)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <div className="panel">
            <h2>Расходы по статьям</h2>
            {expenses.length === 0 ? <p className="muted">Нет распределённых расходов за период.</p> : expenses.map((c) => (
              <div className="bar-row" key={c.code}>
                <span>{c.name}</span>
                <span className="bar-track"><span className="bar-fill expense" style={{ display: "block", width: `${Math.max(2, (Number(c.amount_rub) / maxExpense) * 100)}%` }} /></span>
                <span className="num">{fmtMoney(c.amount_rub)}</span>
              </div>
            ))}
            <h2 style={{ marginTop: 18 }}>Доходы по статьям</h2>
            {incomes.length === 0 ? <p className="muted">Нет распределённых доходов за период.</p> : incomes.map((c) => (
              <div className="bar-row" key={c.code}>
                <span>{c.name}</span>
                <span className="bar-track"><span className="bar-fill income" style={{ display: "block", width: `${Math.max(2, (Number(c.amount_rub) / maxIncome) * 100)}%` }} /></span>
                <span className="num">{fmtMoney(c.amount_rub)}</span>
              </div>
            ))}
          </div>

          <div className="panel">
            <h2>Динамика по месяцам (RUB)</h2>
            <table>
              <thead><tr><th>Месяц</th><th className="num">Поступления</th><th className="num">Расходы</th><th className="num">Чистый поток</th></tr></thead>
              <tbody>
                {data.dynamics.map((d) => (
                  <tr key={d.period}>
                    <td>{d.period}</td>
                    <td className="num income-text">{fmtMoney(d.income_rub)}</td>
                    <td className="num expense-text">{fmtMoney(d.expense_rub)}</td>
                    <td className="num">{fmtMoney(d.net_rub)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </div>
  );
}
void PRESETS;
