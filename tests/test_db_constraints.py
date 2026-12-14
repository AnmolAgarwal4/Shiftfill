"""M1: the database itself rejects double-booking."""

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.models import Direction, Message, VisitStatus
from tests.conftest import at, make_caregiver, make_client, make_visit


async def test_overlapping_visits_for_one_caregiver_are_rejected(session):
    cg = await make_caregiver(session)
    c1 = await make_client(session)
    c2 = await make_client(session, name="Ben Ortiz")
    await make_visit(session, c1, at(0), hours=3, caregiver=cg)
    await session.commit()
    with pytest.raises(IntegrityError, match="visits_no_caregiver_overlap"):
        await make_visit(session, c2, at(2), hours=2, caregiver=cg)
    await session.rollback()


async def test_back_to_back_visits_are_allowed(session):
    cg = await make_caregiver(session)
    c = await make_client(session)
    await make_visit(session, c, at(0), hours=2, caregiver=cg)
    await make_visit(session, c, at(2), hours=2, caregiver=cg)  # [) ranges: touching is fine
    await session.commit()


async def test_overlap_allowed_for_different_caregivers(session):
    a = await make_caregiver(session)
    b = await make_caregiver(session)
    c = await make_client(session)
    await make_visit(session, c, at(0), caregiver=a)
    await make_visit(session, c, at(0), caregiver=b)
    await session.commit()


async def test_cancelled_and_unassigned_visits_dont_block(session):
    cg = await make_caregiver(session)
    c = await make_client(session)
    await make_visit(session, c, at(0), caregiver=cg, status=VisitStatus.CANCELLED)
    await make_visit(session, c, at(0))  # open, no caregiver
    await make_visit(session, c, at(0))
    await make_visit(session, c, at(0), caregiver=cg)
    await session.commit()


async def test_end_must_be_after_start(session):
    c = await make_client(session)
    with pytest.raises(IntegrityError, match="visits_end_after_start"):
        await make_visit(session, c, at(0), hours=0)
    await session.rollback()


async def test_status_check_constraint(session):
    c = await make_client(session)
    v = await make_visit(session, c, at(0))
    await session.commit()
    with pytest.raises(DBAPIError, match="visit_status"):
        await session.execute(text("UPDATE visits SET status='BOGUS' WHERE id=:i"), {"i": v.id})
    await session.rollback()


async def test_provider_message_id_is_unique(session):
    session.add(Message(direction=Direction.IN, phone="+1", body="yes", provider_message_id="SM1"))
    await session.commit()
    session.add(Message(direction=Direction.IN, phone="+1", body="yes", provider_message_id="SM1"))
    with pytest.raises(IntegrityError):
        await session.commit()
    await session.rollback()
