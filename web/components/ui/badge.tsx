import * as React from "react";
import { cn } from "@/lib/utils";

const TONES: Record<string, string> = {
  // incidents
  RECEIVED: "bg-slate-100 text-slate-700",
  NEEDS_CONFIRMATION: "bg-amber-100 text-amber-800",
  SEARCHING: "bg-sky-100 text-sky-800",
  AWAITING_APPROVAL: "bg-violet-100 text-violet-800",
  OFFERING: "bg-blue-100 text-blue-800",
  FILLED: "bg-emerald-100 text-emerald-800",
  ESCALATED: "bg-rose-100 text-rose-800",
  EXHAUSTED: "bg-rose-100 text-rose-800",
  // offers
  DRAFT: "bg-slate-100 text-slate-700",
  APPROVED: "bg-violet-100 text-violet-800",
  SENT: "bg-blue-100 text-blue-800",
  ACCEPTED: "bg-emerald-100 text-emerald-800",
  DECLINED: "bg-slate-200 text-slate-600",
  COUNTERED: "bg-amber-100 text-amber-800",
  EXPIRED: "bg-slate-200 text-slate-500",
  SUPERSEDED: "bg-slate-100 text-slate-400",
  // visits
  SCHEDULED: "bg-slate-100 text-slate-700",
  OPEN: "bg-rose-100 text-rose-800",
  IN_PROGRESS: "bg-sky-100 text-sky-800",
  DONE: "bg-slate-100 text-slate-500",
  CANCELLED: "bg-slate-100 text-slate-400",
};

export function Badge({ className, tone, children, ...p }: React.HTMLAttributes<HTMLSpanElement> & { tone?: string }) {
  const key = tone ?? (typeof children === "string" ? children : "");
  return (
    <span
      className={cn(
        "inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium",
        TONES[key] ?? "bg-slate-100 text-slate-700",
        className,
      )}
      {...p}
    >
      {typeof children === "string" ? children.replaceAll("_", " ") : children}
    </span>
  );
}
