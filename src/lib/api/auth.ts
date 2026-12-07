import { USE_MOCKS, request, setAccessToken } from "./client";
import { latency } from "@/lib/mock/utils";
import type { Organization } from "@/lib/types";

export interface LoginPayload {
  email: string;
  password: string;
  remember: boolean;
}

export interface AuthSession {
  /** Present on live responses; kept in memory by the API client only. */
  accessToken?: string;
  refreshToken?: string;
  user: {
    id: string;
    name: string;
    email: string;
    role: "owner" | "admin" | "manager" | "member" | "viewer";
    department: string;
    organizationId: string;
  };
  organizations: Organization[];
}

const organizations: Organization[] = [
  {
    id: "org_acme",
    name: "Acme Technologies",
    plan: "Enterprise",
    memberCount: 42,
    role: "owner",
    createdAt: "2025-06-01T00:00:00.000Z",
  },
  {
    id: "org_demo",
    name: "Demo Organization",
    plan: "Business",
    memberCount: 8,
    role: "admin",
    createdAt: "2025-11-14T00:00:00.000Z",
  },
];

function sessionFor(name: string, email: string): AuthSession {
  return {
    user: {
      id: "usr_vishv",
      name,
      email,
      role: "owner",
      department: "Executive",
      organizationId: "org_acme",
    },
    organizations,
  };
}

export async function login(payload: LoginPayload): Promise<AuthSession> {
  if (USE_MOCKS) {
    await latency(600, 1100);
    if (!payload.email.includes("@") || payload.password.length < 4) {
      throw new Error("Invalid email or password. Please try again.");
    }
    const name = payload.email.split("@")[0];
    const pretty = name
      .split(/[._-]/)
      .filter(Boolean)
      .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
      .join(" ");
    return sessionFor(pretty || "Vishvendra Vadla", payload.email);
  }
  const session = await request<AuthSession>("/auth/login", {
    method: "POST",
    body: payload,
  });
  setAccessToken(session.accessToken ?? null);
  return session;
}

export async function signup(payload: {
  name: string;
  email: string;
  password: string;
  organizationName: string;
}): Promise<AuthSession> {
  if (USE_MOCKS) {
    await latency(800, 1400);
    return sessionFor(payload.name, payload.email);
  }
  const session = await request<AuthSession>("/auth/signup", {
    method: "POST",
    body: payload,
  });
  setAccessToken(session.accessToken ?? null);
  return session;
}

export async function requestPasswordReset(email: string): Promise<{ ok: true }> {
  if (USE_MOCKS) {
    await latency(600, 1000);
    return { ok: true };
  }
  return request("/auth/forgot-password", { method: "POST", body: { email } });
}

export async function resetPassword(token: string, newPassword: string): Promise<{ ok: true }> {
  if (USE_MOCKS) {
    await latency(600, 1000);
    return { ok: true };
  }
  return request("/auth/reset-password", { method: "POST", body: { token, new_password: newPassword } });
}

export async function acceptInvite(payload: {
  token: string;
  password: string;
  name?: string;
}): Promise<AuthSession> {
  if (USE_MOCKS) {
    await latency(500, 800);
    const session = sessionFor(payload.name?.trim() || "Invited Member", "invited@acmetech.io");
    setAccessToken(session.accessToken ?? null);
    return session;
  }
  const session = await request<AuthSession>("/auth/accept-invite", {
    method: "POST",
    body: {
      token: payload.token,
      password: payload.password,
      ...(payload.name?.trim() ? { name: payload.name.trim() } : {}),
    },
  });
  setAccessToken(session.accessToken ?? null);
  return session;
}

export async function logout(): Promise<void> {
  if (USE_MOCKS) {
    await latency(200, 400);
    setAccessToken(null);
    return;
  }
  try {
    await request("/auth/logout", { method: "POST" });
  } finally {
    setAccessToken(null);
  }
}

export async function getMe(): Promise<AuthSession> {
  if (USE_MOCKS) {
    await latency(200, 400);
    return sessionFor("Vishvendra Vadla", "vishvendra@acmetech.io");
  }
  // No tenant hint on bootstrap: the server picks the user's membership and
  // the app then adopts that organization. This prevents a stale persisted
  // organization from blocking an otherwise valid session.
  const raw = await request<AuthSession>("/auth/me", {
    method: "GET",
    tenantHint: false,
  });
  setAccessToken(raw.accessToken ?? null);
  return {
    user: {
      id: raw.user.id,
      name: raw.user.name,
      email: raw.user.email,
      role: raw.user.role,
      department: raw.user.department,
      organizationId: raw.user.organizationId,
    },
    organizations: raw.organizations ?? [],
  };
}

export async function oauthSignIn(provider: "google" | "microsoft"): Promise<AuthSession> {
  if (USE_MOCKS) {
    await latency(700, 1200);
    return sessionFor("Vishvendra Vadla", `vishvendra@${provider === "google" ? "gmail" : "outlook"}.com`);
  }
  const session = await request<AuthSession>(`/auth/oauth/${provider}`, { method: "POST" });
  setAccessToken(session.accessToken ?? null);
  return session;
}

export async function updateProfile(payload: {
  name?: string;
  department?: string;
}): Promise<AuthSession> {
  if (USE_MOCKS) {
    await latency(250, 500);
    return sessionFor(payload.name ?? "Vishvendra Vadla", "vishvendra@acmetech.io");
  }
  const session = await request<AuthSession>("/auth/profile", {
    method: "PATCH",
    body: payload,
  });
  setAccessToken(session.accessToken ?? null);
  return session;
}

export async function changePassword(payload: {
  currentPassword: string;
  newPassword: string;
}): Promise<{ ok: true }> {
  if (USE_MOCKS) {
    await latency(250, 500);
    return { ok: true };
  }
  return request("/auth/change-password", { method: "POST", body: payload });
}
