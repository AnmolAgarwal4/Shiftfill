"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { cn } from "@/lib/utils";

const LINKS = [
  { href: "/", label: "Incidents" },
  { href: "/schedule", label: "Schedule" },
  { href: "/sms", label: "SMS simulator" },
  { href: "/evals", label: "Evals" },
];

export function Nav() {
  const path = usePathname();
  const [health, setHealth] = useState<string>("connecting…");
  useEffect(() => {
    api
      .health()
      .then((h) => setHealth(`LLM: ${h.llm_provider} · SMS: ${h.sms_mode}`))
      .catch(() => setHealth("API offline"));
  }, []);
  return (
    <header className="border-b border-slate-200 bg-white">
      <div className="mx-auto flex max-w-6xl items-center gap-6 px-4 py-3">
        <Link href="/" className="flex items-center gap-2 font-semibold">
          <span className="grid h-7 w-7 place-items-center rounded-md bg-emerald-600 text-sm text-white">SF</span>
          ShiftFill
        </Link>
        <nav className="flex gap-1">
          {LINKS.map((l) => {
            const active = l.href === "/" ? path === "/" || path.startsWith("/incidents") : path.startsWith(l.href);
            return (
              <Link
                key={l.href}
                href={l.href}
                className={cn(
                  "rounded-md px-3 py-1.5 text-sm",
                  active ? "bg-slate-100 font-medium text-slate-900" : "text-slate-600 hover:bg-slate-50",
                )}
              >
                {l.label}
              </Link>
            );
          })}
        </nav>
        <span className={cn("ml-auto text-xs", health === "API offline" ? "text-rose-600" : "text-slate-500")}>
          {health}
        </span>
      </div>
    </header>
  );
}
