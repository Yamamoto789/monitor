"""Timezone-aware point-in-time timestamps and provider publication policies."""

from __future__ import annotations

from datetime import tzinfo
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from enum import Enum
from typing import Protocol
from zoneinfo import ZoneInfo


UTC = timezone.utc
NEW_YORK = ZoneInfo("America/New_York")
TOKYO = ZoneInfo("Asia/Tokyo")


def parse_market_timestamp(
    value: str | date | datetime,
    *,
    default_timezone: tzinfo = UTC,
    date_only_time: time = time(23, 59, 59, 999999),
) -> datetime:
    """Parse a market timestamp without losing its time or UTC offset.

    Legacy date-only records use an explicit end-of-day fallback in the
    supplied market timezone. This is conservative and avoids treating an
    unreleased daily observation as available at midnight.
    """
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, date):
        parsed = datetime.combine(value, date_only_time)
    else:
        text = str(value).strip()
        if not text:
            raise ValueError("market timestamp is empty")
        if len(text) == 10:
            parsed = datetime.combine(date.fromisoformat(text), date_only_time)
        else:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=default_timezone)
    return parsed


def normalize_utc(
    value: str | date | datetime,
    *,
    default_timezone: tzinfo = UTC,
    date_only_time: time = time(23, 59, 59, 999999),
) -> datetime:
    return parse_market_timestamp(
        value, default_timezone=default_timezone,
        date_only_time=date_only_time).astimezone(UTC)


def is_available_at(
    available_value: str | date | datetime | None,
    as_of_timestamp: str | date | datetime,
    *,
    publication_timezone: tzinfo = UTC,
    as_of_timezone: tzinfo = UTC,
) -> bool:
    if available_value is None or str(available_value).strip() == "":
        return False
    return normalize_utc(available_value, default_timezone=publication_timezone) <= normalize_utc(
        as_of_timestamp, default_timezone=as_of_timezone)


class PublicationQuality(str, Enum):
    """Auditable provenance for a release timestamp."""

    ACTUAL_CALENDAR = "ACTUAL_CALENDAR"
    OFFICIAL_RULE = "OFFICIAL_RULE"
    CONSERVATIVE_ESTIMATE = "CONSERVATIVE_ESTIMATE"
    USER_SUPPLIED = "USER_SUPPLIED"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class PublicationTiming:
    observation_date: date
    published_at: datetime | None
    available_at: datetime | None
    publication_quality: str
    policy_name: str

    def require_available_at(self) -> datetime:
        if self.available_at is None:
            raise ValueError(f"No availability timestamp for {self.policy_name} on {self.observation_date}")
        return self.available_at

    def as_dict(self) -> dict:
        return {
            "observation_date": self.observation_date.isoformat(),
            "published_at": self.published_at.isoformat() if self.published_at else None,
            "available_at": self.available_at.isoformat() if self.available_at else None,
            "publication_quality": self.publication_quality,
            "publication_policy": self.policy_name,
        }


class PublicationPolicy(Protocol):
    policy_quality: str

    def resolve_available_at(self, observation_date: date) -> datetime:
        ...

    def resolve(self, observation_date: date) -> PublicationTiming:
        ...


def _nth_weekday(year: int, month: int, weekday: int, occurrence: int) -> date:
    first = date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    return first + timedelta(days=offset + 7 * (occurrence - 1))


def _vernal_equinox(year: int) -> date:
    # Cabinet-published dates follow these deterministic astronomical
    # approximations for the supported 2000-2099 range.
    return date(year, 3, int(20.8431 + .242194 * (year - 1980) - (year - 1980) // 4))


def _autumnal_equinox(year: int) -> date:
    return date(year, 9, int(23.2488 + .242194 * (year - 1980) - (year - 1980) // 4))


class JapanBusinessCalendar:
    """Deterministic Japanese public/market calendar for 2000-2099."""

    supported_years = (2000, 2099)

    def holidays(self, year: int) -> set[date]:
        if not self.supported_years[0] <= year <= self.supported_years[1]:
            raise ValueError(f"Japan holiday calendar supports {self.supported_years[0]}-{self.supported_years[1]}")
        holidays = {
            date(year, 1, 1), _nth_weekday(year, 1, 0, 2),
            date(year, 2, 11), _vernal_equinox(year), date(year, 4, 29),
            date(year, 5, 3), date(year, 5, 4), date(year, 5, 5),
            _nth_weekday(year, 10, 0, 2), date(year, 11, 3), date(year, 11, 23),
        }
        holidays.add(_nth_weekday(year, 7, 0, 3) if year >= 2003 else date(year, 7, 20))
        holidays.add(_nth_weekday(year, 9, 0, 3) if year >= 2003 else date(year, 9, 15))
        if year >= 2016:
            holidays.add(date(year, 8, 11))
        if year >= 2020:
            holidays.add(date(year, 2, 23))
        elif year >= 1989:
            holidays.add(date(year, 12, 23))
        # One-off enthronement holidays.
        if year == 2019:
            holidays.update({date(2019, 4, 30), date(2019, 5, 1), date(2019, 5, 2),
                             date(2019, 10, 22)})
        # Tokyo Olympics statutory moves.
        if year == 2020:
            holidays.difference_update({_nth_weekday(2020, 7, 0, 3), date(2020, 8, 11),
                                        _nth_weekday(2020, 10, 0, 2)})
            holidays.update({date(2020, 7, 23), date(2020, 7, 24), date(2020, 8, 10)})
        if year == 2021:
            holidays.difference_update({_nth_weekday(2021, 7, 0, 3), date(2021, 8, 11),
                                        _nth_weekday(2021, 10, 0, 2)})
            holidays.update({date(2021, 7, 22), date(2021, 7, 23), date(2021, 8, 8)})
        # Substitute holiday: first non-holiday after a Sunday holiday.
        for holiday in sorted(list(holidays)):
            if holiday.weekday() == 6:
                substitute = holiday + timedelta(days=1)
                while substitute in holidays:
                    substitute += timedelta(days=1)
                holidays.add(substitute)
        # Citizens' holiday between two national holidays.
        cursor = date(year, 1, 2)
        while cursor < date(year, 12, 31):
            if cursor.weekday() < 5 and cursor not in holidays and (
                    cursor - timedelta(days=1) in holidays
                    and cursor + timedelta(days=1) in holidays):
                holidays.add(cursor)
            cursor += timedelta(days=1)
        # BOJ and Japanese government offices close Dec 29-Jan 3.
        holidays.update({date(year, 1, day) for day in (2, 3)})
        holidays.update({date(year, 12, day) for day in (29, 30, 31)})
        return holidays

    def is_business_day(self, day: date) -> bool:
        return day.weekday() < 5 and day not in self.holidays(day.year)

    def next_business_day(self, day: date) -> date:
        candidate = day + timedelta(days=1)
        while not self.is_business_day(candidate):
            candidate += timedelta(days=1)
        return candidate


@dataclass(frozen=True)
class MofJgbPublicationPolicy:
    calendar: JapanBusinessCalendar = JapanBusinessCalendar()
    policy_quality: str = "OFFICIAL_RULE"

    def resolve_available_at(self, observation_date: date) -> datetime:
        return datetime.combine(
            self.calendar.next_business_day(observation_date), time(9, 30), TOKYO)

    def resolve(self, observation_date: date) -> PublicationTiming:
        available = self.resolve_available_at(observation_date)
        return PublicationTiming(observation_date, available, available, self.policy_quality,
                                 type(self).__name__)


@dataclass(frozen=True)
class BojTonarPublicationPolicy:
    calendar: JapanBusinessCalendar = JapanBusinessCalendar()
    policy_quality: str = "OFFICIAL_RULE"

    def resolve_available_at(self, observation_date: date) -> datetime:
        return datetime.combine(
            self.calendar.next_business_day(observation_date), time(10, 0), TOKYO)

    def resolve(self, observation_date: date) -> PublicationTiming:
        available = self.resolve_available_at(observation_date)
        return PublicationTiming(observation_date, available, available, self.policy_quality,
                                 type(self).__name__)


# Compatibility name retained for callers outside this repository. Internally,
# providers select the series-specific TONAR or policy-rate policy explicitly.
BojPublicationPolicy = BojTonarPublicationPolicy


@dataclass(frozen=True)
class BojPolicyRatePublicationPolicy:
    """Conservative timing for the Basic Discount and Basic Loan Rate.

    The series is a policy-context proxy, not the BOJ operating target. The
    source archive does not establish an exact intraday publication time for
    every historical observation, so availability is the end of the next BOJ
    business day rather than an invented official timestamp.
    """

    calendar: JapanBusinessCalendar = JapanBusinessCalendar()
    policy_quality: str = PublicationQuality.CONSERVATIVE_ESTIMATE.value

    def resolve_available_at(self, observation_date: date) -> datetime:
        return datetime.combine(
            self.calendar.next_business_day(observation_date), time(23, 59, 59, 999999), TOKYO)

    def resolve(self, observation_date: date) -> PublicationTiming:
        available = self.resolve_available_at(observation_date)
        return PublicationTiming(observation_date, available, available, self.policy_quality,
                                 type(self).__name__)


class UsFederalCalendar:
    """Federal holiday calendar sufficient for statistical-release scheduling."""

    @staticmethod
    def _observed(day: date) -> date:
        return day - timedelta(days=1) if day.weekday() == 5 else (
            day + timedelta(days=1) if day.weekday() == 6 else day)

    def holidays(self, year: int) -> set[date]:
        # Generate adjacent New Year's Days as well: when Jan 1 falls on a
        # Saturday its observed holiday belongs to Dec 31 of the prior year.
        fixed = {
            self._observed(day)
            for day in (
                date(year - 1, 1, 1), date(year, 1, 1), date(year + 1, 1, 1),
                date(year, 7, 4), date(year, 11, 11), date(year, 12, 25),
            )
            if self._observed(day).year == year
        }
        if year >= 2021:
            fixed.add(self._observed(date(year, 6, 19)))
        return fixed | {
            _nth_weekday(year, 1, 0, 3),
            _nth_weekday(year, 2, 0, 3),
            date(year, 5, 31) - timedelta(days=(date(year, 5, 31).weekday() - 0) % 7),
            _nth_weekday(year, 9, 0, 1),
            _nth_weekday(year, 10, 0, 2),
            _nth_weekday(year, 11, 3, 4),
        }

    def is_business_day(self, day: date) -> bool:
        return day.weekday() < 5 and day not in self.holidays(day.year)


@dataclass(frozen=True)
class FedH8PublicationPolicy:
    release_calendar: "FedH8ReleaseCalendar" = None  # type: ignore[assignment]
    business_calendar: UsFederalCalendar = UsFederalCalendar()
    policy_quality: str = PublicationQuality.OFFICIAL_RULE.value

    def __post_init__(self) -> None:
        if self.release_calendar is None:
            object.__setattr__(self, "release_calendar", FedH8ReleaseCalendar())

    def resolve_available_at(self, observation_date: date) -> datetime:
        actual = self.release_calendar.release_for(observation_date)
        if actual is not None:
            return datetime.combine(actual, time(16, 15), NEW_YORK)
        # H.8 observations are Wednesday levels released on the following week’s
        # Friday. When Friday is a federal holiday, the official rule moves
        # the release to Thursday at the same time.
        friday = observation_date + timedelta(days=7 + (4 - observation_date.weekday()) % 7)
        release_day = friday if self.business_calendar.is_business_day(friday) else friday - timedelta(days=1)
        while not self.business_calendar.is_business_day(release_day):
            release_day -= timedelta(days=1)
        return datetime.combine(release_day, time(16, 15), NEW_YORK)

    def resolve(self, observation_date: date) -> PublicationTiming:
        available = self.resolve_available_at(observation_date)
        quality = (PublicationQuality.ACTUAL_CALENDAR.value
                   if self.release_calendar.release_for(observation_date) is not None
                   else PublicationQuality.OFFICIAL_RULE.value)
        return PublicationTiming(observation_date, available, available, quality,
                                 type(self).__name__)


class FedH8ReleaseCalendar:
    """Verified actual H.8 releases that differ from the normal release rule.

    The table is intentionally bounded and never extrapolated as "actual".
    Observations outside its coverage are resolved by FedH8PublicationPolicy as
    OFFICIAL_RULE estimates.  Entries are sourced from the Federal Reserve H.8
    release archive and may be expanded without changing the policy contract.
    """

    _ACTUAL_RELEASES = {
        date(2009, 12, 23): date(2009, 12, 31),
        # 2025 year-end releases deviated materially from the normal Friday
        # rule.  These mappings are observation week-ending dates to the first
        # Federal Reserve H.8 release that actually contained the observation.
        date(2025, 12, 17): date(2025, 12, 29),
        date(2025, 12, 24): date(2026, 1, 2),
        date(2025, 12, 31): date(2026, 1, 9),
    }
    calendar_start = min(_ACTUAL_RELEASES)
    calendar_end = max(_ACTUAL_RELEASES)

    def release_for(self, observation_date: date) -> date | None:
        return self._ACTUAL_RELEASES.get(observation_date)

    def coverage(self) -> dict:
        return {
            "calendar_start": self.calendar_start.isoformat(),
            "calendar_end": self.calendar_end.isoformat(),
            "actual_entry_count": len(self._ACTUAL_RELEASES),
            "coverage_type": "verified_exceptions_only",
            "outside_coverage_quality": PublicationQuality.OFFICIAL_RULE.value,
        }


@dataclass(frozen=True)
class CftcPublicationPolicy:
    """CFTC TFF timing backed by the repository's official exception calendar."""

    policy_quality: str = PublicationQuality.OFFICIAL_RULE.value

    def resolve_available_at(self, observation_date: date) -> datetime:
        # Local import avoids coupling the provider-neutral timestamp helpers to
        # the JSON calendar loader at module import time.
        from cftc_release_calendar import cftc_publication_datetime
        return cftc_publication_datetime(observation_date.isoformat())

    def resolve(self, observation_date: date) -> PublicationTiming:
        from cftc_release_calendar import load_cftc_release_calendar
        available = self.resolve_available_at(observation_date)
        quality = (PublicationQuality.ACTUAL_CALENDAR.value
                   if observation_date.isoformat() in load_cftc_release_calendar().get("exceptions", {})
                   else self.policy_quality)
        return PublicationTiming(observation_date, available, available, quality,
                                 type(self).__name__)


@dataclass(frozen=True)
class FinraPublicationPolicy:
    """Conservative FINRA margin-statistics fallback when no release time exists."""

    policy_quality: str = PublicationQuality.CONSERVATIVE_ESTIMATE.value

    def resolve_available_at(self, observation_date: date) -> datetime:
        # Public guidance describes a monthly third-week release, but there is
        # no complete timestamp archive. Month-end + 30 days avoids look-ahead.
        if observation_date.month == 12:
            month_end = date(observation_date.year, 12, 31)
        else:
            month_end = date(observation_date.year, observation_date.month + 1, 1) - timedelta(days=1)
        return datetime.combine(month_end + timedelta(days=30), time(23, 59, 59, 999999), NEW_YORK)

    def resolve(self, observation_date: date) -> PublicationTiming:
        available = self.resolve_available_at(observation_date)
        return PublicationTiming(observation_date, available, available, self.policy_quality,
                                 type(self).__name__)
