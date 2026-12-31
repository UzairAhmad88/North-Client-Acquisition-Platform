import { test } from "node:test";
import assert from "node:assert/strict";
import { GET, POST } from "../../../app/api/v1/[...path]/route.ts";

test("preview proxy pins both ends, filters headers, and never follows redirects", async (t) => {
  const origin = "https://clientacquisitionplatform-dev-example.vercel.app";
  const api = "https://north-dev-api.onrender.com";
  const key = crypto.randomUUID().replaceAll("-", "") + crypto.randomUUID();
  const token = crypto.randomUUID();
  Object.assign(process.env, {
    VERCEL_ENV: "production", NORTH_PREVIEW_ORIGIN: origin, NORTH_PROXY_KEY: key, NORTH_API_ORIGIN: api,
  });
  const url = origin + "/api/v1/auth/me?q=a";
  const realFetch = globalThis.fetch;
  t.after(() => { globalThis.fetch = realFetch; });
  let calls = 0;
  globalThis.fetch = async (input, init) => {
    calls++;
    assert.equal(input, api + "/api/v1/auth/me?q=a");
    const h = new Headers(init?.headers);
    assert.ok(h.get("x-north-preview") === key && h.get("authorization") === "Bearer " + token);
    assert.ok(!h.has("cookie") && !h.has("x-forwarded-for"));
    assert.equal(init?.redirect, "error");
    return Response.json({}, { headers: { "x-north-preview": key, "set-cookie": "ignored" } });
  };
  assert.equal((await GET(new Request(url))).status, 404);
  process.env.VERCEL_ENV = "preview";
  assert.equal((await POST(new Request(url, { method: "POST" }))).status, 403);
  assert.equal((await GET(new Request(url, { headers: { origin: "https://foreign.invalid" } }))).status, 403);
  const res = await GET(new Request(url, { headers: { authorization: "ignored", cookie: "ignored=1; __Host-north_session=" + token, "x-north-preview": "ignored" } }));
  assert.equal(res.status, 200);
  assert.ok(!res.headers.has("x-north-preview") && !res.headers.has("set-cookie"));
  process.env.NORTH_API_ORIGIN = "https://foreign.invalid";
  assert.equal((await GET(new Request(url))).status, 404);
  assert.equal(calls, 1);
});

test("preview keeps login tokens server-side and expires the cookie on logout", async (t) => {
  const origin = "https://clientacquisitionplatform-dev-example.vercel.app";
  const api = "https://north-dev-api.onrender.com";
  const token = crypto.randomUUID();
  Object.assign(process.env, {
    VERCEL_ENV: "preview", NORTH_PREVIEW_ORIGIN: origin, NORTH_API_ORIGIN: api,
    NORTH_PROXY_KEY: crypto.randomUUID() + crypto.randomUUID(),
  });
  const realFetch = globalThis.fetch;
  t.after(() => { globalThis.fetch = realFetch; });
  globalThis.fetch = async (url) => String(url).endsWith("/login")
    ? Response.json({ data: { user: { id: "synthetic" }, token: { access_token: token } } })
    : Response.json({});
  const post = (path: string) => POST(new Request(origin + "/api/v1/auth/" + path, { method: "POST", headers: { origin } }));
  const res = await post("login");
  const cookie = res.headers.get("set-cookie") || "";
  assert.ok(cookie.startsWith("__Host-north_session=" + token + ";"));
  assert.ok(cookie.includes("Secure; HttpOnly; SameSite=Strict; Max-Age=1800"));
  assert.deepEqual(await res.json(), { data: { user: { id: "synthetic" } } });
  assert.equal((await post("%6cogin")).status, 404);
  assert.ok((await post("logout")).headers.get("set-cookie")?.includes("Max-Age=0"));
});
