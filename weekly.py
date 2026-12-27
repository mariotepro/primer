"""Classes that the users want every week."""

from collections.abc import Iterable, Iterator, Mapping, Sequence
from datetime import date, datetime

from aimharder import start_time
from booker import OPENS_BEFORE
from store import Slot, Store


def typical_classes(store: Store, user: Mapping, days: Sequence[date]) -> list[dict]:
    """Return the classes of a normal week for a weekday, given its next dates. Holidays have fewer classes."""
    # If two dates have as many, the last one tells better how the next weeks will be.
    schedules = [(day, (store.schedule(user["username"], day) or ([], None))[0]) for day in reversed(days)]
    day, classes = max(schedules, key=lambda pair: len(pair[1]), default=(None, []))
    # The same class could be in two rooms at once, and only one can be booked.
    by_slot = {Slot.of(c["className"], start_time(c, day)): c for c in reversed(classes)}
    return [{**item, "slot": slot} for slot, item in sorted(by_slot.items())]


def plan_fixed(store: Store, user: Mapping, days: Iterable[date], now: datetime) -> None:
    """Ask for the fixed classes of a user on the days in which they exist and have not opened yet.

    If it is already open, the user decides: booking at once, without asking, could cost them a penalty.
    """
    for class_id, name, starts_at in unopened(store, user, set(store.fixed_classes(user["id"])), days, now):
        store.plan_class(user["id"], class_id, name, starts_at)


def unopened(
    store: Store, user: Mapping, slots: set[Slot], days: Iterable[date], now: datetime
) -> Iterator[tuple[int, str, datetime]]:
    """Return the number, the name and the start of the classes of some slots that have not opened yet."""
    for day in days if slots else ():
        classes, _ = store.schedule(user["username"], day) or ([], None)
        for item in classes:
            name, starts_at = item["className"], start_time(item, day)
            if Slot.of(name, starts_at) in slots and item["cancelledId"] is None and starts_at - OPENS_BEFORE > now:
                yield item["id"], name, starts_at


def missing_days(store: Store, user: Mapping, days: Iterable[date], asked: list[dict], now: datetime) -> list[dict]:
    """Return the days in which a fixed class is not in the schedule, as on holidays, and the user has not got it."""
    fixed = store.fixed_classes(user["id"])
    known = {(r["class_name"], r["starts_at"]) for r in asked}
    missing = []
    for day in days if fixed else ():
        stored = store.schedule(user["username"], day)
        if not stored:
            continue
        known |= {(c["className"], start_time(c, day)) for c in stored[0] if c["cancelledId"] is None}
        for slot in fixed:
            starts_at = datetime.combine(day, datetime.strptime(slot.hour, "%H:%M").time())
            if slot.weekday == day.weekday() and starts_at > now and (slot.class_name, starts_at) not in known:
                missing.append({"class_name": slot.class_name, "starts_at": starts_at, "status": "missing"})
    return missing
