"""
Typed rows for Search Analytics API responses.

The API answers with `{"keys": [...], "clicks", "impressions", "ctr", "position"}`, where each
item in `keys` is the value of one requested dimension, in request order. Each row class below
names its dimensions once, in `DIMENSIONS`. `query_rows` sends exactly that list and parses the
answer with the same class, so the request and the parser can't drift apart, and the rest of the
code reads `row.page`, never `row["keys"][1]`.
"""

from dataclasses import dataclass
from datetime import date, datetime
from typing import ClassVar, Self, TypedDict


class ApiRow(TypedDict, total=False):
    """One row as the API sends it. Metrics are floats, even clicks and impressions."""

    keys: list[str]
    clicks: float
    impressions: float
    ctr: float
    position: float


# Dimension name → (field name, converter). `date` becomes `day` so it doesn't shadow the type.
_DIMENSION_FIELDS = {
    "date": ("day", date.fromisoformat),
    "hour": ("hour", datetime.fromisoformat),  # ISO with GSC's Pacific offset, e.g. -08:00
    "page": ("page", str),
    "query": ("query", str),
    "country": ("country", str),
    "device": ("device", str),
}


@dataclass(frozen=True, slots=True)
class GscRow:
    """Metrics every row has. Subclasses add one field per dimension, in DIMENSIONS order."""

    DIMENSIONS: ClassVar[tuple[str, ...]] = ()

    clicks: int
    impressions: int
    position: float

    @classmethod
    def from_api(cls, raw: ApiRow) -> Self:
        keys = raw.get("keys", [])
        if len(keys) != len(cls.DIMENSIONS):
            raise ValueError(
                f"{cls.__name__} expects {len(cls.DIMENSIONS)} keys {cls.DIMENSIONS}, got {keys!r}"
            )
        dims = {}
        for dimension, value in zip(cls.DIMENSIONS, keys):
            name, convert = _DIMENSION_FIELDS[dimension]
            dims[name] = convert(value)
        return cls(
            clicks=int(raw.get("clicks") or 0),
            impressions=int(raw.get("impressions") or 0),
            position=raw.get("position") or 0.0,
            **dims,
        )


@dataclass(frozen=True, slots=True)
class TotalRow(GscRow):
    """No dimensions: the property-level aggregate (byProperty)."""


@dataclass(frozen=True, slots=True)
class DateRow(GscRow):
    DIMENSIONS = ("date",)
    day: date


@dataclass(frozen=True, slots=True)
class PageRow(GscRow):
    DIMENSIONS = ("page",)
    page: str


@dataclass(frozen=True, slots=True)
class PageCountryDeviceRow(GscRow):
    DIMENSIONS = ("page", "country", "device")
    page: str
    country: str
    device: str


@dataclass(frozen=True, slots=True)
class PageQueryCountryRow(GscRow):
    DIMENSIONS = ("page", "query", "country")
    page: str
    query: str
    country: str


@dataclass(frozen=True, slots=True)
class HourRow(GscRow):
    DIMENSIONS = ("hour",)
    hour: datetime


@dataclass(frozen=True, slots=True)
class HourPageRow(GscRow):
    DIMENSIONS = ("hour", "page")
    hour: datetime
    page: str


# Catch a typo'd dimension at import, not mid-ingest. (A check in __init_subclass__ can't use
# super() here: slots=True rebuilds each class after it's defined.)
for _cls in GscRow.__subclasses__():
    for _dimension in _cls.DIMENSIONS:
        if _dimension not in _DIMENSION_FIELDS:
            raise TypeError(f"{_cls.__name__}: unknown GSC dimension {_dimension!r}")
