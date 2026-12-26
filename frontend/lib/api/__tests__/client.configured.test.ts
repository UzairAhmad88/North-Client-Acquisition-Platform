// Phase 13.8 — frontend API client tests: configured NEXT_PUBLIC_API_URL,
// authFetch auth-header injection, and error passthrough.
//
// Run with: node --experimental-strip-types --test lib/api/__tests__/client.configured.test.ts
// No real network call is made: global fetch is replaced with an in-memory
// stub for every test in this file.

import { test } from "node:test";
import assert from "node:assert/strict";

// Trailing slash included on purpose -- proves getApiBaseUrl() strips it.
process.env.NEXT_PUBLIC_API_URL = "https://backend.example-render-host.com/api/v1/";

const { getApiBaseUrl, authFetch } = await import("../client.ts");

test("production URL behavior: explicit NEXT_PUBLIC_API_URL wins on a real deployed origin, trailing slash stripped", () => {
  (globalThis as any).window = {
    location: { origin: "https://clientacquisitionplatform.vercel.app", hostname: "clientacquisitionplatform.vercel.app" },
  };
  try {
    assert.equal(getApiBaseUrl(), "https://backend.example-render-host.com/api/v1");
  } finally {
    delete (globalThis as any).window;
  }
});

function withFetchStub(impl: (input: any, init: any) => Promise<any>, run: () => Promise<void>) {
  const realFetch = globalThis.fetch;
  (globalThis as any).fetch = impl;
  return run().finally(() => {
    (globalThis as any).fetch = realFetch;
  });
}

function withBrowserGlobals(token: string | null, run: () => Promise<void>) {
  (globalThis as any).window = { location: { origin: "https://clientacquisitionplatform.vercel.app", hostname: "clientacquisitionplatform.vercel.app" } };
  (globalThis as any).localStorage = {
    getItem: (key: string) => (key === "uzaii_token" ? token : null),
  };
  return run().finally(() => {
    delete (globalThis as any).window;
    delete (globalThis as any).localStorage;
  });
}

test("authentication header inclusion: a stored token is sent as Authorization: Bearer <token>", async () => {
  let capturedInit: any = null;
  await withBrowserGlobals("abc123token", () =>
    withFetchStub(
      async (_input, init) => {
        capturedInit = init;
        return new Response(JSON.stringify({ ok: true }), { status: 200 });
      },
      async () => {
        await authFetch("https://backend.example-render-host.com/api/v1/outreach/drafts");
      }
    )
  );
  assert.ok(capturedInit, "fetch should have been called");
  assert.equal(capturedInit.headers["Authorization"], "Bearer abc123token");
  assert.equal(capturedInit.headers["Content-Type"], "application/json");
});

test("authentication header inclusion: no stored token means no Authorization header is sent", async () => {
  let capturedInit: any = null;
  await withBrowserGlobals(null, () =>
    withFetchStub(
      async (_input, init) => {
        capturedInit = init;
        return new Response("{}", { status: 200 });
      },
      async () => {
        await authFetch("https://backend.example-render-host.com/api/v1/outreach/drafts");
      }
    )
  );
  assert.ok(capturedInit);
  assert.equal("Authorization" in capturedInit.headers, false);
});

test("error handling: a non-ok response is returned unchanged, not swallowed or thrown", async () => {
  await withBrowserGlobals(null, () =>
    withFetchStub(
      async () => new Response(JSON.stringify({ error: "nope" }), { status: 404 }),
      async () => {
        const res = await authFetch("https://backend.example-render-host.com/api/v1/missing");
        assert.equal(res.ok, false);
        assert.equal(res.status, 404);
      }
    )
  );
});

test("error handling: a network-level rejection from fetch propagates to the caller", async () => {
  await withBrowserGlobals(null, () =>
    withFetchStub(
      async () => {
        throw new Error("network down");
      },
      async () => {
        await assert.rejects(
          () => authFetch("https://backend.example-render-host.com/api/v1/missing"),
          /network down/
        );
      }
    )
  );
});
