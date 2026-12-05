import { test, expect } from "@playwright/test";
import { runId } from "./session";

export const API = "http://localhost:8000";
export const EMAIL = "qa-local@securerag-test.io";
export const PASSWORD = "QaSecure!2026";

export type Session = {
  accessToken: string;
  user: { id: string; organizationId: string; role: string; email: string };
  organizations: { id: string; name: string }[];
};

export { runId };
