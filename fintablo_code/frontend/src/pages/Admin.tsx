import { useCallback, useEffect, useState } from "react";
import { api, hasPerm, roleLabel, type User } from "../api";

interface Role { id: number; code: string; name: string }
interface ManagedUser { id: number; username: string; email?: string; first_name: string; last_name: string; is_active: boolean; role_codes: string[]; totp_enabled?: boolean }
interface AuditRow { id: number; username: string | null; event_type: string; module: string; object_type: string; object_id: string; description: string; created_at: string }
interface Connection { id: number; name: string; system_type: string; base_url: string; is_active: boolean; last_connection_at: string | null }
interface SyncRun { id: number; connection_name: string; sync_type: string; status: string; records_created: number; records_errors: number; started_at: string }
interface BackupRun { id: number; status: string; file_name: string; checksum: string; started_at: string; error_message: string }

export default function Admin({ user }: { user: User }) {
  const [users, setUsers] = useState<ManagedUser[]>([]);
  const [roles, setRoles] = useState<Role[]>([]);
  const [audit, setAudit] = useState<AuditRow[]>([]);
  const [connections, setConnections] = useState<Connection[]>([]);
  const [runs, setRuns] = useState<SyncRun[]>([]);
  const [backups, setBackups] = useState<BackupRun[]>([]);
  const [settings, setSettings] = useState<Record<string, unknown>>({});
  const [error, setError] = useState("");
  const [success, setSuccess] = useState("");
  const [newKey, setNewKey] = useState("");
  const [userForm, setUserForm] = useState({ username: "", password: "", first_name: "", last_name: "", role_id: "" });
  const [editingUser, setEditingUser] = useState<ManagedUser | null>(null);
  const [editForm, setEditForm] = useState({ username: "", email: "", first_name: "", last_name: "", is_active: true, role_id: "" });
  const [totpUser, setTotpUser] = useState<ManagedUser | null>(null);
  const [totpUri, setTotpUri] = useState("");
  const [totpCode, setTotpCode] = useState("");
  const [totpRecovery, setTotpRecovery] = useState<string[]>([]);
  const [auditPeriod, setAuditPeriod] = useState("all");
  const [auditDateFrom, setAuditDateFrom] = useState("");
  const [auditDateTo, setAuditDateTo] = useState("");
  const [connForm, setConnForm] = useState({ name: "1С:КА 2.5", base_url: "" });

  const canUsers = hasPerm(user, "users.manage");
  const canAudit = hasPerm(user, "audit.view");
  const canIntegrations = hasPerm(user, "integrations.view");
  const canSettings = hasPerm(user, "system.settings.manage");
  const canBackups = hasPerm(user, "system.backups.manage");

  const load = useCallback(async () => {
    setError("");
    const results = await Promise.allSettled([
      canUsers ? api.get<ManagedUser[]>("/api/users/") : Promise.resolve([] as ManagedUser[]),
      canUsers ? api.get<Role[]>("/api/roles/") : Promise.resolve([] as Role[]),
      canAudit ? api.get<AuditRow[]>("/api/audit/") : Promise.resolve([] as AuditRow[]),
      canIntegrations ? api.get<Connection[]>("/api/integrations/connections/") : Promise.resolve([] as Connection[]),
      canIntegrations ? api.get<SyncRun[]>("/api/integrations/runs/") : Promise.resolve([] as SyncRun[]),
      canBackups ? api.get<BackupRun[]>("/api/system/backups/") : Promise.resolve([] as BackupRun[]),
      canSettings ? api.get<Record<string, unknown>>("/api/system/settings/") : Promise.resolve({} as Record<string, unknown>),
    ]);
    const vals = results.map((r) => (r.status === "fulfilled" ? r.value : null));
    const firstError = results.find((r) => r.status === "rejected") as PromiseRejectedResult | undefined;
    if (firstError) setError(firstError.reason instanceof Error ? firstError.reason.message : "Ошибка загрузки раздела");
    setUsers((vals[0] as ManagedUser[]) || []);
    setRoles((vals[1] as Role[]) || []);
    setAudit((vals[2] as AuditRow[]) || []);
    setConnections((vals[3] as Connection[]) || []);
    setRuns((vals[4] as SyncRun[]) || []);
    setBackups((vals[5] as BackupRun[]) || []);
    setSettings((vals[6] as Record<string, unknown>) || {});
  }, [canUsers, canAudit, canIntegrations, canSettings, canBackups]);

  useEffect(() => { void load(); }, [load]);

  async function createUser(e: React.FormEvent) {
    e.preventDefault();
    setError(""); setSuccess("");
    try {
      await api.post("/api/users/", {
        username: userForm.username, password: userForm.password,
        first_name: userForm.first_name, last_name: userForm.last_name,
        role_ids: userForm.role_id ? [Number(userForm.role_id)] : [],
      });
      setSuccess("Пользователь создан.");
      setUserForm({ username: "", password: "", first_name: "", last_name: "", role_id: "" });
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка создания пользователя");
    }
  }

  async function toggleUser(u: ManagedUser) {
    setError("");
    try {
      await api.patch(`/api/users/${u.id}/`, { is_active: !u.is_active });
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка изменения пользователя");
    }
  }

  async function resetPassword(u: ManagedUser) {
    const password = window.prompt(`Новый пароль для ${u.username} (минимум 8 символов):`);
    if (!password) return;
    setError(""); setSuccess("");
    try {
      await api.post(`/api/users/${u.id}/set_password/`, { password });
      setSuccess(`Пароль пользователя ${u.username} изменён.`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка сброса пароля");
    }
  }

  function openEditUser(u: ManagedUser) {
    setError(""); setSuccess("");
    const role = roles.find((r) => r.code === u.role_codes?.[0]);
    setEditingUser(u);
    setEditForm({
      username: u.username, email: u.email || "", first_name: u.first_name || "",
      last_name: u.last_name || "", is_active: u.is_active, role_id: role ? String(role.id) : "",
    });
  }

  async function saveEditUser(e: React.FormEvent) {
    e.preventDefault();
    if (!editingUser) return;
    setError(""); setSuccess("");
    try {
      await api.patch(`/api/users/${editingUser.id}/`, {
        username: editForm.username, email: editForm.email,
        first_name: editForm.first_name, last_name: editForm.last_name,
        is_active: editForm.is_active,
        role_ids: editForm.role_id ? [Number(editForm.role_id)] : [],
      });
      setSuccess(`Пользователь ${editForm.username} обновлён. Изменение записано в аудит.`);
      setEditingUser(null);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка изменения пользователя");
    }
  }

  async function deleteUser(u: ManagedUser) {
    const confirmed = window.confirm(
      `Удалить пользователя ${u.username}?\n\nПользователь будет удалён безвозвратно, удаление запишется в журнал аудита.`
    );
    if (!confirmed) return;
    setError(""); setSuccess("");
    try {
      await api.delete(`/api/users/${u.id}/`);
      setSuccess(`Пользователь ${u.username} удалён. Запись об удалении внесена в журнал аудита.`);
      if (editingUser?.id === u.id) setEditingUser(null);
      if (totpUser?.id === u.id) { setTotpUser(null); setTotpUri(""); setTotpRecovery([]); }
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка удаления пользователя");
    }
  }

  async function startTotp(u: ManagedUser) {
    setError(""); setSuccess("");
    setTotpUser(u); setTotpUri(""); setTotpCode(""); setTotpRecovery([]);
    try {
      const res = await api.post<{ otpauth_uri: string }>(`/api/users/${u.id}/totp-setup/`, {});
      setTotpUri(res.otpauth_uri);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка запуска настройки 2FA (TOTP)");
    }
  }

  async function confirmTotp() {
    if (!totpUser) return;
    setError(""); setSuccess("");
    try {
      const res = await api.post<{ recovery_codes: string[] }>(`/api/users/${totpUser.id}/totp-confirm/`, { code: totpCode });
      setTotpRecovery(res.recovery_codes || []);
      setTotpUri(""); setTotpCode("");
      setSuccess(`2FA (TOTP) включена для пользователя ${totpUser.username} — сохраните резервные коды ниже.`);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Неверный код подтверждения");
    }
  }

  async function clearAudit() {
    const periodLabels: Record<string, string> = {
      all: "полностью", "7": "за последние 7 дней", "30": "за последние 30 дней",
      "90": "за последние 90 дней", custom: `за период ${auditDateFrom || "…"} — ${auditDateTo || "…"}`,
    };
    const confirmed = window.confirm(
      `Очистить журнал аудита (${periodLabels[auditPeriod] || auditPeriod})?\n\nУдаление записей необратимо. После очистки в журнале останется только запись о самой этой очистке.`
    );
    if (!confirmed) return;
    setError(""); setSuccess("");
    try {
      const body: Record<string, string> = { period: auditPeriod };
      if (auditPeriod === "custom") { body.date_from = auditDateFrom; body.date_to = auditDateTo; }
      const res = await api.post<{ deleted: number; period_label: string }>("/api/audit/clear/", body);
      setSuccess(`Журнал аудита очищен (${res.period_label}): удалено записей: ${res.deleted}.`);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка очистки журнала аудита");
    }
  }

  async function createConnection(e: React.FormEvent) {
    e.preventDefault();
    setError(""); setSuccess(""); setNewKey("");
    try {
      const res = await api.post<{ api_key_once?: string }>("/api/integrations/connections/", {
        name: connForm.name, base_url: connForm.base_url, system_type: "ONEC_KA", connection_config: {},
      });
      if (res.api_key_once) setNewKey(res.api_key_once);
      setSuccess("Подключение создано. API-ключ показан один раз — сохраните его в настройки 1С.");
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка создания подключения");
    }
  }

  async function saveSettings() {
    setError(""); setSuccess("");
    try {
      await api.patch("/api/system/settings/", { auto_classification_enabled: Boolean(settings.auto_classification_enabled) });
      setSuccess("Настройки сохранены (записано в аудит).");
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка сохранения настроек");
    }
  }

  async function runBackup() {
    setError(""); setSuccess("");
    try {
      await api.post("/api/system/backups/run_now/", {});
      setSuccess("Резервная копия создана, контрольная сумма зафиксирована в реестре.");
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка резервного копирования");
    }
  }

  async function refreshRates() {
    setError(""); setSuccess("");
    try {
      const res = await api.post<{ detail: string }>("/api/exchange-rates/refresh/", {});
      setSuccess(res.detail);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка обновления курсов");
    }
  }

  return (
    <div>
      <h1>Администрирование</h1>
      {error && <div className="error">{error}</div>}
      {success && <div className="success">{success}{newKey && <div>API-ключ подключения: <code>{newKey}</code></div>}</div>}

      {canUsers && (
        <div className="panel">
          <h2>Пользователи</h2>
          <table>
            <thead><tr><th>Логин</th><th>ФИО</th><th>Роли</th><th>Активен</th><th>Действия</th></tr></thead>
            <tbody>
              {users.map((u) => (
                <tr key={u.id}>
                  <td>{u.username}</td><td>{u.last_name} {u.first_name}</td>
                  <td>{u.role_codes.map((c) => <span className="badge" key={c}>{roleLabel(c)}</span>)}</td>
                  <td>{u.is_active ? "Да" : "Нет"}</td>
                  <td><div className="row-actions">
                    <button className="secondary" onClick={() => openEditUser(u)}>Редактировать</button>
                    <button className="secondary" onClick={() => void toggleUser(u)}>{u.is_active ? "Блокировать" : "Разблокировать"}</button>
                    <button className="secondary" onClick={() => void resetPassword(u)}>Сбросить пароль</button>
                    {u.totp_enabled ? (
                      <span className="badge">2FA включена</span>
                    ) : (
                      <button className="secondary" onClick={() => void startTotp(u)}>Включить 2FA (TOTP)</button>
                    )}
                    <button className="danger" onClick={() => void deleteUser(u)} disabled={u.username === user.username} title={u.username === user.username ? "Нельзя удалить текущего пользователя" : undefined}>Удалить</button>
                  </div></td>
                </tr>
              ))}
            </tbody>
          </table>

          {editingUser && (
            <form onSubmit={saveEditUser} style={{ marginTop: 16 }} className="panel">
              <h3 style={{ marginTop: 0 }}>Редактирование пользователя: {editingUser.username}</h3>
              <div className="form-grid">
                <div className="field"><label>Логин</label><input value={editForm.username} onChange={(e) => setEditForm({ ...editForm, username: e.target.value })} required /></div>
                <div className="field"><label>Email</label><input type="email" value={editForm.email} onChange={(e) => setEditForm({ ...editForm, email: e.target.value })} /></div>
                <div className="field"><label>Имя</label><input value={editForm.first_name} onChange={(e) => setEditForm({ ...editForm, first_name: e.target.value })} /></div>
                <div className="field"><label>Фамилия</label><input value={editForm.last_name} onChange={(e) => setEditForm({ ...editForm, last_name: e.target.value })} /></div>
                <div className="field"><label>Роль</label>
                  <select value={editForm.role_id} onChange={(e) => setEditForm({ ...editForm, role_id: e.target.value })}>
                    <option value="">— без роли —</option>
                    {roles.map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}
                  </select>
                </div>
                <div className="field">
                  <label>Активен</label>
                  <label><input type="checkbox" style={{ width: "auto" }} checked={editForm.is_active} onChange={(e) => setEditForm({ ...editForm, is_active: e.target.checked })} /> Учётная запись активна</label>
                </div>
              </div>
              <div className="row-actions">
                <button type="submit">Сохранить изменения</button>
                <button className="secondary" type="button" onClick={() => setEditingUser(null)}>Отмена</button>
              </div>
            </form>
          )}

          {totpUser && (
            <div className="panel" style={{ marginTop: 16 }}>
              <h3 style={{ marginTop: 0 }}>Включение 2FA (TOTP) для пользователя {totpUser.username}</h3>
              {totpRecovery.length > 0 ? (
                <div>
                  <div className="success">2FA включена. Сохраните резервные коды сейчас — каждый используется один раз:</div>
                  <pre className="code">{totpRecovery.join("\n")}</pre>
                  <button className="secondary" onClick={() => { setTotpUser(null); setTotpRecovery([]); }}>Понятно, коды сохранены</button>
                </div>
              ) : totpUri ? (
                <div>
                  <p className="small">Передайте пользователю {totpUser.username} этот секрет/URI для приложения-аутентификатора и ведите полученный от него 6-значный код ниже:</p>
                  <pre className="code">{totpUri}</pre>
                  <div className="field" style={{ maxWidth: 320 }}>
                    <label>Код подтверждения</label>
                    <input value={totpCode} onChange={(e) => setTotpCode(e.target.value)} placeholder="6-значный код из приложения" />
                  </div>
                  <div className="row-actions">
                    <button onClick={() => void confirmTotp()}>Подтвердить включение 2FA</button>
                    <button className="secondary" onClick={() => { setTotpUser(null); setTotpUri(""); setTotpCode(""); }}>Отмена</button>
                  </div>
                </div>
              ) : (
                <p className="muted">Запуск настройки 2FA…</p>
              )}
            </div>
          )}

          <form onSubmit={createUser} style={{ marginTop: 16 }}>
            <div className="form-grid">
              <div className="field"><label>Логин</label><input value={userForm.username} onChange={(e) => setUserForm({ ...userForm, username: e.target.value })} required /></div>
              <div className="field"><label>Пароль</label><input type="password" value={userForm.password} onChange={(e) => setUserForm({ ...userForm, password: e.target.value })} required minLength={8} /></div>
              <div className="field"><label>Имя</label><input value={userForm.first_name} onChange={(e) => setUserForm({ ...userForm, first_name: e.target.value })} /></div>
              <div className="field"><label>Фамилия</label><input value={userForm.last_name} onChange={(e) => setUserForm({ ...userForm, last_name: e.target.value })} /></div>
              <div className="field"><label>Роль</label>
                <select value={userForm.role_id} onChange={(e) => setUserForm({ ...userForm, role_id: e.target.value })}>
                  <option value="">— роль —</option>
                  {roles.map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}
                </select>
              </div>
            </div>
            <button type="submit">Создать пользователя</button>
          </form>
        </div>
      )}

      {(canIntegrations || canSettings) && (
        <div className="panel">
          <h2>Интеграция с 1С и настройки</h2>
          {canIntegrations && (
            <>
              <table>
                <thead><tr><th>Подключение</th><th>Тип</th><th>URL</th><th>Активно</th><th>Последнее подключение</th></tr></thead>
                <tbody>
                  {connections.map((c) => (
                    <tr key={c.id}><td>{c.name}</td><td>{c.system_type}</td><td>{c.base_url || "—"}</td><td>{c.is_active ? "Да" : "Нет"}</td><td>{c.last_connection_at ? new Date(c.last_connection_at).toLocaleString("ru-RU") : "—"}</td></tr>
                  ))}
                </tbody>
              </table>
              <form onSubmit={createConnection} style={{ marginTop: 14 }}>
                <div className="form-grid">
                  <div className="field"><label>Название подключения</label><input value={connForm.name} onChange={(e) => setConnForm({ ...connForm, name: e.target.value })} required /></div>
                  <div className="field"><label>Base URL HTTP-сервиса 1С</label><input value={connForm.base_url} onChange={(e) => setConnForm({ ...connForm, base_url: e.target.value })} placeholder="http://1c-server/…" /></div>
                </div>
                <button type="submit">Создать подключение и ключ</button>
              </form>
              <h3>Журнал синхронизаций</h3>
              <table>
                <thead><tr><th>Дата</th><th>Подключение</th><th>Тип</th><th>Статус</th><th className="num">Создано</th><th className="num">Ошибок</th></tr></thead>
                <tbody>
                  {runs.map((r) => (
                    <tr key={r.id}><td>{new Date(r.started_at).toLocaleString("ru-RU")}</td><td>{r.connection_name || "demo-ключ"}</td><td>{r.sync_type}</td><td>{r.status}</td><td className="num">{r.records_created}</td><td className="num">{r.records_errors}</td></tr>
                  ))}
                </tbody>
              </table>
            </>
          )}
          {canSettings && (
            <div style={{ marginTop: 16 }}>
              <label><input type="checkbox" style={{ width: "auto" }} checked={Boolean(settings.auto_classification_enabled)} onChange={(e) => setSettings({ ...settings, auto_classification_enabled: e.target.checked })} /> Автоматическая классификация включена (ручная всегда доступна и имеет приоритет)</label>
              <div className="row-actions" style={{ marginTop: 10 }}>
                <button onClick={() => void saveSettings()}>Сохранить настройки</button>
                <button className="secondary" onClick={() => void refreshRates()}>Обновить курсы ЦБ РФ</button>
                {canBackups && <button className="secondary" onClick={() => void runBackup()}>Создать резервную копию сейчас</button>}
              </div>
            </div>
          )}
        </div>
      )}

      {canBackups && (
        <div className="panel">
          <h2>Резервные копии</h2>
          <table>
            <thead><tr><th>Дата</th><th>Файл</th><th>Статус</th><th>Контрольная сумма SHA-256</th><th>Ошибка</th></tr></thead>
            <tbody>
              {backups.map((b) => (
                <tr key={b.id}><td>{new Date(b.started_at).toLocaleString("ru-RU")}</td><td>{b.file_name}</td><td>{b.status}</td><td className="small" style={{ wordBreak: "break-all" }}>{b.checksum || "—"}</td><td>{b.error_message}</td></tr>
              ))}
              {backups.length === 0 && <tr><td colSpan={5} className="muted">Копий пока нет.</td></tr>}
            </tbody>
          </table>
        </div>
      )}

      {canAudit && (
        <div className="panel">
          <h2>Журнал аудита</h2>
          {canSettings && (
            <div className="filters" style={{ marginBottom: 14 }}>
              <div className="field">
                <label>Период очистки</label>
                <select value={auditPeriod} onChange={(e) => setAuditPeriod(e.target.value)}>
                  <option value="all">Полностью</option>
                  <option value="7">Последние 7 дней</option>
                  <option value="30">Последние 30 дней</option>
                  <option value="90">Последние 90 дней</option>
                  <option value="custom">Произвольный период</option>
                </select>
              </div>
              {auditPeriod === "custom" && (
                <>
                  <div className="field"><label>С даты</label><input type="date" value={auditDateFrom} onChange={(e) => setAuditDateFrom(e.target.value)} /></div>
                  <div className="field"><label>По дату</label><input type="date" value={auditDateTo} onChange={(e) => setAuditDateTo(e.target.value)} /></div>
                </>
              )}
              <button className="danger" onClick={() => void clearAudit()}>Очистить журнал аудита</button>
            </div>
          )}
          <table>
            <thead><tr><th>Дата/время</th><th>Пользователь</th><th>Событие</th><th>Модуль</th><th>Объект</th><th>Описание</th></tr></thead>
            <tbody>
              {audit.map((r) => (
                <tr key={r.id}>
                  <td>{new Date(r.created_at).toLocaleString("ru-RU")}</td><td>{r.username || "система"}</td>
                  <td>{r.event_type}</td><td>{r.module}</td><td>{r.object_type} #{r.object_id}</td><td>{r.description}</td>
                </tr>
              ))}
              {audit.length === 0 && <tr><td colSpan={6} className="muted">Событий пока нет.</td></tr>}
            </tbody>
          </table>
        </div>
      )}

      {!canUsers && !canAudit && !canIntegrations && !canSettings && (
        <div className="panel"><p className="muted">У вашей роли нет административных разрешений. Разделы появятся после назначения роли ADMIN или CFO.</p></div>
      )}
    </div>
  );
}
