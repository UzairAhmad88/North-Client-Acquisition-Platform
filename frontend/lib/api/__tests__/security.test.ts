// The security client must call /security/... once under the API base URL and unwrap the
// backend's { data } envelope: the screens use the result directly (users.filter, keys.map).
//
// Run with: node --experimental-strip-types --test lib/api/__tests__/security.test.ts
// No real network call is made: global fetch is replaced with an in-memory stub.

import { test } from "node:test";
import assert from "node:assert/strict";
import { registerHooks } from "node:module";

process.env.NEXT_PUBLIC_API_URL = "https://backend.example.com/api/v1";

// security.ts imports './client' without an extension, which only the bundler resolves.
registerHooks({
  resolve: (specifier, context, next) => next(specifier === "./client" ? "./client.ts" : specifier, context),
});
const { securityApi } = await import("../security.ts");

const base = "https://backend.example.com/api/v1/security";
const cases: [string, () => Promise<unknown>, string][] = [
  ["listUsers", () => securityApi.listUsers(), "GET /users"],
  ["inviteUser", () => securityApi.inviteUser({ email: "a@b.c", full_name: "A", role: "MEMBER" }), "POST /users/invite"],
  ["suspendUser", () => securityApi.suspendUser("1"), "POST /users/1/suspend"],
  ["activateUser", () => securityApi.activateUser("1"), "POST /users/1/activate"],
  ["listSessions", () => securityApi.listSessions(), "GET /sessions"],
  ["revokeSession", () => securityApi.revokeSession("1"), "POST /sessions/revoke"],
  ["revokeAllSessions", () => securityApi.revokeAllSessions(), "POST /sessions/revoke-all"],
  ["listRoles", () => securityApi.listRoles(), "GET /roles"],
  ["listPermissions", () => securityApi.listPermissions(), "GET /permissions"],
  ["setupMFA", () => securityApi.setupMFA(), "POST /mfa/setup"],
  ["stepUpAuth", () => securityApi.stepUpAuth({ password: "x" }), "POST /step-up"],
  ["listAPIKeys", () => securityApi.listAPIKeys(), "GET /api-keys"],
  ["createAPIKey", () => securityApi.createAPIKey({ name: "k", scopes: [] }), "POST /api-keys"],
  ["revokeAPIKey", () => securityApi.revokeAPIKey("1"), "DELETE /api-keys/1"],
  ["getMetrics", () => securityApi.getMetrics(), "GET /metrics"],
  ["listEvents", () => securityApi.listEvents(5), "GET /events?limit=5"],
];

test("every security call is covered here", () => {
  assert.deepEqual(cases.map(([name]) => name).sort(), Object.keys(securityApi).sort());
});

for (const [name, call, expected] of cases) {
  test(`${name} calls ${expected} and returns the unwrapped data`, async () => {
    const payload = [{ id: name }];
    let seen = "";
    const realFetch = globalThis.fetch;
    (globalThis as any).fetch = async (url: string, init: any) => {
      seen = `${init?.method ?? "GET"} ${url.replace(base, "")}`;
      return { ok: true, status: 200, json: async () => ({ data: payload }) };
    };
    try {
      assert.deepEqual(await call(), payload);
      assert.equal(seen, expected);
    } finally {
      globalThis.fetch = realFetch;
    }
  });
}
