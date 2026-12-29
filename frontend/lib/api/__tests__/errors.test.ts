// Run with: node --experimental-strip-types --test lib/api/__tests__/errors.test.ts

import { test } from "node:test";
import assert from "node:assert/strict";
import { describeApiError } from "../errors.ts";

const failure = (status?: number, message = "", code = "") => Object.assign(new Error(message), { status, code });

for (const [status, expected] of [
  [401, /sign in again/],
  [403, /do not have permission/],
  [404, /not found/],
  [409, /conflicts/],
  [422, /not valid/],
  [429, /Too many attempts/],
  [500, /on our side/],
] as const) {
  test(`${status} gets its own message`, () => {
    assert.match(describeApiError(failure(status), "load users"), expected);
    assert.match(describeApiError(failure(status), "load users"), /^Could not load users\. /);
  });
}

test("backend text is never shown, whatever the status", () => {
  const leak = "psycopg.errors.UndefinedFunction at /app/repositories/security.py key=uz_secret";
  for (const status of [400, 401, 403, 404, 409, 422, 500, 502, undefined]) {
    assert.doesNotMatch(describeApiError(failure(status, leak), "load users"), /psycopg|\/app\/|uz_secret/);
  }
});

test("known refusals are explained", () => {
  assert.match(describeApiError(failure(403, "Only the platform owner can create invitations."), "invite the user"), /platform owner can invite/);
  assert.match(describeApiError(failure(422, "User with email 'a@b.c' already exists."), "invite the user"), /already exists/);
});

test("a known message is not trusted on a server error", () => {
  assert.match(describeApiError(failure(500, "Only the platform owner can create invitations."), "x"), /on our side/);
});

test("network failures and odd values are handled", () => {
  assert.match(describeApiError(failure(503, "x", "NETWORK_ERROR"), "load users"), /cannot be reached/);
  for (const odd of [undefined, null, "boom", {}]) assert.match(describeApiError(odd, "load users"), /on our side/);
});
