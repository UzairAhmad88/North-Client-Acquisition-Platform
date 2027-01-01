"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { BLOCKED_EVENT } from "@/lib/demo/localDemo";

export function LocalDemoBanner() {
  const pathname = usePathname();
  const [blocked, setBlocked] = useState<{ page: string; paths: string[] }>({ page: "", paths: [] });

  useEffect(() => {
    const record = (event: Event) => {
      const path = (event as CustomEvent<string>).detail;
      const page = window.location.pathname;
      setBlocked((seen) => {
        const paths = seen.page === page ? seen.paths : [];
        return { page, paths: paths.includes(path) ? paths : [...paths, path] };
      });
    };
    window.addEventListener(BLOCKED_EVENT, record);
    return () => window.removeEventListener(BLOCKED_EVENT, record);
  }, []);

  const unavailable = blocked.page === pathname ? blocked.paths : [];

  return (
    <div
      role="status"
      className="fixed bottom-0 inset-x-0 z-[100] bg-amber-100 border-t-2 border-amber-500 text-amber-950 text-xs px-4 py-2 font-medium"
    >
      <strong>LOCAL DEMO MODE</strong> — synthetic user, not signed in. Nothing here is real: figures and
      statuses on these pages are synthetic or built-in placeholders.{" "}
      <Link href="/login" className="underline font-bold">Sign in</Link>
      {unavailable.length > 0 && (
        <div className="mt-1 font-bold text-rose-800">
          Unavailable on this page: {unavailable.length} data request{unavailable.length > 1 ? "s" : ""} not
          sent ({unavailable.slice(0, 4).join(", ")}
          {unavailable.length > 4 ? ", …" : ""})
        </div>
      )}
    </div>
  );
}
