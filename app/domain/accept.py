"""The accept transaction. See docs/SPEC.md section 4, "Guarantees against double-booking".

Three layers protect against double-booking:
1. Row lock: SELECT visit FOR UPDATE serialises every accept for the same visit,
   then we check status = OPEN before assigning.
2. Hard filters re-checked inside the same transaction (overlap + overtime may have
   changed since the offer was sent), with the Postgres exclusion constraint as the
   final backstop.
3. Idempotent inbound webhooks (messages.provider_message_id UNIQUE), elsewhere.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain import transitions as t
from app.domain.matching_repo import eligibility_problems
from app.models import (
    ClientCaregiverHistory,
    Incident,
    Offer,
    OfferStatus,
    Visit,
    VisitStatus,
)


class AcceptOutcome(StrEnum):
    ACCEPTED = "ACCEPTED"
    ALREADY_FILLED = "ALREADY_FILLED"
    OFFER_NOT_OPEN = "OFFER_NOT_OPEN"
    NO_LONGER_ELIGIBLE = "NO_LONGER_ELIGIBLE"


@dataclass
class AcceptResult:
    outcome: AcceptOutcome
    offer_id: int
    visit_id: int
    detail: list[str]

    @property
    def won(self) -> bool:
        return self.outcome == AcceptOutcome.ACCEPTED


async def accept_offer(
    session: AsyncSession,
    offer_id: int,
    now: datetime,
    *,
    allow_countered: bool = False,
    new_times: tuple[datetime, datetime] | None = None,
) -> AcceptResult:
    """Fill the visit with this offer's caregiver, in one transaction.

    Commits on success and on a clean refusal. `allow_countered` is only for the
    coordinator resolving a counter-offer (never for an SMS reply).
    """
    if session.in_transaction():
        await session.commit()

    offer_row = await session.get(Offer, offer_id)
    if offer_row is None:
        raise LookupError(f"offer {offer_id} not found")
    visit_id = offer_row.visit_id

    try:
        # Lock order is always visit -> offers, so two accepts can't deadlock.
        visit = (
            await session.scalars(
                select(Visit)
                .where(Visit.id == visit_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).one()
        offers = (
            await session.scalars(
                select(Offer)
                .where(Offer.incident_id == offer_row.incident_id)
                .order_by(Offer.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).all()
        offer = next(o for o in offers if o.id == offer_id)
        incident = (
            await session.scalars(
                select(Incident)
                .where(Incident.id == offer.incident_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).one()

        if visit.status != VisitStatus.OPEN:
            if offer.status in t.OPEN_OFFER_STATUSES:
                t.offer_supersede(offer)
            await session.commit()
            return AcceptResult(AcceptOutcome.ALREADY_FILLED, offer_id, visit_id, [])

        allowed = {OfferStatus.SENT} | ({OfferStatus.COUNTERED} if allow_countered else set())
        if offer.status not in allowed:
            status = str(offer.status)  # read before rollback expires the object
            await session.rollback()
            return AcceptResult(AcceptOutcome.OFFER_NOT_OPEN, offer_id, visit_id, [status])

        if new_times is not None:
            visit.start_at, visit.end_at = new_times

        problems = await eligibility_problems(session, visit, offer.caregiver_id)
        if problems:
            await session.rollback()
            return AcceptResult(AcceptOutcome.NO_LONGER_ELIGIBLE, offer_id, visit_id, problems)

        t.visit_fill(visit, offer.caregiver_id)
        t.offer_accept(offer, now)
        for other in offers:
            if other.id != offer.id and other.status in t.OPEN_OFFER_STATUSES:
                t.offer_supersede(other)
        t.incident_filled(incident)

        await session.execute(
            insert(ClientCaregiverHistory)
            .values(client_id=visit.client_id, caregiver_id=offer.caregiver_id, visit_count=1)
            .on_conflict_do_update(
                index_elements=["client_id", "caregiver_id"],
                set_={"visit_count": ClientCaregiverHistory.visit_count + 1},
            )
        )
        await session.commit()
        return AcceptResult(AcceptOutcome.ACCEPTED, offer_id, visit_id, [])
    except IntegrityError as exc:
        # The exclusion constraint caught an overlap the checks above missed.
        await session.rollback()
        return AcceptResult(
            AcceptOutcome.NO_LONGER_ELIGIBLE, offer_id, visit_id, [f"db_constraint: {exc.orig}"]
        )
