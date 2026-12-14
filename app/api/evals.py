from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException

router = APIRouter(tags=["evals"])
REPORTS = Path(__file__).resolve().parents[2] / "evals" / "reports"


@router.get("/evals/latest")
async def latest() -> dict[str, Any]:
    files = sorted(REPORTS.glob("*.json"))
    if not files:
        raise HTTPException(404, "no eval report yet: run `python -m evals.run`")
    data = json.loads(files[-1].read_text())
    md = files[-1].with_suffix(".md")
    return {
        "file": files[-1].name,
        "report": data,
        "markdown": md.read_text() if md.exists() else None,
    }
