"""Atomic, attempt-scoped quota settlement using the existing tables.

Provider counters remain conservative; application counters may release
unused reservations only after a successful, verified usage report.
"""
from dataclasses import dataclass
from sqlalchemy import update
from .db import Attempt, Counter


@dataclass(frozen=True)
class Reservation:
    attempt_id: str
    amount: int
    app_day: str
    app_month: str
    provider_day: str


def settle(session, ticket, *, status, elapsed, usage, cost,
           trusted_total=None, release_unused=False):
    """Settle once. Counter changes and attempt status commit together.

    Caller owns the transaction. Failed/unknown usage stays reserved.
    The original counter IDs are retained across UTC boundaries.
    """
    inp, out, estimated = usage
    valid = (status == 'success' and not estimated and
             type(trusted_total) is int and trusted_total > 0 and
             trusted_total >= inp + out)
    difference = trusted_total - ticket.amount if valid else 0
    app_delta = difference if release_unused else max(0, difference)
    provider_delta = max(0, difference)
    changed = session.execute(
        update(Attempt).where(
            Attempt.id == ticket.attempt_id,
            Attempt.status == 'reserved'
        ).values(status=status, latency=elapsed, input_tokens=inp,
                 output_tokens=out, estimated=estimated, cost=cost,
                 reserved_tokens=ticket.amount,
                 app_accounted_tokens=ticket.amount + app_delta,
                 provider_accounted_tokens=ticket.amount + provider_delta,
                 trusted_total_tokens=trusted_total if valid else None)
    )
    if changed.rowcount != 1:
        return False

    for key, delta in ((ticket.app_day, app_delta),
                       (ticket.app_month, app_delta),
                       (ticket.provider_day, provider_delta)):
        if not delta:
            continue
        changed = session.execute(
            update(Counter).where(
                Counter.id == key, Counter.value + delta >= 0
            ).values(value=Counter.value + delta)
        )
        if changed.rowcount != 1:
            raise RuntimeError('Quota settlement counter missing or inconsistent')
    return True
