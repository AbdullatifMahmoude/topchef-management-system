import type { components } from "./api-schema";

export type StaffRole = components["schemas"]["UserRole"];
export type TokenResponse = components["schemas"]["TokenResponse"];

const SESSION_KEYS = [
  "token",
  "token_type",
  "user_id",
  "username",
  "full_name",
  "role",
  "user",
] as const;

export interface StoredSession {
  token: string;
  role: string;
  username: string;
  fullName: string;
}

export function getDestinationForRole(role: string): string | null {
  if (role === "cashier") return "/ui/cashier";
  if (role === "admin") return "/dashboard.html";
  return null;
}

export function saveSession(data: TokenResponse): void {
  localStorage.setItem("token", data.access_token);
  localStorage.setItem("token_type", data.token_type ?? "bearer");
  localStorage.setItem("user_id", String(data.user_id));
  localStorage.setItem("username", data.username);
  localStorage.setItem("role", data.role);
  localStorage.setItem("full_name", data.username);
}

export function getSession(): StoredSession | null {
  try {
    const token = localStorage.getItem("token");
    const role = localStorage.getItem("role");
    if (!token || !role) return null;
    const username = localStorage.getItem("username") ?? "";
    const fullName = localStorage.getItem("full_name") ?? username;
    return { token, role, username, fullName };
  } catch {
    return null;
  }
}

export function clearSession(): void {
  try {
    SESSION_KEYS.forEach((key) => localStorage.removeItem(key));
  } catch {
    // Ignore storage access errors in restricted browsers.
  }
}
