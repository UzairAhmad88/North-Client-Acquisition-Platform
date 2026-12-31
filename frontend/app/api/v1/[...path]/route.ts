// The preview branch uses a protected Vercel deployment and a single pinned upstream.
// Browser requests never receive the service credential, even on redirects or errors.
const MAX_BYTES = 2 * 1024 * 1024;
const SESSION = "__Host-north_session";

function sessionCookie(token = "") {
  return SESSION + "=" + token + "; Path=/; Secure; HttpOnly; SameSite=Strict; Max-Age=" + (token ? 1800 : 0);
}

function refuse(status: number) {
  return Response.json({ error: { message: "Preview request unavailable." } },
    { status, headers: { "cache-control": "no-store" } });
}

function decodeURIPath(path: string) {
  try { return decodeURIComponent(path); } catch { return "/api/v1/auth"; }
}

async function forward(request: Request) {
  const origin = process.env.NORTH_PREVIEW_ORIGIN || "";
  const upstream = process.env.NORTH_API_ORIGIN || "";
  const key = process.env.NORTH_PROXY_KEY || "";
  const url = new URL(request.url);
  if (process.env.VERCEL_ENV !== "preview" ||
      !/^https:\/\/clientacquisitionplatform-[a-z0-9-]+[.]vercel[.]app$/.test(origin) ||
      !/^https:\/\/north-dev-api(?:-[a-z0-9]+)?[.]onrender[.]com$/.test(upstream) ||
      !/^[A-Za-z0-9_-]{43,}$/.test(key) || url.origin !== origin ||
      !url.pathname.startsWith("/api/v1/") || /%2f|%5c|%25/i.test(url.pathname) ||
      (url.pathname.includes("%") && decodeURIPath(url.pathname).startsWith("/api/v1/auth"))) {
    return refuse(404);
  }
  const source = request.headers.get("origin");
  const readOnly = ["GET", "HEAD"].includes(request.method);
  if ((source !== null || !readOnly) && source !== origin) return refuse(403);

  const headers = new Headers({ "x-north-preview": key, origin });
  const login = url.pathname === "/api/v1/auth/login";
  const logout = url.pathname === "/api/v1/auth/logout";
  const cookie = request.headers.get("cookie")?.split(";").map(c => c.trim())
    .find(c => c.startsWith(SESSION + "="))?.slice(SESSION.length + 1);
  if (cookie && !login && /^[A-Za-z0-9._-]+$/.test(cookie)) {
    headers.set("authorization", "Bearer " + cookie);
  }
  for (const name of ["content-type", "x-tenant-id"]) {
    const value = request.headers.get(name);
    if (value) headers.set(name, value);
  }
  if (Number(request.headers.get("content-length")) > MAX_BYTES) return refuse(413);
  try {
    const body = readOnly ? undefined : await request.arrayBuffer();
    if (body && body.byteLength > MAX_BYTES) return refuse(413);
    const result = await fetch(upstream + url.pathname + url.search, {
      method: request.method, headers, body,
      redirect: "error", cache: "no-store", signal: AbortSignal.timeout(55000),
    });
    const responseHeaders = new Headers({ "cache-control": "private, no-store", "x-content-type-options": "nosniff" });
    for (const name of ["content-type", "content-disposition", "retry-after", "x-request-id"]) {
      const value = result.headers.get(name);
      if (value) responseHeaders.set(name, value);
    }
    if (login && result.ok) {
      const data = (await result.json())?.data;
      const token = data?.token?.access_token;
      if (!data?.user || typeof token !== "string" || !/^[A-Za-z0-9._-]+$/.test(token)) return refuse(502);
      responseHeaders.set("set-cookie", sessionCookie(token));
      return Response.json({ data: { user: data.user } }, { headers: responseHeaders });
    }
    if (logout || result.status === 401) responseHeaders.set("set-cookie", sessionCookie());
    return new Response(result.body, { status: result.status, headers: responseHeaders });
  } catch {
    const error = refuse(502);
    if (logout) error.headers.set("set-cookie", sessionCookie());
    return error;
  }
}

export { forward as GET, forward as HEAD, forward as POST, forward as PUT, forward as PATCH, forward as DELETE };
