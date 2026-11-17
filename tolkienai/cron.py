"""Cron-style schedules, standard library only (Hermes-parity Phase 2, item 3).

Five fields — minute hour day-of-month month day-of-week — each `*`, a number,
a list (`1,15`), a range (`9-17`), a step (`*/15`, `9-17/2`), or a name for
months and days (`jan`, `mon-fri`). Day 0 and 7 are both Sunday. Like classic
cron, when both day fields are restricted a time matches if EITHER matches.
Shortcuts: @hourly, @daily, @weekly, @monthly, @yearly.

Times are the service machine's local time.
"""

from __future__ import annotations

import time

SHORTCUTS = {"@hourly": "0 * * * *", "@daily": "0 0 * * *", "@midnight": "0 0 * * *", "@weekly": "0 0 * * 0",
             "@monthly": "0 0 1 * *", "@yearly": "0 0 1 1 *", "@annually": "0 0 1 1 *"}
_MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct",
                                       "nov", "dec"), 1)}
_DAYS = {d: i for i, d in enumerate(("sun", "mon", "tue", "wed", "thu", "fri", "sat"))}
_FIELDS = (("minute", 0, 59, {}), ("hour", 0, 23, {}), ("day of month", 1, 31, {}), ("month", 1, 12, _MONTHS),
           ("day of week", 0, 7, _DAYS))
SEARCH_DAYS = 366 * 5


class CronError(ValueError):
    pass


def _value(text: str, names: dict, what: str) -> int:
    text = text.lower()
    if text in names:
        return names[text]
    if not text.isdigit():
        raise CronError(f"{what}: {text!r} is not a number" + (" or a name" if names else ""))
    return int(text)


def _field(text: str, what: str, low: int, high: int, names: dict) -> set[int]:
    out: set[int] = set()
    for part in text.split(","):
        base, _, step_text = part.partition("/")
        step = 1
        if step_text:
            if not step_text.isdigit() or int(step_text) < 1:
                raise CronError(f"{what}: the step in {part!r} must be a positive number")
            step = int(step_text)
        if base == "*":
            start, end = low, high
        elif "-" in base:
            a, _, b = base.partition("-")
            start, end = _value(a, names, what), _value(b, names, what)
        else:
            start = _value(base, names, what)
            end = high if step_text else start
        if not (low <= start <= high and low <= end <= high) or start > end:
            raise CronError(f"{what}: {part!r} is outside {low}-{high}")
        out.update(range(start, end + 1, step))
    return out


class Cron:
    def __init__(self, expression: str):
        if not isinstance(expression, str) or not expression.strip():
            raise CronError("A schedule is a cron line like \"0 8 * * mon-fri\" or a shortcut like @daily.")
        text = " ".join(expression.split()).lower()
        self.expression = text
        text = SHORTCUTS.get(text, text)
        parts = text.split(" ")
        if len(parts) != 5:
            raise CronError("A cron line has five fields: minute hour day-of-month month day-of-week.")
        sets = [_field(p, *spec) for p, spec in zip(parts, _FIELDS)]
        self.minutes, self.hours, self.days, self.months, dows = (sorted(s) for s in sets)
        self.dows = {d % 7 for d in dows}
        self.days_any, self.dows_any = parts[2] == "*", parts[4] == "*"

    def _day_ok(self, t: time.struct_time) -> bool:
        if t.tm_mon not in self.months:
            return False
        dom = t.tm_mday in self.days
        dow = (t.tm_wday + 1) % 7 in self.dows      # struct_time: Monday is 0; cron: Sunday is 0
        if self.days_any and self.dows_any:
            return True
        if self.days_any:
            return dow
        if self.dows_any:
            return dom
        return dom or dow

    def next_after(self, after: float) -> float:
        """The first time strictly after `after` (epoch seconds, local time) that matches."""
        start = time.localtime(after)
        for offset in range(SEARCH_DAYS):
            midnight = time.mktime((start.tm_year, start.tm_mon, start.tm_mday + offset, 0, 0, 0, 0, 0, -1))
            day = time.localtime(midnight)
            if not self._day_ok(day):
                continue
            for hour in self.hours:
                for minute in self.minutes:
                    when = time.mktime((day.tm_year, day.tm_mon, day.tm_mday, hour, minute, 0, 0, 0, -1))
                    if when > after and time.localtime(when).tm_hour == hour:   # skip a DST gap's missing hour
                        return when
        raise CronError(f"The schedule {self.expression!r} never comes due (for example the 31st of February).")

    def shortest_gap(self, after: float, samples: int = 6) -> float:
        """The smallest gap between the next few runs — to refuse schedules that fire too often."""
        runs, at = [], after
        for _ in range(samples):
            at = self.next_after(at)
            runs.append(at)
        return min(b - a for a, b in zip(runs, runs[1:]))
