import { useEffect, useState } from "react";
import { api, roleLabel, type User } from "./api";
import Accounts from "./pages/Accounts";
import Admin from "./pages/Admin";
import Budgets from "./pages/Budgets";
import Dashboard from "./pages/Dashboard";
import ImportPage from "./pages/ImportPage";
import Login from "./pages/Login";
import Transactions from "./pages/Transactions";

type Page = "dashboard" | "transactions" | "accounts" | "import" | "budgets" | "admin";

const NAV: { id: Page; label: string }[] = [
  { id: "dashboard", label: "Финансовое табло" },
  { id: "accounts", label: "Банковские счета" },
  { id: "transactions", label: "Финансовые операции" },
  { id: "import", label: "Импорт выписок" },
  { id: "budgets", label: "Бюджетирование" },
  { id: "admin", label: "Администрирование" },
];

export default function App() {
  const [user, setUser] = useState<User | null>(null);
  const [loading, setLoading] = useState(true);
  const [page, setPage] = useState<Page>("dashboard");

  async function refreshMe() {
    try {
      const me = await api.get<User>("/api/auth/me/");
      setUser(me);
    } catch {
      setUser(null);
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => { void refreshMe(); }, []);

  async function logout() {
    try { await api.post("/api/auth/logout/", {}); } catch { /* сессия уже завершена */ }
    setUser(null);
    setPage("dashboard");
  }

  if (loading) return <div style={{ padding: 40 }} className="muted">Загрузка…</div>;
  if (!user) return <Login onLoggedIn={refreshMe} />;

  return (
    <div className="layout">
      <aside className="sidebar">
        <div className="brand">Финансовое табло</div>
        <div className="brand-sub">ООО Прибой</div>
        {NAV.map((item) => (
          <button key={item.id} className={`nav-btn ${page === item.id ? "active" : ""}`} onClick={() => setPage(item.id)}>
            {item.label}
          </button>
        ))}
        <div className="spacer" />
        <div className="user-box">
          <div><strong>{user.username}</strong></div>
          <div>{user.role_codes.map(roleLabel).join(", ") || "без роли"}</div>
          <div style={{ marginTop: 10 }}>
            <button className="secondary" onClick={() => void logout()} style={{ width: "100%" }}>Выйти</button>
          </div>
        </div>
      </aside>
      <main className="content">
        {page === "dashboard" && <Dashboard />}
        {page === "accounts" && <Accounts user={user} />}
        {page === "transactions" && <Transactions user={user} />}
        {page === "import" && <ImportPage user={user} />}
        {page === "budgets" && <Budgets user={user} />}
        {page === "admin" && <Admin user={user} />}
      </main>
    </div>
  );
}
