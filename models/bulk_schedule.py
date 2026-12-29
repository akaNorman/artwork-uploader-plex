import re
import uuid
from typing import Optional
from datetime import datetime, timedelta

from core.enums import IntervalUnit

# A daily time as the web UI's time input sends it: 24-hour HH:MM.
DAILY_TIME = re.compile(r"([01]\d|2[0-3]):[0-5]\d")

class BulkSchedule:
    def __init__(
            self,
            id: Optional[str] = None,
            file: str = "",
            time: Optional[str] = None,
            interval_value: Optional[int] = None,
            interval_unit: Optional[str] = None,
            last_run: Optional[str] = None,
            next_run: Optional[str] = None,
            last_run_status: Optional[str] = None,
            **kwargs
        ) -> None:
        self.id = id or str(uuid.uuid4())
        self.file = file
        self.time = time
        self.interval_value = interval_value
        self.interval_unit = interval_unit
        self.last_run = last_run
        self.next_run = next_run
        self.last_run_status = last_run_status

    def is_well_formed(self) -> bool:
        """ True when the scheduler can take this schedule: a daily time as HH:MM, or a whole number
        of at least one hour or day, any last run as an ISO timestamp with no time zone, and a next
        run that stays inside the calendar """

        if self.time:
            if not (isinstance(self.time, str) and DAILY_TIME.fullmatch(self.time)):
                return False
            step_unit, step_value = "days", 1
        elif (
            type(self.interval_value) is int
            and self.interval_value >= 1
            and self.interval_unit in [unit.value for unit in IntervalUnit]
        ):
            step_unit, step_value = self.interval_unit, self.interval_value
        else:
            return False

        # compute_next_run and the catch-up add the step to now and to the last run, then compare
        # the result with a naive now. A sum past year 9999 or a last run with a time zone raises.
        try:
            now = datetime.now()
            last_run_at = datetime.fromisoformat(self.last_run) if self.last_run else now
            return max(now, last_run_at) + timedelta(**{step_unit: step_value}) > now
        except (TypeError, ValueError, OverflowError):
            return False

    def holds_next_run(self) -> bool:
        """ True when next_run is a time the scheduler can compare with its own clock, which has no time zone """

        try:
            return datetime.fromisoformat(self.next_run).tzinfo is None
        except (TypeError, ValueError):
            return False

    def compute_next_run(self):
        """ Helper function to compute the next run time for any schedule """

        if not self.time and not (self.interval_value and self.interval_unit):
            return None

        interval_value = self.interval_value or 1
        interval_unit = self.interval_unit or "days"

        now = datetime.now().replace(microsecond=0)
        next_run_at: Optional[datetime] = None

        if self.last_run: # If there's a recorded last run, next run time is calculated based on the interval and units (days=1 for daily schedules)
            last_run_at = datetime.fromisoformat(self.last_run)
            next_run_at = last_run_at + timedelta(**{interval_unit: interval_value})

        elif self.time: # If not and it's a daily schedule, set the next run to the defined time
            hour, minute = (int(part) for part in self.time.split(":"))
            next_run_at = now.replace(hour=hour, minute=minute, second=0, microsecond=0)

        elif self.interval_value:
            next_run_at = now + timedelta(**{interval_unit: interval_value})

        if next_run_at is None:
            return None

        while next_run_at < now:
            next_run_at += timedelta(**{interval_unit: interval_value})

        self.next_run = next_run_at.isoformat()
        return self.next_run