// Typed client for the ShiftFill FastAPI backend.

export const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export type IncidentStatus =
  | "RECEIVED" | "NEEDS_CONFIRMATION" | "SEARCHING" | "AWAITING_APPROVAL"
  | "OFFERING" | "FILLED" | "ESCALATED" | "EXHAUSTED";

export interface Visit {
  id: number;
  client_id: number;
  client_name: string | null;
  caregiver_id: number | null;
  caregiver_name: string | null;
  start_at: string;
  end_at: string;
  status: string;
  clock_in_at: string | null;
}

export interface Offer {
  id: number;
  caregiver_id: number;
  caregiver_name: string | null;
  caregiver_phone: string | null;
  rank: number;
  batch: number;
  score: number;
  score_breakdown_json: Record<string, number>;
  draft_text: string;
  status: string;
  counter_time: string | null;
  reply_summary: string | null;
  needs_review: boolean;
  sent_at: string | null;
  expires_at: string | null;
}

export interface AgentEvent {
  id: number;
  step: string;
  input_json: unknown;
  output_json: unknown;
  model: string | null;
  provider: string | null;
  tokens_in: number;
  tokens_out: number;
  latency_ms: number;
  est_cost_usd: number;
  created_at: string;
}

export interface CandidateVisit {
  visit_id: number;
  client_name: string;
  caregiver_name: string | null;
  start: string;
  end: string;
}

export interface Incident {
  id: number;
  type: "CALL_OFF" | "NO_SHOW";
  source: string;
  raw_message: string;
  from_phone: string | null;
  visit_id: number | null;
  caregiver_id: number | null;
  parsed_json: {
    reason?: string;
    confidence?: number;
    is_call_off?: boolean;
    review_reasons?: string[];
    candidates?: CandidateVisit[];
    error?: string;
  } | null;
  confidence: number | null;
  status: IncidentStatus;
  escalation_reason: string | null;
  current_batch: number;
  created_at: string;
  needs_attention: boolean;
}

export interface IncidentDetail extends Incident {
  visit: Visit | null;
  offers: Offer[];
  events: AgentEvent[];
  tokens_total: number;
  llm_calls: number;
}

export interface Message {
  id: number;
  direction: "IN" | "OUT";
  phone: string;
  body: string;
  offer_id: number | null;
  created_at: string;
}

export interface Caregiver {
  id: number;
  name: string;
  phone: string;
  skills: string[];
  language: string[];
  active: boolean;
}

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_URL}${path}`, {
    ...init,
    headers: { "content-type": "application/json", ...(init?.headers ?? {}) },
    cache: "no-store",
  });
  if (!res.ok) {
    let detail = res.statusText;
    try {
      detail = (await res.json()).detail ?? detail;
    } catch {}
    throw new Error(`${res.status}: ${typeof detail === "string" ? detail : JSON.stringify(detail)}`);
  }
  return res.json() as Promise<T>;
}

export const api = {
  health: () => req<{ status: string; llm_provider: string; sms_mode: string }>("/health"),
  incidents: (status?: string) =>
    req<Incident[]>(`/incidents${status ? `?status=${status}` : ""}`),
  incident: (id: number | string) => req<IncidentDetail>(`/incidents/${id}`),
  createIncident: (text: string) =>
    req<IncidentDetail>("/incidents", { method: "POST", body: JSON.stringify({ text }) }),
  confirm: (id: number, visit_id: number) =>
    req<IncidentDetail>(`/incidents/${id}/confirm`, { method: "POST", body: JSON.stringify({ visit_id }) }),
  approve: (id: number, edits: Record<number, string>, offer_ids?: number[]) =>
    req<IncidentDetail>(`/incidents/${id}/approve-batch`, {
      method: "POST",
      body: JSON.stringify({ edits, offer_ids }),
    }),
  resolveCounter: (offerId: number, accept: boolean) =>
    req<{ outcome: string }>(`/offers/${offerId}/resolve-counter`, {
      method: "POST",
      body: JSON.stringify({ accept }),
    }),
  mockReply: (phone: string, body: string) =>
    req<Record<string, unknown>>("/dev/mock-reply", { method: "POST", body: JSON.stringify({ phone, body }) }),
  runMonitor: () => req<{ incident_ids: number[] }>("/dev/run-monitor", { method: "POST" }),
  expireNow: (id: number) => req<{ expired: number[] }>(`/dev/expire-offers/${id}`, { method: "POST" }),
  messages: (phone?: string) => req<Message[]>(`/messages${phone ? `?phone=${encodeURIComponent(phone)}` : ""}`),
  caregivers: () => req<Caregiver[]>("/caregivers"),
  visits: (date?: string) => req<Visit[]>(`/visits${date ? `?date=${date}` : ""}`),
  evals: () =>
    req<{ file: string; report: EvalReport; markdown: string | null }>("/evals/latest"),
};

export interface EvalReport {
  meta: { date: string; provider: string; models: Record<string, string>; dry_run: boolean };
  parser?: {
    n: number;
    accuracy_clear: number | null;
    correct_escalation_rate: number | null;
    false_confidence_rate: number | null;
    escalation_rate_on_clear: number | null;
    avg_tokens: number | null;
    avg_latency_ms: number | null;
  };
  replies?: {
    n: number;
    accuracy: number | null;
    false_accept_rate: number | null;
    confusion: Record<string, Record<string, number>>;
  };
  drafts?: { n: number; first_try_pass_rate: number | null; fallback_rate: number | null };
  tokens_per_incident?: { estimate: number; batch: number };
}
