import { test } from "node:test";
import assert from "node:assert/strict";
import { demoActive, installDemoFetch, DEMO_USER } from "../../demo/localDemo.ts";

const env = process.env as Record<string, string | undefined>;

function fakeWindow(hostname = "localhost", pathname = "/dashboard", token: string | null = null) {
  const sent: string[] = [];
  const events: string[] = [];
  const win = {
    location: { hostname, pathname, origin: `http://${hostname}:3000`, href: `http://${hostname}:3000${pathname}` },
    localStorage: { getItem: (key: string) => (key === "uzaii_token" ? token : null) },
    fetch: async (input: unknown) => { sent.push(String(input)); return new Response("real"); },
    dispatchEvent: (event: CustomEvent<string>) => { events.push(event.detail); return true; },
  };
  installDemoFetch(win as unknown as Window);
  return { win: win as unknown as Window, sent, events };
}

test("demo mode needs a development build, a loopback host and no saved sign-in", () => {
  env.NODE_ENV = "development";
  assert.equal(demoActive(fakeWindow().win), true);
  assert.equal(demoActive(fakeWindow("127.0.0.1").win), true);
  assert.equal(demoActive(fakeWindow("192.168.1.20").win), false);
  assert.equal(demoActive(fakeWindow("north.vercel.app").win), false);
  assert.equal(demoActive(fakeWindow("localhost.evil.example").win), false);
  assert.equal(demoActive(fakeWindow("localhost", "/dashboard", "saved").win), false);
  for (const mode of ["production", "test", undefined]) {
    env.NODE_ENV = mode;
    assert.equal(demoActive(fakeWindow().win), false, String(mode));
  }
});

test("no data request leaves the browser in demo mode", async () => {
  env.NODE_ENV = "development";
  const { win, sent, events } = fakeWindow();
  for (const url of [
    "/api/v1/leads", "http://127.0.0.1:8000/api/v1/businesses", "http://localhost:3000/api/v1/auth/me",
    "https://north-dev-api.onrender.com/api/v1/leads", "https://elsewhere.example/anything",
  ]) {
    const reply = await win.fetch(url);
    assert.equal(reply.status, 503, url);
    assert.equal((await reply.json()).error.code, "DEMO_UNAVAILABLE");
  }
  const write = await win.fetch("/api/v1/dashboard/summary", { method: "POST" });
  assert.equal(write.status, 503, "a write must never look successful");
  assert.deepEqual(sent, []);
  assert.ok(events.includes("/api/v1/leads"));
});

test("the dashboard summary is answered with labelled synthetic data", async () => {
  env.NODE_ENV = "development";
  const { win, sent } = fakeWindow();
  const reply = await win.fetch("http://localhost:8000/api/v1/dashboard/summary");
  assert.equal(reply.status, 200);
  const { data } = await reply.json();
  for (const item of [...data.recent_leads, ...data.recent_businesses]) {
    assert.match(item.title ?? item.name, /synthetic/i);
  }
  assert.match(DEMO_USER.full_name, /synthetic/i);
  assert.match(DEMO_USER.email, /@example\.invalid$/);
  assert.deepEqual(sent, []);
});

test("page assets, the login page and signed-in or production use are left alone", async () => {
  env.NODE_ENV = "development";
  const page = fakeWindow();
  await page.win.fetch("/_next/static/chunk.js");
  assert.deepEqual(page.sent, ["/_next/static/chunk.js"]);

  for (const other of [
    fakeWindow("localhost", "/login"),
    fakeWindow("localhost", "/dashboard", "saved"),
    fakeWindow("north.vercel.app"),
  ]) {
    await other.win.fetch("/api/v1/auth/login", { method: "POST" });
    assert.deepEqual(other.sent, ["/api/v1/auth/login"]);
  }

  env.NODE_ENV = "production";
  const live = fakeWindow();
  await live.win.fetch("/api/v1/leads");
  assert.deepEqual(live.sent, ["/api/v1/leads"]);
});
