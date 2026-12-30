import { useCallback, useEffect, useState } from "react";
import { api, fmtMoney, hasPerm, todayIso, type User } from "../api";

interface BalanceRow {
  account_id: number;
  name: string;
  account_number: string;
  bank_name: string;
  currency_code: string;
  balance_calculated: string;
  balance_calculated_rub: string | null;
  balance_bank: string | null;
  balance_onec: string | null;
  is_active: boolean;
}
interface Account { id: number; legal_entity: number; name: string }

export default function Accounts({ user }: { user: User }) {
  const [rows, setRows] = useState<BalanceRow[]>([]);
  const [accounts, setAccounts] = useState<Account[]>([]);
  const [error, setError] = useState("");
  const [success, setSuccess] = useState("");
  const [form, setForm] = useState({ name: "", account_number: "", bank_name: "", currency: "RUB" });
  const canManage = hasPerm(user, "users.manage") || hasPerm(user, "transactions.create");

  const load = useCallback(async () => {
    setError("");
    try {
      const [balances, accs] = await Promise.all([
        api.get<BalanceRow[]>(`/api/bank-accounts/balances/?date_to=${todayIso()}`),
        api.get<Account[]>("/api/bank-accounts/"),
      ]);
      setRows(balances);
      setAccounts(accs);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка загрузки счетов");
    }
  }, []);

  useEffect(() => { void load(); }, [load]);

  async function deleteAccount(r: BalanceRow) {
    const confirmed = window.confirm(
      `Удалить счёт «${r.name}» (${r.account_number})?\n\nСчёт без истории операций будет удалён безвозвратно, удаление запишется в журнал аудита. Счёт с историей операций удалить нельзя — его можно только деактивировать.`
    );
    if (!confirmed) return;
    setError(""); setSuccess("");
    try {
      await api.delete(`/api/bank-accounts/${r.account_id}/`);
      setSuccess(`Счёт «${r.name}» удалён. Запись об удалении внесена в журнал аудита.`);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка удаления счёта");
    }
  }

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setError(""); setSuccess("");
    if (!form.bank_name.trim()) {
      setError("Укажите банк: введите наименование банка поле «Банк».");
      return;
    }
    const legalEntity = accounts[0]?.legal_entity;
    try {
      await api.post("/api/bank-accounts/", {
        legal_entity: legalEntity,
        name: form.name,
        account_number: form.account_number,
        bank_name: form.bank_name,
        currency: form.currency,
      });
      setSuccess("Счёт добавлен.");
      setForm({ name: "", account_number: "", bank_name: "", currency: "RUB" });
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка создания счёта");
    }
  }

  return (
    <div>
      <h1>Банковские счета</h1>
      {error && <div className="error">{error}</div>}
      {success && <div className="success">{success}</div>}
      <div className="panel">
        <h2>Остатки по счетам</h2>
        <table>
          <thead><tr><th>Счёт</th><th>Банк</th><th>Валюта</th><th className="num">Расчётный</th><th className="num">Банк</th><th className="num">1С</th><th className="num">RUB-эквивалент</th><th>Статус</th>{canManage && <th>Действия</th>}</tr></thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.account_id}>
                <td>{r.name}<div className="muted">{r.account_number}</div></td>
                <td>{r.bank_name}</td><td>{r.currency_code}</td>
                <td className="num">{fmtMoney(r.balance_calculated, r.currency_code)}</td>
                <td className="num">{fmtMoney(r.balance_bank, r.currency_code)}</td>
                <td className="num">{fmtMoney(r.balance_onec, r.currency_code)}</td>
                <td className="num">{fmtMoney(r.balance_calculated_rub)}</td>
                <td>{r.is_active ? "Активен" : "Архив"}</td>
                {canManage && (
                  <td>
                    <button className="danger" onClick={() => void deleteAccount(r)}>Удалить счёт</button>
                  </td>
                )}
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {canManage && (
        <div className="panel">
          <h2>Добавить счёт</h2>
          <form onSubmit={submit}>
            <div className="form-grid">
              <div className="field"><label>Наименование счёта</label><input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} required placeholder="Основной счёт (RUB)" /></div>
              <div className="field"><label>Номер счёта</label><input value={form.account_number} onChange={(e) => setForm({ ...form, account_number: e.target.value })} required /></div>
              <div className="field"><label>Банк (наименование)</label><input value={form.bank_name} onChange={(e) => setForm({ ...form, bank_name: e.target.value })} placeholder="ПАО Сбербанк" required /></div>
              <div className="field"><label>Валюта</label>
                <select value={form.currency} onChange={(e) => setForm({ ...form, currency: e.target.value })}>
                  <option>RUB</option><option>USD</option><option>EUR</option><option>BYN</option>
                </select>
              </div>
            </div>
            <button type="submit">Добавить счёт</button>
            <p className="muted" style={{ marginTop: 8 }}>Банк будет найден по наименованию или создан автоматически, если его ещё нет в справочнике.</p>
          </form>
        </div>
      )}
    </div>
  );
}
