"""
SQLite forgets the time zone, so times come back without one and a browser in
India would show them 5.5 hours off. Every time this API sends is marked UTC.
"""
from datetime import datetime, timezone
from typing import Annotated

from pydantic import AfterValidator


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


UtcTime = Annotated[datetime, AfterValidator(_as_utc)]
