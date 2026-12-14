"""FastAPI app. See docs/SPEC.md section 8."""

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import evals, incidents, sms, visits
from app.config import get_settings

app = FastAPI(
    title="ShiftFill",
    version="0.1.0",
    description="AI agent that fills home-care shifts when a caregiver calls off.",
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in get_settings().cors_origins.split(",") if o.strip()],
    allow_methods=["*"],
    allow_headers=["*"],
)
for r in (incidents.router, sms.router, visits.router, evals.router):
    app.include_router(r)


@app.get("/health")
async def health() -> dict[str, str]:
    s = get_settings()
    return {"status": "ok", "llm_provider": s.llm_provider, "sms_mode": s.sms_mode}
