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
  assert.equal((await GET(new Request(url))).status, 503);
  process.env.VERCEL_ENV = "preview";
  assert.equal((await POST(new Request(url, { method: "POST" }))).status, 403);
  assert.equal((await GET(new Request(url, { headers: { origin: "https://foreign.invalid" } }))).status, 403);
  const res = await GET(new Request(url, { headers: { authorization: "ignored", cookie: "ignored=1; __Host-north_session=" + token, "x-north-preview": "ignored" } }));
  assert.equal(res.status, 200);
  assert.ok(!res.headers.has("x-north-preview") && !res.headers.has("set-cookie"));
  process.env.NORTH_API_ORIGIN = "https://foreign.invalid";
  assert.equal((await GET(new Request(url))).status, 503);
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

const configured = () => ({
  VERCEL_ENV: "preview",
  NORTH_PREVIEW_ORIGIN: "https://clientacquisitionplatform-dev-example.vercel.app",
  NORTH_API_ORIGIN: "https://north-dev-api.onrender.com",
  NORTH_PROXY_KEY: crypto.randomUUID() + crypto.randomUUID(),
});
const signIn = (origin: string) => POST(new Request(origin + "/api/v1/auth/login",
  { method: "POST", headers: { origin, "content-type": "application/json" }, body: "{}" }));

test("an unconfigured deployment says so instead of answering 404", async (t) => {
  const realFetch = globalThis.fetch, warn = console.warn;
  const warnings: string[] = [];
  t.after(() => { globalThis.fetch = realFetch; console.warn = warn; });
  globalThis.fetch = async () => { throw new Error("must not be called"); };
  console.warn = (...args: unknown[]) => { warnings.push(args.join(" ")); };
  for (const name of Object.keys(configured())) delete process.env[name];
  const res = await signIn("http://localhost:3000");
  assert.equal(res.status, 503);
  assert.deepEqual(await res.json(), { error: { code: "BACKEND_NOT_CONFIGURED",
    message: "Sign-in is unavailable: no backend is configured for this deployment." } });
  const env = { ...configured(), NORTH_API_ORIGIN: "https://foreign.invalid" };
  Object.assign(process.env, env);
  assert.equal((await signIn(env.NORTH_PREVIEW_ORIGIN)).status, 503);
  // The server log names what is wrong and never prints a value.
  assert.match(warnings.at(-1)!, /NORTH_API_ORIGIN/);
  for (const value of [env.NORTH_PROXY_KEY, env.NORTH_API_ORIGIN]) assert.ok(!warnings.join().includes(value));
});

test("an unreachable or wrong backend is reported as such, never as 404", async (t) => {
  const env = configured();
  Object.assign(process.env, env);
  const realFetch = globalThis.fetch;
  t.after(() => { globalThis.fetch = realFetch; });
  const cases: Array<[() => Promise<Response>, string]> = [
    [async () => { throw new TypeError("fetch failed"); }, "BACKEND_UNAVAILABLE"],
    [async () => new Response("Not Found", { status: 404, headers: { "content-type": "text/plain" } }), "BACKEND_INVALID_RESPONSE"],
    [async () => new Response("<html>", { status: 200, headers: { "content-type": "text/html" } }), "BACKEND_INVALID_RESPONSE"],
    [async () => Response.json({ data: {} }), "BACKEND_INVALID_RESPONSE"],
    [async () => Response.json({ error: { message: "Resource not found" } }, { status: 404 }), "BACKEND_INVALID_RESPONSE"],
  ];
  for (const [upstream, code] of cases) {
    globalThis.fetch = upstream;
    const res = await signIn(env.NORTH_PREVIEW_ORIGIN);
    assert.equal(res.status, 502);
    assert.equal((await res.json()).error.code, code);
    assert.ok(!res.headers.has("set-cookie"));
  }
  globalThis.fetch = async () => Response.json({ error: { message: "Invalid sign-in details" } }, { status: 401 });
  const refused = await signIn(env.NORTH_PREVIEW_ORIGIN);
  assert.equal(refused.status, 401);
  assert.equal((await refused.json()).error.message, "Invalid sign-in details");
});
