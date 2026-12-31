"""Made-up Houston plumbers for tests and the demo. None of these are real businesses."""
from datetime import timedelta

from .prices import jobs, tight_range, typical
from .store import Store

MADE_UP = [("Bayou Test Plumbing", 4.9, 1.10), ("Sample Pipe Co", 4.7, 1.00), ("Example Drain Pros", 4.4, 0.88)]


def coming_week(store: Store) -> list:
    today = store.now().replace(hour=0, minute=0, second=0, microsecond=0)
    days = [today + timedelta(days=n) for n in range(8)]
    return [d.replace(hour=h) for d in days if d.weekday() < 6 for h in (8, 10, 13, 15, 17, 18)]


def fill(store: Store) -> None:
    for name, rating, factor in MADE_UP:
        prices = {job: tight_range(typical(job) * factor) for job, row in jobs().items() if row["trade"] == "plumbing"}
        store.add_pro(name, "plumbing", rating, prices, coming_week(store))
