import { test } from "node:test";
import assert from "node:assert/strict";
import { registerHooks } from "node:module";

process.env.NEXT_PUBLIC_API_URL = "https://backend.example.com/api/v1/";
registerHooks({
  resolve: (id, ctx, next) => next(id === "./client" ? "./client.ts" : id, ctx),
});
const { aiModelFactoryApi } = await import("../aiModelFactory.ts");
const { autonomousEngineeringOsApi } = await import("../autonomousEngineeringOs.ts");
const { customerExperienceApi } = await import("../customerExperience.ts");
const { revenueGrowthApi } = await import("../revenueGrowth.ts");
const { api } = await import("../client.ts");

test("all four overview requests use the configured API and bearer header", async (t) => {
  const calls: string[] = [];
  const original = globalThis.fetch;
  const token = crypto.randomUUID();
  (globalThis as any).window = { location: { hostname: "preview.example.com" } };
  (globalThis as any).localStorage = { getItem: () => token };
  t.after(() => {
    globalThis.fetch = original;
    delete (globalThis as any).window;
    delete (globalThis as any).localStorage;
  });
  globalThis.fetch = async (url, init) => {
    assert.ok(new Headers(init?.headers).get("authorization") === "Bearer " + token);
    calls.push(String(url));
    return Response.json({ ok: true });
  };
  for (const [name, load] of [
    ["ai-factory", aiModelFactoryApi.getOverview],
    ["engineering-factory", autonomousEngineeringOsApi.getOverview],
    ["customer-experience", customerExperienceApi.getOverview],
    ["revenue", revenueGrowthApi.getOverview],
  ] as const) {
    await load();
    assert.equal(calls.pop()?.split("?")[0], "https://backend.example.com/api/v1/" + name + "/overview");
  }
  globalThis.fetch = async (url) => { calls.push(String(url)); throw new Error("offline"); };
  await assert.rejects(api.post("/auth/login", {}));
  assert.deepEqual(calls, ["https://backend.example.com/api/v1/auth/login"]);
});

test("unavailable copilots reject with an explicit AI error", async (t) => {
  const original = globalThis.fetch;
  t.after(() => { globalThis.fetch = original; });
  globalThis.fetch = async () => new Response(null, { status: 503 });
  for (const query of [
    aiModelFactoryApi.queryCopilot, autonomousEngineeringOsApi.queryCopilot,
    customerExperienceApi.askCopilot, revenueGrowthApi.askCopilot,
  ]) {
    await assert.rejects(query("Synthetic test"), /AI is unavailable/);
  }
});
