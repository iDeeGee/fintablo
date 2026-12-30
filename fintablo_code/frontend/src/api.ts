export interface User {
  id: number;
  username: string;
  first_name: string;
  last_name: string;
  email: string;
  is_active: boolean;
  role_codes: string[];
  permission_codes: string[];
  totp_enabled: boolean;
}

function getCookie(name: string): string | null {
  const match = document.cookie.match(new RegExp(`(^|;)\\s*${name}\\s*=\\s*([^;]+)`));
  return match ? decodeURIComponent(match[2]) : null;
}

export async function apiRequest<T>(path: string, options: RequestInit = {}): Promise<T> {
  const method = (options.method || "GET").toUpperCase();
  const headers = new Headers(options.headers || {});
  const isForm = options.body instanceof FormData;
  if (options.body && !isForm && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  if (method !== "GET") {
    let csrf = getCookie("csrftoken");
    if (!csrf) {
      // Первый изменяющий запрос: получаем csrftoken cookie у backend.
      await fetch("/api/auth/csrf/", { credentials: "include" }).catch(() => undefined);
      csrf = getCookie("csrftoken");
    }
    if (csrf) headers.set("X-CSRFToken", csrf);
  }
  const response = await fetch(path, { ...options, headers, credentials: "include" });
  const text = await response.text();
  let data: unknown = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = text;
  }
  if (!response.ok) {
    const detail =
      (data as { detail?: string })?.detail ||
      (typeof data === "object" && data !== null ? JSON.stringify(data) : `HTTP ${response.status}`);
    throw new Error(detail || `HTTP ${response.status}`);
  }
  return data as T;
}

export const api = {
  get: <T>(path: string) => apiRequest<T>(path),
  post: <T>(path: string, body?: unknown) =>
    apiRequest<T>(path, { method: "POST", body: body === undefined ? undefined : JSON.stringify(body) }),
  patch: <T>(path: string, body: unknown) =>
    apiRequest<T>(path, { method: "PATCH", body: JSON.stringify(body) }),
  delete: <T>(path: string, body?: unknown) =>
    apiRequest<T>(path, { method: "DELETE", body: body ? JSON.stringify(body) : undefined }),
  postForm: <T>(path: string, form: FormData) => apiRequest<T>(path, { method: "POST", body: form }),
  fetchCsrf: () => apiRequest<unknown>("/api/auth/me/").catch(() => null),
};

export function fmtMoney(value: string | number | null | undefined, currency = "RUB"): string {
  if (value === null || value === undefined || value === "") return "—";
  const num = typeof value === "number" ? value : Number(value);
  if (Number.isNaN(num)) return String(value);
  return `${num.toLocaleString("ru-RU", { minimumFractionDigits: 2, maximumFractionDigits: 2 })} ${currency}`;
}

export function hasPerm(user: User | null, code: string): boolean {
  return !!user && (user.permission_codes || []).includes(code);
}

export const ROLE_LABELS: Record<string, string> = {
  ADMIN: "Администратор",
  CEO: "Генеральный директор",
  CFO: "Финансовый директор",
  COO: "Операционный директор",
  ANALYST: "Аналитик",
};

export function roleLabel(code: string): string {
  return ROLE_LABELS[code] || code;
}

export function hasRole(user: User | null, ...codes: string[]): boolean {
  return !!user && (user.role_codes || []).some((c) => codes.includes(c));
}

export function todayIso(): string {
  return new Date().toISOString().slice(0, 10);
}

export function monthStartIso(offsetMonths = 0): string {
  const d = new Date();
  d.setDate(1);
  d.setMonth(d.getMonth() + offsetMonths);
  return d.toISOString().slice(0, 10);
}
