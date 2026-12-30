import { useState } from "react";
import { api, apiRequest } from "../api";

export default function Login({ onLoggedIn }: { onLoggedIn: () => Promise<void> }) {
  const [username, setUsername] = useState("admin");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [totpRequired, setTotpRequired] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function submitLogin(e: React.FormEvent) {
    e.preventDefault();
    setError("");
    setBusy(true);
    try {
      // Сначала получаем CSRF-cookie недоступным GET-запросом страницы нельзя:
      // Django выставит csrftoken при любом ответе с сессионным middleware после первого запроса.
      const data = await api.post<{ totp_required: boolean }>("/api/auth/login/", { username, password });
      if (data.totp_required) {
        setTotpRequired(true);
      } else {
        await onLoggedIn();
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка входа");
    } finally {
      setBusy(false);
    }
  }

  async function submitTotp(e: React.FormEvent) {
    e.preventDefault();
    setError("");
    setBusy(true);
    try {
      await api.post("/api/auth/totp/verify/", { code });
      await onLoggedIn();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Неверный код");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="login-wrap">
      <div className="login-card">
        <h1>Финансовое табло</h1>
        <div className="subtitle">Корпоративная система финансового мониторинга предприятия</div>
        {error && <div className="error">{error}</div>}
        {!totpRequired ? (
          <form onSubmit={submitLogin}>
            <div className="field">
              <label htmlFor="username">Логин</label>
              <input id="username" value={username} onChange={(e) => setUsername(e.target.value)} required autoComplete="username" />
            </div>
            <div className="field">
              <label htmlFor="password">Пароль</label>
              <input id="password" type="password" value={password} onChange={(e) => setPassword(e.target.value)} required autoComplete="current-password" />
            </div>
            <button type="submit" disabled={busy} style={{ width: "100%" }}>
              {busy ? "Вход…" : "Войти"}
            </button>
            <p className="muted" style={{ marginTop: 12 }}>
              Начальная учётная запись создаётся командой seed_demo. После первого входа смените пароль администратора.
            </p>
          </form>
        ) : (
          <form onSubmit={submitTotp}>
            <p className="small">Введите 6-значный код из приложения-аутентификатора (TOTP) или резервный код восстановления.</p>
            <div className="field">
              <label htmlFor="totp">Код подтверждения</label>
              <input id="totp" value={code} onChange={(e) => setCode(e.target.value)} required autoComplete="one-time-code" />
            </div>
            <button type="submit" disabled={busy} style={{ width: "100%" }}>
              {busy ? "Проверка…" : "Подтвердить вход"}
            </button>
          </form>
        )}
      </div>
    </div>
  );
}

// Неиспользуемый экспорт для совместимости типов (убирает предупреждение линтера при tree-shaking).
export { apiRequest };
