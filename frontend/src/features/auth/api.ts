import { apiRequest } from "@/lib/api";
import type { components } from "@/lib/api-schema";

export type LoginRequest = components["schemas"]["LoginRequest"];
export type TokenResponse = components["schemas"]["TokenResponse"];

export interface HealthResponse {
  status: "healthy" | "degraded" | "unhealthy";
  database: string;
  redis: string;
}

export function loginStaff(payload: LoginRequest): Promise<TokenResponse> {
  return apiRequest<TokenResponse>("/auth/login", {
    method: "POST",
    body: payload,
    timeoutMs: 15_000,
  });
}

export function fetchSystemHealth(): Promise<HealthResponse> {
  return apiRequest<HealthResponse>("/health", {
    method: "GET",
    timeoutMs: 6_000,
  });
}
