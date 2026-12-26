// Phase 13.8 — frontend API client tests: missing NEXT_PUBLIC_API_URL behavior.
//
// Run with: node --experimental-strip-types --test lib/api/__tests__/client.missing-config.test.ts
// (no test framework is installed in this frontend yet; this uses Node's
// built-in test runner, which ships with Node >=18 and needs no install).
// Node's test runner isolates each test *file* in its own process, which is
// required here since client.ts reads NEXT_PUBLIC_API_URL once at import
// time into a module-level constant.

import { test } from "node:test";
import assert from "node:assert/strict";

delete process.env.NEXT_PUBLIC_API_URL;

const { getApiBaseUrl } = await import("../client.ts");

test("missing config: SSR (no window) falls back to the documented local-dev default, not a silent prod guess", () => {
  assert.equal(typeof (globalThis as any).window, "undefined");
  assert.equal(getApiBaseUrl(), "http://127.0.0.1:8000/api/v1");
});

test("missing config: browser on localhost resolves to same-origin /api/v1", () => {
  (globalThis as any).window = {
    location: { origin: "http://localhost:3000", hostname: "localhost" },
  };
  try {
    assert.equal(getApiBaseUrl(), "http://localhost:3000/api/v1");
  } finally {
    delete (globalThis as any).window;
  }
});

test("missing config: browser on a real deployed origin never falls back to localhost:8000", () => {
  (globalThis as any).window = {
    location: {
      origin: "https://clientacquisitionplatform.vercel.app",
      hostname: "clientacquisitionplatform.vercel.app",
    },
  };
  try {
    const base = getApiBaseUrl();
    assert.equal(base, "https://clientacquisitionplatform.vercel.app/api/v1");
    assert.doesNotMatch(base, /localhost|127\.0\.0\.1/);
  } finally {
    delete (globalThis as any).window;
  }
});
