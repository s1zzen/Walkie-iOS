import datetime as dt

from pydantic import StrictInt, model_validator

from walkie_core.base import CoreModel

MINUTES_PER_WEEK = 7 * 24 * 60


class WeeklyInterval(CoreModel):
    """Интервал работы в минутах от понедельника 00:00 местного времени, end > start, может выходить за неделю."""

    start_min: StrictInt
    end_min: StrictInt

    @model_validator(mode="after")
    def _end_after_start(self) -> "WeeklyInterval":
        if not 0 <= self.start_min < self.end_min:
            raise ValueError("expected 0 <= start_min < end_min")
        return self


class OpeningHours(CoreModel):
    intervals: tuple[WeeklyInterval, ...]

    def covers(self, start: dt.datetime, end: dt.datetime) -> bool:
        """Весь отрезок [start, end] (местное время) лежит внутри одного интервала работы."""
        offset = _week_minute(start)
        length = (end - start).total_seconds() / 60
        for interval in self.intervals:
            for shift in (-MINUTES_PER_WEEK, 0, MINUTES_PER_WEEK):
                lo = interval.start_min + shift
                hi = interval.end_min + shift
                if lo <= offset and offset + length <= hi:
                    return True
        return False


def _week_minute(moment: dt.datetime) -> float:
    return moment.weekday() * 24 * 60 + moment.hour * 60 + moment.minute + moment.second / 60
