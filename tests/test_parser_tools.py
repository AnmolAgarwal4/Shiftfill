"""M4: DB-backed find_visits: fuzzy names, dates, time hints."""

import pytest

from app.agent.parser import FindVisitsArgs
from app.agent.parser_tools import DbParserTools, name_score, parse_time_hint
from tests.conftest import T0, at, make_caregiver, make_client, make_visit


def test_name_score_typos_and_honorifics():
    assert name_score("mrs rao", "Asha Rao") == 1.0
    assert name_score("Rau", "Asha Rao") > 0.6
    assert name_score("ashaa", "Asha Rao") > 0.8
    assert name_score("Ortiz", "Asha Rao") < 0.5


@pytest.mark.parametrize(
    ("hint", "inside", "outside"),
    [
        ("9am", "09:30", "11:00"),
        ("9:00", "08:00", "11:00"),
        ("3", "15:00", "03:00"),
        ("2pm", "14:00", "09:00"),
        ("morning", "08:00", "13:00"),
        ("subah", "07:00", "15:00"),
    ],
)
def test_time_hints(hint, inside, outside):
    lo, hi = parse_time_hint(hint)
    as_t = lambda s: __import__("datetime").time.fromisoformat(s)  # noqa: E731
    assert lo <= as_t(inside) <= hi
    assert not (lo <= as_t(outside) <= hi)


def test_unparseable_hint():
    assert parse_time_hint("whenever") is None


async def test_find_visits(session):
    priya = await make_caregiver(session, name="Priya Sharma")
    maria = await make_caregiver(session, name="Maria Lopez")
    rao = await make_client(session, name="Asha Rao")
    ortiz = await make_client(session, name="Ben Ortiz")
    v_am = await make_visit(session, rao, at(1), caregiver=priya)  # Mon 09:00 NY
    v_pm = await make_visit(session, rao, at(7), caregiver=maria)  # Mon 15:00 NY
    await make_visit(session, ortiz, at(1), caregiver=maria)
    v_tue = await make_visit(session, rao, at(25), caregiver=priya)  # Tue 09:00
    await session.commit()

    tools = DbParserTools(session, T0, "America/New_York")
    ids = lambda rows: [r["visit_id"] for r in rows]  # noqa: E731
    assert ids(
        await tools.find_visits(FindVisitsArgs(client_name="mrs rao", date="2026-01-05"))
    ) == [v_am.id, v_pm.id]
    assert ids(
        await tools.find_visits(
            FindVisitsArgs(client_name="rau", time_hint="9am", date="2026-01-05")
        )
    ) == [v_am.id]
    assert ids(await tools.find_visits(FindVisitsArgs(caregiver_name="priya"))) == [
        v_am.id,
        v_tue.id,
    ]
    rows = await tools.find_visits(FindVisitsArgs(client_name="rao", date="2026-01-06"))
    assert ids(rows) == [v_tue.id] and rows[0]["start"] == "Tue 2026-01-06 09:00"
    assert await tools.find_visits(FindVisitsArgs(client_name="nobody")) == []
    assert (await tools.get_caregiver_by_phone(priya.phone))["name"] == "Priya Sharma"
