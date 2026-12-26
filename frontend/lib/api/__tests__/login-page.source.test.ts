// Source-level guards for the public login experience (no React test framework is installed).
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, resolve } from "node:path";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "../../..");
const read = (p: string) => readFileSync(resolve(root, p), "utf8");
const login = read("app/(auth)/login/page.tsx");
const loginNoPlaceholders = login.replace(/placeholder="[^"]*"/g, "");
const home = read("app/page.tsx");

test("login page embeds no demo credentials or autofill", () => {
  assert.doesNotMatch(login, /fillDemoCredentials|Fill Demo|setPassword\(\s*["'`]/);
  assert.doesNotMatch(login, /setEmail\(\s*["'`][^"'`]+@/);
  assert.doesNotMatch(loginNoPlaceholders, /[\w.+-]+@[\w-]+\.[\w.]+/, "no hardcoded email literal");
});

test("landing page does not log in with embedded credentials", () => {
  assert.doesNotMatch(home, /login\(\s*["'`]/);
  assert.doesNotMatch(home, /[\w.+-]+@[\w-]+\.[\w.]+/, "no hardcoded email literal");
});

test("ordinary login flow is preserved", () => {
  assert.match(login, /Please enter both email and password\./);
  assert.match(login, /await login\(email, password\)/);
  assert.match(login, /router\.push\("\/dashboard"\)/);
  assert.match(login, /setError\(msg\)/);
  assert.match(login, /type="password"|showPassword \? "text" : "password"/);
});
