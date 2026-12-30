import { useCallback, useEffect, useState } from "react";
import { api, fmtMoney, hasPerm, type User } from "../api";

interface Account { id: number; name: string; currency_code?: string; currency?: string }
interface PreviewRow { operation_date: string; amount: string; direction: string; purpose: string; counterparty_name: string; counterparty_inn: string; bank_operation_id: string; currency_code: string }
interface Preview { file_format: string; total_rows: number; valid_rows: number; errors: { row: number; message: string }[]; rows: PreviewRow[]; duplicate_preview: number }
interface ImportRecord { id: number; file_name: string; file_format: string; status: string; records_total: number; records_imported: number; records_duplicates: number; records_errors: number; uploaded_at: string }

const IMPORT_STATUS_LABELS: Record<string, string> = {
  UPLOADED: "Загружен",
  VALIDATING: "Проверяется",
  READY: "Готов к импорту",
  IMPORTED: "Импортирован",
  PARTIAL: "Частично импортирован",
  FAILED: "Ошибка",
  CANCELLED: "Отменён",
};

export default function ImportPage({ user }: { user: User }) {
  const [accounts, setAccounts] = useState<Account[]>([]);
  const [accountId, setAccountId] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [imports, setImports] = useState<ImportRecord[]>([]);
  const [error, setError] = useState("");
  const [success, setSuccess] = useState("");
  const canImport = hasPerm(user, "statements.import");

  const load = useCallback(async () => {
    try {
      const [accs, imps] = await Promise.all([
        api.get<Account[]>("/api/bank-accounts/"),
        api.get<ImportRecord[]>("/api/statements/imports/"),
      ]);
      setAccounts(accs);
      setImports(imps);
      if (accs.length && !accountId) setAccountId(String(accs[0].id));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка загрузки");
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => { void load(); }, [load]);

  function formData() {
    const fd = new FormData();
    if (file) fd.append("file", file);
    fd.append("bank_account_id", accountId);
    return fd;
  }

  async function doPreview() {
    setError(""); setSuccess("");
    if (!file || !accountId) { setError("Выберите файл и банковский счёт"); return; }
    try {
      const res = await api.postForm<Preview>("/api/statements/preview/", formData());
      setPreview(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка предпросмотра");
    }
  }

  async function doImport() {
    setError(""); setSuccess("");
    if (!file || !accountId) { setError("Выберите файл и банковский счёт"); return; }
    try {
      const res = await api.postForm<{ imported: number; duplicates: number; errors: unknown[]; status: string }>("/api/statements/import/", formData());
      setSuccess(`Импорт завершён: импортировано ${res.imported}, дубликатов пропущено ${res.duplicates}, ошибок строк ${res.errors.length}. Статус: ${IMPORT_STATUS_LABELS[res.status] || res.status}.`);
      setPreview(null);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка импорта");
    }
  }

  async function cancelImport(id: number) {
    const reason = window.prompt("Причина отмены импорта (запишется в аудит):", "Ошибочный файл выписки");
    if (reason === null) return;
    setError(""); setSuccess("");
    try {
      await api.post(`/api/statements/imports/${id}/cancel/`, { reason });
      setSuccess("Импорт отменён: операции помечены отменёнными, исходные строки сохранены.");
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка отмены импорта");
    }
  }

  return (
    <div>
      <h1>Импорт банковских выписок</h1>
      {error && <div className="error">{error}</div>}
      {success && <div className="success">{success}</div>}

      <div className="panel">
        <h2>Загрузка выписки</h2>
        <div className="form-grid">
          <div className="field"><label>Банковский счёт</label>
            <select value={accountId} onChange={(e) => setAccountId(e.target.value)}>
              <option value="">— счёт —</option>
              {accounts.map((a) => <option key={a.id} value={a.id}>{a.name} ({a.currency_code || a.currency})</option>)}
            </select>
          </div>
          <div className="field"><label>Файл выписки в xml, csv, html, xlsx</label><input type="file" accept=".csv,.xml,.html,.htm,.xlsx" onChange={(e) => { setFile(e.target.files?.[0] || null); setPreview(null); }} /></div>
        </div>
        {canImport ? (
          <div className="row-actions">
            <button className="secondary" onClick={() => void doPreview()}>Предварительный просмотр</button>
            <button onClick={() => void doImport()}>Подтвердить импорт</button>
          </div>
        ) : (
          <p className="muted">Импорт доступен роли CFO (разрешение statements.import).</p>
        )}
      </div>

      {preview && (
        <div className="panel">
          <h2>Предпросмотр ({preview.file_format})</h2>
          <p className="small">Строк всего: {preview.total_rows}; корректных: {preview.valid_rows}; уже есть в системе (дубликатов при импорте): {preview.duplicate_preview}</p>
          {preview.errors.length > 0 && (
            <div className="error">{preview.errors.map((e) => <div key={e.row}>Строка {e.row}: {e.message}</div>)}</div>
          )}
          <table>
            <thead><tr><th>Дата</th><th>Контрагент</th><th>Назначение</th><th className="num">Сумма</th><th>Направление</th></tr></thead>
            <tbody>
              {preview.rows.map((r, i) => (
                <tr key={i}>
                  <td>{r.operation_date}</td><td>{r.counterparty_name}</td><td>{r.purpose}</td>
                  <td className="num">{fmtMoney(r.amount, r.currency_code)}</td>
                  <td>{r.direction === "INCOME" ? "Поступление" : "Списание"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <div className="panel">
        <h2>Журнал импортов</h2>
        <table>
          <thead><tr><th>Дата загрузки</th><th>Файл</th><th>Формат</th><th>Статус</th><th className="num">Всего</th><th className="num">Импортировано</th><th className="num">Дубликатов</th><th className="num">Ошибок</th>{canImport && <th>Действие</th>}</tr></thead>
          <tbody>
            {imports.map((r) => (
              <tr key={r.id}>
                <td>{new Date(r.uploaded_at).toLocaleString("ru-RU")}</td><td>{r.file_name}</td><td>{r.file_format}</td><td>{IMPORT_STATUS_LABELS[r.status] || r.status}</td>
                <td className="num">{r.records_total}</td><td className="num">{r.records_imported}</td><td className="num">{r.records_duplicates}</td><td className="num">{r.records_errors}</td>
                {canImport && <td>{r.status !== "CANCELLED" && <button className="secondary" onClick={() => void cancelImport(r.id)}>Отменить импорт</button>}</td>}
              </tr>
            ))}
            {imports.length === 0 && <tr><td colSpan={9} className="muted">Загрузок пока нет.</td></tr>}
          </tbody>
        </table>
      </div>
    </div>
  );
}
