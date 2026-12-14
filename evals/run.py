"""Eval runner. See docs/SPEC.md section 10.

    python -m evals.run                    # all three suites, provider from .env
    python -m evals.run --only parser --limit 10
    python -m evals.run --dry-run          # plumbing check with FakeLLM (not a real result)

Uses its own database (EVAL_DATABASE_URL, default .../shiftfill_eval), reseeded with the
fixed week 2026-01-05 every run, so visit ids and the schedule are always identical.
Reports go to evals/reports/YYYY-MM-DD-<model>.{json,md}. Dry runs are never saved there.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import statistics
import time
from collections import Counter, defaultdict
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.agent.classifier import Intent, classify_reply
from app.agent.drafter import draft_offer
from app.agent.events import MemorySink
from app.agent.fake import FakeLLM
from app.agent.fake import text as fake_text
from app.agent.llm_client import LLM, LLMUnavailable, OpenAICompatLLM
from app.agent.orchestrator import draft_input
from app.agent.parser import ParserFailed, parse_calloff
from app.agent.parser_tools import DbParserTools
from app.config import get_settings
from app.models import Caregiver, Client, Visit
from scripts.seed import seed

ROOT = Path(__file__).parent
DATA = ROOT / "data"
REPORTS = ROOT / "reports"
EVAL_WEEK = date(2026, 1, 5)
INTENTS = [i.value for i in Intent]


def load(name: str, limit: int | None) -> list[dict[str, Any]]:
    rows = [json.loads(line) for line in (DATA / name).read_text().splitlines() if line.strip()]
    return rows[:limit] if limit else rows


def eval_db_url() -> str:
    if url := os.environ.get("EVAL_DATABASE_URL"):
        return url
    base = get_settings().database_url
    return re.sub(r"/[^/]+$", "/shiftfill_eval", base)


async def ensure_db(url: str) -> None:
    """Create the eval database and run migrations if needed."""
    admin = create_async_engine(re.sub(r"/[^/]+$", "/postgres", url), isolation_level="AUTOCOMMIT")
    name = url.rsplit("/", 1)[1]
    async with admin.connect() as conn:
        if not await conn.scalar(text("SELECT 1 FROM pg_database WHERE datname=:n"), {"n": name}):
            await conn.execute(text(f'CREATE DATABASE "{name}"'))
    await admin.dispose()
    from alembic import command
    from alembic.config import Config

    os.environ["ALEMBIC_DATABASE_URL"] = url
    await asyncio.to_thread(command.upgrade, Config("alembic.ini"), "head")


async def resolve_visit(session: AsyncSession, exp: dict[str, str], tz: ZoneInfo) -> int:
    start = datetime.strptime(exp["start"], "%Y-%m-%d %H:%M").replace(tzinfo=tz)
    vid = await session.scalar(
        select(Visit.id).join(Client).where(Client.name == exp["client"], Visit.start_at == start)
    )
    if vid is None:
        raise SystemExit(f"dataset error: no visit for {exp}")
    return vid


# ------------------------------------------------------------------ parser


async def eval_parser(session: AsyncSession, llm: LLM, rows: list[dict], tz: str) -> dict:
    s = get_settings()
    zone = ZoneInfo(tz)
    results = []
    for row in rows:
        now = datetime.fromisoformat(row["now"]).replace(tzinfo=zone).astimezone(UTC)
        exp = row["expected"]
        exp_id = await resolve_visit(session, exp, zone) if isinstance(exp, dict) else None
        sink = MemorySink()
        t0 = time.perf_counter()
        r: dict[str, Any] = {
            "id": row["id"],
            "message": row["message"],
            "tags": row["tags"],
            "expected": exp if exp_id is None else exp_id,
        }
        try:
            out = await parse_calloff(
                llm,
                DbParserTools(session, now, tz),
                row["message"],
                now,
                tz,
                from_phone=row.get("from_phone"),
                threshold=s.parser_confidence_threshold,
                sink=sink,
            )
            r.update(
                picked=out.result.visit_id,
                confident=not out.needs_confirmation,
                confidence=out.result.confidence,
                reasons=out.review_reasons,
                corrections=out.corrections,
                llm_calls=out.llm_calls,
            )
        except ParserFailed as e:
            r.update(
                picked=None,
                confident=False,
                reasons=[e.reason],
                parser_failed=True,
                corrections=2,
                llm_calls=len(sink.llm_events),
            )
        except LLMUnavailable as e:
            r.update(
                picked=None,
                confident=False,
                reasons=[f"LLM_UNAVAILABLE {e}"],
                error=True,
                llm_calls=len(sink.llm_events),
            )
        r["tokens"] = sink.tokens()
        r["latency_ms"] = sink.latency_ms() or int((time.perf_counter() - t0) * 1000)

        if exp_id is not None:
            if r["confident"]:
                r["outcome"] = "correct" if r["picked"] == exp_id else "FALSE_CONFIDENT"
            else:
                r["outcome"] = "escalated_clear_case"
        else:
            r["outcome"] = "FALSE_CONFIDENT" if r["confident"] else "correct_escalation"
        results.append(r)
        print(f"  parser {row['id']}: {r['outcome']:<22} {row['message'][:60]}")

    clear = [r for r in results if not isinstance(r["expected"], str)]
    unclear = [r for r in results if isinstance(r["expected"], str)]
    n = len(results)
    by_tag: dict[str, Counter[str]] = defaultdict(Counter)
    for r in results:
        for tag in r["tags"]:
            by_tag[tag][r["outcome"]] += 1
    return {
        "n": n,
        "n_clear": len(clear),
        "n_ambiguous_or_not_calloff": len(unclear),
        "accuracy_clear": _rate(sum(r["outcome"] == "correct" for r in clear), len(clear)),
        "correct_escalation_rate": _rate(
            sum(r["outcome"] == "correct_escalation" for r in unclear), len(unclear)
        ),
        "false_confidence_rate": _rate(sum(r["outcome"] == "FALSE_CONFIDENT" for r in results), n),
        "escalation_rate_on_clear": _rate(
            sum(r["outcome"] == "escalated_clear_case" for r in clear), len(clear)
        ),
        "parser_failed": sum(bool(r.get("parser_failed")) for r in results),
        "llm_errors": sum(bool(r.get("error")) for r in results),
        "cases_needing_correction": sum(r.get("corrections", 0) > 0 for r in results),
        "avg_tokens": _avg([r["tokens"] for r in results]),
        "avg_latency_ms": _avg([r["latency_ms"] for r in results]),
        "avg_llm_calls": _avg([r["llm_calls"] for r in results]),
        "by_tag": {k: dict(v) for k, v in sorted(by_tag.items())},
        "failures": [r for r in results if r["outcome"] not in ("correct", "correct_escalation")],
        "rows": results,
    }


# ------------------------------------------------------------------ replies


async def eval_replies(llm: LLM, rows: list[dict], shortcuts: bool) -> dict:
    results = []
    confusion: dict[str, Counter[str]] = {i: Counter() for i in INTENTS}
    for row in rows:
        sink = MemorySink()
        c = await classify_reply(llm, row["offer"], row["reply"], sink, use_shortcuts=shortcuts)
        confusion[row["expected"]][c.intent.value] += 1
        results.append(
            {
                "id": row["id"],
                "reply": row["reply"],
                "expected": row["expected"],
                "got": c.intent.value,
                "source": c.source,
                "tokens": sink.tokens(),
                "latency_ms": sink.latency_ms(),
            }
        )
        ok = "ok " if c.intent.value == row["expected"] else "XX "
        print(
            f"  reply  {row['id']}: {ok}{row['expected']:>8} -> {c.intent.value:<8} {row['reply']}"
        )
    n = len(results)
    llm_rows = [r for r in results if r["source"] == "llm"]
    return {
        "n": n,
        "accuracy": _rate(sum(r["got"] == r["expected"] for r in results), n),
        "accuracy_llm_only_rows": _rate(
            sum(r["got"] == r["expected"] for r in llm_rows), len(llm_rows)
        ),
        "false_accept_rate": _rate(
            sum(r["got"] == "ACCEPT" and r["expected"] != "ACCEPT" for r in results), n
        ),
        "sources": dict(Counter(r["source"] for r in results)),
        "confusion": {k: dict(v) for k, v in confusion.items()},
        "avg_tokens_llm_rows": _avg([r["tokens"] for r in llm_rows]),
        "avg_latency_ms_llm_rows": _avg([r["latency_ms"] for r in llm_rows]),
        "failures": [r for r in results if r["got"] != r["expected"]],
        "rows": results,
    }


# ------------------------------------------------------------------ drafts


async def eval_drafts(session: AsyncSession, llm: LLM, n: int) -> dict:
    s = get_settings()
    visits = (await session.scalars(select(Visit).order_by(Visit.id).limit(n * 3))).all()
    caregivers = (await session.scalars(select(Caregiver).order_by(Caregiver.id))).all()
    results = []
    for i, v in enumerate(visits[::3][:n]):
        client = await session.get_one(Client, v.client_id)
        cg = caregivers[(i * 7) % len(caregivers)]
        inp = draft_input(v, client, cg, s)
        sink = MemorySink()
        out = await draft_offer(llm, inp, sink)
        first_try = out.attempts == 1 and not out.used_fallback
        results.append(
            {
                "visit_id": v.id,
                "text": out.text,
                "first_try_pass": first_try,
                "fallback": out.used_fallback,
                "attempts": out.attempts,
                "problems_seen": [
                    e["output_json"] for e in sink.events if e["step"] == "draft:rejected"
                ],
                "length": len(out.text),
                "tokens": sink.tokens(),
                "latency_ms": sink.latency_ms(),
            }
        )
        print(f"  draft  visit {v.id}: {'first-try' if first_try else 'retry/fallback'}")
    problems = Counter(p.split(":")[0] for r in results for ps in r["problems_seen"] for p in ps)
    m = len(results)
    return {
        "n": m,
        "first_try_pass_rate": _rate(sum(r["first_try_pass"] for r in results), m),
        "pass_after_retry_rate": _rate(sum(not r["fallback"] for r in results), m),
        "fallback_rate": _rate(sum(r["fallback"] for r in results), m),
        "rule_violations_seen": dict(problems),
        "avg_length": _avg([r["length"] for r in results]),
        "avg_tokens": _avg([r["tokens"] for r in results]),
        "avg_latency_ms": _avg([r["latency_ms"] for r in results]),
        "rows": results,
    }


# ------------------------------------------------------------------ report


def _rate(k: int, n: int) -> float | None:
    return round(k / n, 3) if n else None


def _avg(xs: list[float]) -> float | None:
    return round(statistics.mean(xs), 1) if xs else None


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{x * 100:.1f}%"


def markdown(rep: dict) -> str:
    m = rep["meta"]
    lines = [
        f"# ShiftFill eval report — {m['date']}",
        "",
        f"- Provider: `{m['provider']}`  ",
        f"- Models: parser `{m['models']['parser']}`, classifier `{m['models']['classifier']}`, "
        f"drafter `{m['models']['drafter']}`  ",
        f"- Dataset: {m['datasets']}  ",
        f"- Wall time: {m['wall_s']} s"
        + ("  \n- **DRY RUN (FakeLLM): not a real result**" if m["dry_run"] else ""),
        "",
    ]
    if p := rep.get("parser"):
        lines += [
            "## Call-off parser",
            "",
            "| Metric | Value |",
            "|---|---|",
            f"| Accuracy on clear cases (exact visit, confident) | {_pct(p['accuracy_clear'])} "
            f"({p['n_clear']} cases) |",
            f"| Correct escalation on ambiguous / not-a-call-off | "
            f"{_pct(p['correct_escalation_rate'])} ({p['n_ambiguous_or_not_calloff']} cases) |",
            f"| **False-confidence rate** (wrong visit, confident) | "
            f"**{_pct(p['false_confidence_rate'])}** |",
            f"| Escalated a clear case (safe miss) | {_pct(p['escalation_rate_on_clear'])} |",
            f"| Needed a corrective retry (bad tool args / no tool call) | "
            f"{p['cases_needing_correction']} |",
            f"| Parser gave up (escalated) | {p['parser_failed']} |",
            f"| Avg LLM calls / tokens / latency | {p['avg_llm_calls']} / {p['avg_tokens']} / "
            f"{p['avg_latency_ms']} ms |",
            "",
            "### Outcomes by tag",
            "",
            "| Tag | Outcomes |",
            "|---|---|",
            *[
                f"| {t} | {', '.join(f'{k}: {v}' for k, v in c.items())} |"
                for t, c in p["by_tag"].items()
            ],
            "",
            "### Failures",
            "",
            *(
                [
                    f"- `{f['id']}` **{f['outcome']}** — “{f['message']}” → picked {f['picked']}, "
                    f"expected {f['expected']}; {'; '.join(f.get('reasons', [])[:3])}"
                    for f in p["failures"]
                ]
                or ["None."]
            ),
            "",
        ]
    if r := rep.get("replies"):
        hdr = "| expected \\ got | " + " | ".join(INTENTS) + " |"
        lines += [
            "## Reply classifier",
            "",
            "| Metric | Value |",
            "|---|---|",
            f"| Accuracy (all rows) | {_pct(r['accuracy'])} ({r['n']} replies) |",
            f"| Accuracy (rows the LLM handled) | {_pct(r['accuracy_llm_only_rows'])} |",
            f"| **False-ACCEPT rate** | **{_pct(r['false_accept_rate'])}** |",
            f"| Handled by | {r['sources']} |",
            f"| Avg tokens / latency (LLM rows) | {r['avg_tokens_llm_rows']} / "
            f"{r['avg_latency_ms_llm_rows']} ms |",
            "",
            "### Confusion matrix",
            "",
            hdr,
            "|" + "---|" * (len(INTENTS) + 1),
            *[
                f"| {e} | " + " | ".join(str(r["confusion"][e].get(g, 0)) for g in INTENTS) + " |"
                for e in INTENTS
            ],
            "",
            "### Failures",
            "",
            *(
                [
                    f"- `{f['id']}` “{f['reply']}”: expected {f['expected']}, got {f['got']} "
                    f"({f['source']})"
                    for f in r["failures"]
                ]
                or ["None."]
            ),
            "",
        ]
    if d := rep.get("drafts"):
        lines += [
            "## Offer drafter",
            "",
            "| Metric | Value |",
            "|---|---|",
            f"| Passed all rules on first try | {_pct(d['first_try_pass_rate'])} ({d['n']}) |",
            f"| Passed after one retry | {_pct(d['pass_after_retry_rate'])} |",
            f"| Fell back to template | {_pct(d['fallback_rate'])} |",
            f"| Rule violations caught | {d['rule_violations_seen'] or 'none'} |",
            f"| Avg length / tokens / latency | {d['avg_length']} chars / {d['avg_tokens']} / "
            f"{d['avg_latency_ms']} ms |",
            "",
        ]
    if t := rep.get("tokens_per_incident"):
        lines += [
            "## Efficiency",
            "",
            f"Estimated tokens per incident (1 parse + {t['batch']} drafts + {t['batch']} "
            f"reply classifications): **{t['estimate']}**",
            "",
        ]
    return "\n".join(lines)


def make_llm(dry_run: bool) -> LLM:
    if not dry_run:
        return OpenAICompatLLM(get_settings(), use_cache=get_settings().llm_cache_evals)

    # Plumbing check only: always escalates / UNCLEAR / template-worthy drafts.
    def respond(task: str, messages: list[dict], tools: Any) -> Any:
        if task == "classifier":
            return fake_text('{"intent": "UNCLEAR", "summary": "dry run"}')
        return fake_text("dry run")

    return FakeLLM(responder=respond)  # type: ignore[arg-type]


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--only", choices=["parser", "replies", "drafts"], action="append")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--drafts", type=int, default=12, help="number of drafts to generate")
    ap.add_argument("--no-shortcuts", action="store_true", help="send every reply to the LLM")
    ap.add_argument("--dry-run", action="store_true", help="FakeLLM; checks plumbing only")
    ap.add_argument("--label", default="", help="suffix for the report file name")
    args = ap.parse_args()
    suites = set(args.only or ["parser", "replies", "drafts"])
    s = get_settings()

    url = eval_db_url()
    await ensure_db(url)
    engine = create_async_engine(url)
    llm = make_llm(args.dry_run)
    t0 = time.perf_counter()
    report: dict[str, Any] = {}
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        await seed(session, EVAL_WEEK)
        if "parser" in suites:
            print("Parser eval")
            report["parser"] = await eval_parser(
                session, llm, load("calloffs.jsonl", args.limit), s.agency_timezone
            )
        if "replies" in suites:
            print("Reply eval")
            report["replies"] = await eval_replies(
                llm, load("replies.jsonl", args.limit), not args.no_shortcuts
            )
        if "drafts" in suites:
            print("Draft eval")
            report["drafts"] = await eval_drafts(session, llm, args.limit or args.drafts)
    await engine.dispose()

    if {"parser", "replies", "drafts"} <= suites:
        b = s.offer_batch_size
        est = (
            (report["parser"]["avg_tokens"] or 0)
            + b * (report["drafts"]["avg_tokens"] or 0)
            + b * (report["replies"]["avg_tokens_llm_rows"] or 0)
        )
        report["tokens_per_incident"] = {"batch": b, "estimate": round(est)}

    today = date.today().isoformat()
    report["meta"] = {
        "date": today,
        "provider": "fake (dry run)" if args.dry_run else s.llm_provider,
        "base_url": s.llm_base_url,
        "models": {t: llm.model_for(t) for t in ("parser", "classifier", "drafter")},  # type: ignore[arg-type]
        "datasets": {
            "calloffs": len(load("calloffs.jsonl", args.limit)),
            "replies": len(load("replies.jsonl", args.limit)),
        },
        "shortcuts": not args.no_shortcuts,
        "wall_s": round(time.perf_counter() - t0, 1),
        "dry_run": args.dry_run,
    }
    md = markdown(report)
    print("\n" + md)
    out_dir = (ROOT / ".cache" / "dry-run") if args.dry_run else REPORTS
    out_dir.mkdir(parents=True, exist_ok=True)
    model_tag = re.sub(r"[^a-zA-Z0-9.]+", "-", llm.model_for("parser")).strip("-")
    stem = f"{today}-{model_tag}" + (f"-{args.label}" if args.label else "")
    (out_dir / f"{stem}.json").write_text(json.dumps(report, indent=2, default=str))
    (out_dir / f"{stem}.md").write_text(md)
    print(f"Saved {out_dir / stem}.{{json,md}}")


if __name__ == "__main__":
    asyncio.run(main())
