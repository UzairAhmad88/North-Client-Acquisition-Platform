// Driven by scripts/check_north_preview.py --with-proxy. Only loopback traffic is allowed.
import assert from "node:assert/strict";
import { GET, POST } from "../../frontend/app/api/v1/[...path]/route.ts";

let buffer = "";
for await (const chunk of process.stdin) buffer += chunk;
const { port, origin, key, login } = JSON.parse(buffer);
const upstream = "https://north-dev-api.onrender.com";
Object.assign(process.env, {
  VERCEL_ENV: "preview", NORTH_PREVIEW_ORIGIN: origin, NORTH_API_ORIGIN: upstream,
  NORTH_PROXY_KEY: key,
});

const localFetch = globalThis.fetch;
globalThis.fetch = (url, options) => {
  const parsed = new URL(url);
  assert.equal(parsed.origin, upstream);
  assert.ok(Number.isInteger(port) && port > 0 && port < 65536);
  assert.equal(options.redirect, "error");
  return localFetch("http://127.0.0.1:" + port + parsed.pathname + parsed.search, options);
};

const api = origin + "/api/v1";
const session = await POST(new Request(api + "/auth/login", {
  method: "POST",
  headers: { origin, "content-type": "application/json" },
  body: JSON.stringify(login),
}));
assert.equal(session.status, 200);
const data = (await session.json()).data;
assert.ok(data.user && !data.token);
const cookie = session.headers.get("set-cookie").split(";")[0];
assert.ok(cookie.startsWith("__Host-north_session="));
const headers = { cookie, origin };
for (const path of ["auth/me", "ai-factory/overview", "engineering-factory/overview",
  "customer-experience/overview", "revenue/overview"]) {
  const result = await GET(new Request(api + "/" + path, { headers }));
  assert.equal(result.status, 200, path);
  await result.arrayBuffer();
}
const logout = await POST(new Request(api + "/auth/logout", { method: "POST", headers }));
assert.equal(logout.status, 200);
assert.ok(logout.headers.get("set-cookie").includes("Max-Age=0"));
const stale = await GET(new Request(api + "/auth/me", { headers }));
assert.equal(stale.status, 401);
