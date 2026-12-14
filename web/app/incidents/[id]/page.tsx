import { Suspense } from "react";
import { IncidentView } from "@/components/incident-view";

export default function IncidentPage() {
  return (
    <Suspense fallback={<p className="text-sm text-slate-400">Loading…</p>}>
      <IncidentView />
    </Suspense>
  );
}
