"""The price table. The server looks prices up here, so the model never invents one."""
from functools import lru_cache
from pathlib import Path

import yaml

from .contract import Problem

# Visits can be booked for these trades only. Every other trade still gets a rough price and a plain
# "I can't book that yet". Add a trade here once there are pros for it.
BOOKABLE_TRADES = {"plumbing"}

GUIDE = Path(__file__).resolve().parent.parent / "data" / "price_guide.yaml"


@lru_cache
def jobs() -> dict[str, dict]:
    raw = yaml.safe_load(GUIDE.read_text())["jobs"]
    return {job: {**row, "trade": trade} for trade, rows in raw.items() for job, row in rows.items()}


def typical(job: str) -> int:
    """The middle of the published range. It stands in for the real price until pros set their own."""
    return round((jobs()[job]["low"] + jobs()[job]["high"]) / 2)


def tight_enough(low: int, high: int) -> bool:
    """Sean's example (Dec 28): $150 to $250 is fine and $150 to $300 is too wide. We read that as
    the top being at most two thirds above the bottom, so it also works for big and small jobs."""
    return 0 < low <= high and 3 * high <= 5 * low


def tight_range(middle: float) -> tuple[int, int]:
    """The widest range around a price that still passes tight_enough, in steps of $5."""
    low = 5 * round(middle / 1.29 / 5)
    high = min(5 * round(middle * 1.29 / 5), 5 * (low // 3))
    return low, high


def problem_for(job: str) -> Problem:
    low, high = tight_range(typical(job))
    return Problem(trade=jobs()[job]["trade"], job=job, price_low=low, price_high=high)


def varies_a_lot(job: str) -> bool:
    """Published prices run past 4 times the lowest, so the real price can land outside our quote."""
    return jobs()[job]["high"] > 4 * jobs()[job]["low"]
