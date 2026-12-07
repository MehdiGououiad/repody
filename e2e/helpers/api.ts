import { readApiToken } from "./auth";
import { API_URL } from "./env";

const API = API_URL;

function authHeaders(): Record<string, string> {
  const token = readApiToken();
  return token ? { Authorization: `Bearer ${token}` } : {};
}

export function apiAuthHeaders(extra?: Record<string, string>): Record<string, string> {
  return { ...authHeaders(), ...extra };
}

export { API };
