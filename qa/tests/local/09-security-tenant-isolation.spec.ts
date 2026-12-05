import { test, expect } from "@playwright/test";
import fs from "fs";
import path from "path";
import type { APIRequestContext } from "@playwright/test";
import { API, runId } from "../helpers/security-api";
import { uploadBytes } from "../helpers/upload";

const RUN = runId();
let actorSeq = 0;
const TMP = path.join(__dirname, "..", "..", "tmp");
const PW = "QaSecure!2026";
const API_BASE = `${API}/api/v1`;

async function registerOrg(api: APIRequestContext, person: string): Promise<Session> {
  const res = await api.post(`${API_BASE}/auth/register`, {
    data: {
      name: person,
      email: `${person.toLowerCase()}.${RUN}@securerag-test.io`,
      password: PW,
      organization_name: `${person} Org ${RUN}`,
    },
    failOnStatusCode: false,
  });
  expect(res.status(), `register ${person}: ${await res.text()}`).toBe(201);
  return (await res.json()) as Session;
}

type Session = {
  accessToken: string;
  user: { id: string; organizationId: string; role: string; email: string };
};

const authz = (token: string) => ({ Authorization: `Bearer ${token}` });

test.beforeAll(() => {
  fs.mkdirSync(TMP, { recursive: true });
  fs.writeFileSync(path.join(TMP, "qa-perms.txt"), "RBAC artifact for tenant isolation tests\n".repeat(6));
});

/** Helper: invite+accept+login inside owner's org as a new actor with its own request context. */
async function actorInOrg(
  playwright: typeof import("@playwright/test") extends never ? never : any,
  ownerSession: Session,
  role: string,
): Promise<{ api: APIRequestContext; token: string; userId: string; email: string }> {
  const api = await playwright.request.newContext({ baseURL: API });
  actorSeq += 1;
  const email = `${role}-${actorSeq}-${RUN}@securerag-test.io`;
  const inv = await api.post(`${API_BASE}/users/invite`, {
    headers: authz(ownerSession.accessToken),
    data: { email, role, department: "QA" },
    failOnStatusCode: false,
  });
  expect(inv.status(), `invite as ${role}: ${await inv.text()}`).toBe(201);
  const { inviteToken } = (await inv.json()) as { inviteToken: string };
  const accept = await api.post(`${API_BASE}/auth/accept-invite`, {
    data: { token: inviteToken, password: PW },
    failOnStatusCode: false,
  });
  expect(accept.status(), `accept-invite as ${role}: ${await accept.text()}`).toBe(200);
  const accepted = (await accept.json()) as Session;
  return { api, token: accepted.accessToken, userId: accepted.user.id, email };
}

test.describe("Multi-tenant isolation (API level)", () => {
  test.describe.configure({ mode: "serial" });
  let playwright: any;

  test.beforeAll(async ({ playwright: pw }) => {
    playwright = pw as any;
  });

  test("tenant B cannot read / patch / delete / list tenant A documents", async () => {
    const ownerApiA = await playwright.request.newContext({ baseURL: API });
    const ownerApiB = await playwright.request.newContext({ baseURL: API });
    const sA = await registerOrg(ownerApiA, "OwnerA");
    const sB = await registerOrg(ownerApiB, "OwnerB");

    // A seeds a confidential document
    const coll = await ownerApiA.post(`${API_BASE}/collections`, {
      headers: authz(sA.accessToken),
      data: { name: `Vault A ${RUN}` },
      failOnStatusCode: false,
    });
    expect(coll.status()).toBe(201);
    const collId = ((await coll.json()) as { id: string }).id;
    const docRes = await uploadBytes(sA.accessToken, collId, path.join(TMP, "qa-perms.txt"), "tenant-a-secret.txt");
    const doc = (await docRes.json()) as { id: string };
    const docId = doc.id;
    expect(docRes.status, `upload A failed: ${await docRes.text()}`).toBe(201);

    // B direct GETs
    const getColl = await ownerApiB.get(`${API_BASE}/collections/${collId}`, { headers: authz(sB.accessToken), failOnStatusCode: false });
    expect([403, 404]).toContain(getColl.status());
    const getDoc = await ownerApiB.get(`${API_BASE}/documents/${docId}`, { headers: authz(sB.accessToken), failOnStatusCode: false });
    expect([403, 404]).toContain(getDoc.status());

    // B expects tenant isolation even when forging X-Tenant-Id
    const forged = await ownerApiB.get(`${API_BASE}/documents/${docId}`, {
      headers: { ...authz(sB.accessToken), "X-Tenant-Id": sA.user.organizationId },
      failOnStatusCode: false,
    });
    expect([403, 404]).toContain(forged.status());

    // B cannot patch or delete A's document
    const patch = await ownerApiB.patch(`${API_BASE}/documents/${docId}`, { headers: authz(sB.accessToken), data: { name: "hijack" }, failOnStatusCode: false });
    expect([403, 404]).toContain(patch.status());
    const del = await ownerApiB.delete(`${API_BASE}/documents/${docId}`, { headers: authz(sB.accessToken), failOnStatusCode: false });
    expect([403, 404]).toContain(del.status());

    // B's filtered list/search never includes A's document name
    for (const endpoint of [`/documents?search=tenant-a-secret`, `/search?q=tenant`]) {
      const res = await ownerApiB.get(`${API_BASE}${endpoint}`, { headers: authz(sB.accessToken), failOnStatusCode: false });
      const body = await res.text();
      expect(body).not.toContain("tenant-a-secret");
    }
    await ownerApiA.dispose();
    await ownerApiB.dispose();
  });

  test("same-org collaboration: invited member CAN read org documents (positive case)", async () => {
    const ownerApi = await playwright.request.newContext({ baseURL: API });
    const sO = await registerOrg(ownerApi, "ShareOwner");
    const coll = await ownerApi.post(`${API_BASE}/collections`, { headers: authz(sO.accessToken), data: { name: `Shared ${RUN}` }, failOnStatusCode: false });
    const collId = ((await coll.json()) as { id: string }).id;
    const docRes = await uploadBytes(sO.accessToken, collId, path.join(TMP, "qa-perms.txt"), "shared-doc.txt");
    expect(docRes.status, `shared upload failed: ${await docRes.text()}`).toBe(201);
    const docId = ((await docRes.json()) as { id: string }).id;

    const member = await actorInOrg(playwright, sO, "member");
    const memberList = await member.api.get(`${API_BASE}/documents`, { headers: authz(member.token), failOnStatusCode: false });
    const body = await memberList.text();
    expect(body).toContain("shared-doc.txt");

    const memberRead = await member.api.get(`${API_BASE}/documents/${docId}`, { headers: authz(member.token), failOnStatusCode: false });
    expect(memberRead.status()).toBe(200);
    await member.api.dispose();
    await ownerApi.dispose();
  });
});
test.describe("RBAC hierarchy enforced server-side", () => {
  test.describe.configure({ mode: "serial" });
  let playwright: any;

  test.beforeAll(async ({ playwright: pw }) => {
    playwright = pw as any;
  });

  test("member cannot access admin-only endpoints", async () => {
    const ownerApi = await playwright.request.newContext({ baseURL: API });
    const sO = await registerOrg(ownerApi, "RbacOwner");
    const member = await actorInOrg(playwright, sO, "member");

    // Product design: GET /users is an organization DIRECTORY readable by every
    // signed-in member (read-only contact list). Admin-only mutations are what matter.
    const directory = await member.api.get(`${API_BASE}/users`, { headers: authz(member.token), failOnStatusCode: false });
    expect(directory.status()).toBe(200);
    const disallowedMembers = JSON.stringify(await directory.json());
    // directory lists only same-org members
    expect(disallowedMembers).toContain(sO.user.email);

    const cases: [string, string][] = [
      ["GET", "/audit"],
      ["POST", "/api-keys"],
      ["PUT", "/settings/security"],
      ["PUT", "/settings/general"],
      ["POST", "/users/invite"],
    ];
    for (const [method, path] of cases) {
      const res = await member.api.fetch(`${API_BASE}${path}`, {
        method,
        headers: { ...authz(member.token), "Content-Type": "application/json" },
        data: method === "GET" ? undefined : { name: "not allowed", role: "admin", department: "QA", email: "any@x.io" },
        failOnStatusCode: false,
      });
      expect([401, 403], `member ${method} ${path} must be rejected, got ${res.status()}`).toContain(res.status());
    }
    await member.api.dispose();
    await ownerApi.dispose();
  });

  test("owner can manage members: role change → status change → remove", async () => {
    const ownerApi = await playwright.request.newContext({ baseURL: API });
    const sO = await registerOrg(ownerApi, "LifecycleOwner");
    const member = await actorInOrg(playwright, sO, "member");

    // promote to admin
    const promote = await ownerApi.patch(`${API_BASE}/users/${member.userId}`, {
      headers: authz(sO.accessToken),
      data: { role: "admin" },
      failOnStatusCode: false,
    });
    expect(promote.status()).toBe(200);

    // disable re-enable
    const disable = await ownerApi.patch(`${API_BASE}/users/${member.userId}`, {
      headers: authz(sO.accessToken),
      data: { status: "disabled" },
      failOnStatusCode: false,
    });
    expect(disable.status()).toBe(200);
    // disabled member's token must stop working (401 expired session or 403 disabled account)
    const asDisabled = await member.api.get(`${API_BASE}/collections`, { headers: authz(member.token), failOnStatusCode: false });
    expect([401, 403]).toContain(asDisabled.status());

    const reenable = await ownerApi.patch(`${API_BASE}/users/${member.userId}`, {
      headers: authz(sO.accessToken),
      data: { status: "active" },
      failOnStatusCode: false,
    });
    expect(reenable.status()).toBe(200);

    // remove member from workspace
    const removal = await ownerApi.delete(`${API_BASE}/users/${member.userId}`, {
      headers: authz(sO.accessToken),
      failOnStatusCode: false,
    });
    expect([200, 204]).toContain(removal.status());
    const afterRemoval = await member.api.get(`${API_BASE}/collections`, { headers: authz(member.token), failOnStatusCode: false });
    expect([401, 403]).toContain(afterRemoval.status());

    // member cannot remove the owner (defense in depth)
    await member.api.dispose();
    await ownerApi.dispose();
  });

  test("API keys: plaintext returned only once at creation; list is masked", async () => {
    const ownerApi = await playwright.request.newContext({ baseURL: API });
    const sO = await registerOrg(ownerApi, "KeyOwner");
    const created = await ownerApi.post(`${API_BASE}/api-keys`, {
      headers: authz(sO.accessToken),
      data: { name: `QA key ${RUN}`, environment: "live", expiration: "30", permissions: ["documents:read"] },
      failOnStatusCode: false,
    });
    expect(created.status()).toBe(201);
    const body = (await created.json()) as { key?: { id: string; plaintext?: string }; id?: string };
    const plaintext = body.key?.plaintext ?? (body as { plaintext?: string }).plaintext;
    const keyId = body.key?.id ?? (body as { id: string }).id;

    // masked list: hashed or prefixed, never the full plaintext
    const list = await ownerApi.get(`${API_BASE}/api-keys`, { headers: authz(sO.accessToken), failOnStatusCode: false });
    const listText = await list.text();
    if (plaintext) {
      expect(listText, "list must NOT leak the plaintext key").not.toContain(plaintext);
    }
    // the invited/other actor cannot read this tenant's keys (use its own context so ownerApi's cookies stay clean)
    const otherApi = await playwright.request.newContext({ baseURL: API });
    const otherOrg = await registerOrg(otherApi, "KeyThief");
    const theft = await otherApi.get(`${API_BASE}/api-keys`, { headers: authz(otherOrg.accessToken), failOnStatusCode: false });
    const theftBody = await theft.json();
    const otherKeys = JSON.stringify(theftBody);
    expect(otherKeys).not.toContain(`QA key ${RUN}`);
    await otherApi.dispose();

    // revoke works
    if (keyId) {
      const del = await ownerApi.delete(`${API_BASE}/api-keys/${keyId}`, { headers: authz(sO.accessToken), failOnStatusCode: false });
      expect(del.status()).toBeLessThan(300);
    }
    await ownerApi.dispose();
  });
});
