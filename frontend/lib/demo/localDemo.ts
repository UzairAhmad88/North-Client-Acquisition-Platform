// Local demo mode: look around the UI without signing in, on your own machine only.
//
// It needs all three: a development build (`next dev`; `next build` fixes NODE_ENV to "production"), a
// loopback hostname, and no saved sign-in. There is deliberately no environment variable or stored
// switch that could turn it on elsewhere. It changes nothing on the server and holds no token: in demo
// mode data requests are answered here, in the browser, and never reach a backend.

export const BLOCKED_EVENT = "north-demo-blocked";

export const DEMO_USER = {
  id: "local-demo",
  email: "demo@example.invalid",
  full_name: "Demo User (synthetic)",
  is_active: true,
  is_verified: false,
  role: "VIEWER",
  created_at: "2000-01-01T00:00:00Z",
};

const LOOPBACK = new Set(["localhost", "127.0.0.1", "[::1]"]);
const WHEN = "2000-01-01T00:00:00Z";

function action(id: string) {
  return {
    lead_id: id,
    lead_title: `Example opportunity ${id} (synthetic)`,
    business_id: "demo-business-1",
    business_name: "Example Business One (synthetic)",
    next_action: "Example follow-up (synthetic)",
    next_action_at: WHEN,
    priority: "HIGH",
  };
}

function business(id: string, name: string) {
  return { id, name: `${name} (synthetic)`, industry: "Example", city: "Example City", status: "ACTIVE",
    data_quality_score: 50, updated_at: WHEN };
}

const DASHBOARD_SUMMARY = {
  businesses: { active_count: 2, total_count: 3 },
  leads: { open_count: 2, qualified_count: 1, high_priority_count: 1, total_count: 3 },
  pipeline: { counts: { NEW: 1, RESEARCHING: 1, QUALIFIED: 1, CONTACTED: 0, PROPOSAL: 0, WON: 0 } },
  attention: { high_priority_leads_count: 1, overdue_actions_count: 1, incomplete_data_businesses_count: 1 },
  overdue_actions: [action("demo-lead-1")],
  upcoming_actions: [action("demo-lead-2")],
  recent_leads: [1, 2, 3].map((n) => ({
    id: `demo-lead-${n}`,
    title: `Example opportunity ${n} (synthetic)`,
    business_id: "demo-business-1",
    business_name: "Example Business One (synthetic)",
    status: "NEW",
    priority: "MEDIUM",
    qualification_status: "UNQUALIFIED",
    updated_at: WHEN,
  })),
  recent_businesses: [
    business("demo-business-1", "Example Business One"),
    business("demo-business-2", "Example Business Two"),
  ],
  services: { active_services_count: 1, featured_services_count: 0, total_services_count: 1,
    category_counts: { "Example category (synthetic)": 1 } },
};

export function demoActive(win: Window): boolean {
  if (process.env.NODE_ENV !== "development") return false;
  return LOOPBACK.has(win.location.hostname) && !win.localStorage.getItem("uzaii_token");
}

/** Wrap the page's fetch once. Every API client in this app goes through it. */
export function installDemoFetch(win: Window): void {
  const marked = win as Window & { __northDemoFetch?: boolean };
  if (marked.__northDemoFetch) return;
  marked.__northDemoFetch = true;
  const real = win.fetch.bind(win);

  win.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    // The login page keeps working against a real local backend.
    if (!demoActive(win) || win.location.pathname === "/login") return real(input, init);
    const request = typeof input === "string" || input instanceof URL ? null : input;
    const url = new URL(request ? request.url : String(input), win.location.href);
    if (url.origin === win.location.origin && !url.pathname.startsWith("/api/")) return real(input, init);

    const method = (init?.method ?? request?.method ?? "GET").toUpperCase();
    if (method === "GET" && url.pathname === "/api/v1/dashboard/summary") {
      return Response.json({ data: DASHBOARD_SUMMARY });
    }
    win.dispatchEvent(new CustomEvent(BLOCKED_EVENT, { detail: url.pathname }));
    return Response.json(
      { error: { code: "DEMO_UNAVAILABLE", message: "Unavailable in local demo mode: no data is loaded." } },
      { status: 503 },
    );
  };
}
