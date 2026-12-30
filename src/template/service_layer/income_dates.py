"""Which day, and therefore which month, a one-off income belongs to."""

from datetime import date, datetime
from typing import Optional
from zoneinfo import ZoneInfo

BUENOS_AIRES = ZoneInfo("America/Argentina/Buenos_Aires")


def today_in_buenos_aires() -> date:
    """The calendar day for the people using the app (the server runs in UTC)."""
    return datetime.now(BUENOS_AIRES).date()


def resolve_income_period(year: int, month: int, income_date: Optional[date]) -> tuple[int, int, Optional[date]]:
    """Return the (year, month, date) to store.

    An explicit date decides the month. Without one (older clients send only the month), the entry
    is dated today when today is in that month, and left undated otherwise rather than guessing.
    """
    if income_date is not None:
        return income_date.year, income_date.month, income_date
    today = today_in_buenos_aires()
    return year, month, today if (today.year, today.month) == (year, month) else None
