from __future__ import annotations

from app.agent.orchestrator import Deps
from app.api.schemas import VisitOut
from app.deps import get_deps
from app.models import Visit


def get_wf_deps() -> Deps:
    return get_deps()


def visit_out(v: Visit) -> VisitOut:
    o = VisitOut.model_validate(v)
    o.client_name = v.client.name
    o.caregiver_name = v.caregiver.name if v.caregiver else None
    return o
