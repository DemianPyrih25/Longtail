"""Death labelling and conditional (hazard-style) death rates from daily OHLCV.

Death definition (from the brief):
    price down >= 90% from peak AND 24h volume < $1k, for 3 consecutive days.

Implementation choices (all documented in the report):
- Series is daily, UTC, from the pool's creation day to the last *complete* UTC day.
- Days with no candle (no trades) are filled: volume = 0, price = previous close.
  Without this, dead pools would look like they simply "stop" instead of dying.
- Peak = running max of daily CLOSE since creation (not HIGH: launch-candle wicks
  are often absurd and would make "down 90% from peak" trivially true), merged with
  HOURLY closes of the first 48h when available, so a same-day pump-and-rug is visible.
- Event time (primary, "onset") = the FIRST of the 3 qualifying days: the day the pool
  died. Because onset is only confirmed 2 days later, a pool counts for a horizon only if
  2 extra days after the horizon are observed. A "confirm" variant (event = end of the
  3rd day, when a claim could be triggered) is kept as a sensitivity check.
  First death is absorbing.
- Age index: day 0 = creation day (partial). "Survived a days" = not dead by end of day a.
- Right-censoring: a pool contributes to horizon h at age a only if day a+h is observed.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Iterable, Sequence

DAY = 86400
PRICE_DROP = 0.90
VOL_FLOOR_USD = 1_000.0
CONSEC_DAYS = 3

SURVIVAL_AGES = (1, 3, 7, 14, 30)
HORIZONS = (1, 7)
VOLUME_BUCKETS = (  # trailing-24h USD volume at the conditioning age
    ("<$1k", 0, 1e3),
    ("$1k-10k", 1e3, 1e4),
    ("$10k-100k", 1e4, 1e5),
    ("$100k-1M", 1e5, 1e6),
    (">=$1M", 1e6, math.inf),
)


@dataclass
class DailySeries:
    day0: int                       # unix ts of creation UTC day start
    close: list[float]
    volume: list[float]
    filled: list[bool]              # True where the day had no candle
    death_day: int | None = None    # day index when death is confirmed
    onset_day: int | None = None    # first of the 3 qualifying days
    abandon_onset_day: int | None = None   # context label: 3 days < $1k volume after a day >= $1k (no price rule)
    revived: bool = False           # volume >= floor on any day after death
    peak_close: float = 0.0
    day0_wick_ratio: float | None = None   # day-0 high / day-0 close (intraday rug diagnostic)
    n_candles: int = 0
    notes: list[str] = field(default_factory=list)

    @property
    def last_day(self) -> int:
        return len(self.close) - 1


def day_floor(ts: float) -> int:
    return int(ts // DAY * DAY)


def build_daily_series(candles: Iterable[Sequence[float]], created_at_ts: float,
                       now_ts: float, early_hourly: Iterable[Sequence[float]] | None = None
                       ) -> DailySeries | None:
    """candles: [ts, open, high, low, close, volume_usd] rows, any order.

    early_hourly: optional hourly candles (first ~48h) whose CLOSES feed the running peak.
    """
    day0 = day_floor(created_at_ts)
    last_complete = day_floor(now_ts) - DAY
    # Works for daily or hourly candles: per UTC day, close = latest candle's close,
    # volume = sum of candle volumes.
    latest: dict[int, tuple[float, float]] = {}   # day -> (ts, close)
    vol: dict[int, float] = {}
    high: dict[int, float] = {}
    n_candles = 0
    for row in candles:
        ts, _o, h, _l, c, v = (float(x) for x in row[:6])
        d = day_floor(ts)
        if d < day0 or d > last_complete:
            continue
        n_candles += 1
        if d not in latest or ts >= latest[d][0]:
            latest[d] = (ts, c)
        vol[d] = vol.get(d, 0.0) + v
        high[d] = max(high.get(d, 0.0), h)
    by_day = {d: (latest[d][1], vol[d]) for d in latest}
    if not by_day or last_complete < day0:
        return None
    first_candle_day = min(by_day)
    close, volume, filled = [], [], []
    last_close = None
    for d in range(day0, last_complete + DAY, DAY):
        if d in by_day:
            c, v = by_day[d]
            last_close = c
            close.append(c)
            volume.append(v)
            filled.append(False)
        else:
            # Before the first candle we have no price: use the first candle's close
            # (only relevant if history starts after creation; flagged in notes).
            close.append(last_close if last_close is not None else by_day[first_candle_day][0])
            volume.append(0.0)
            filled.append(True)
    s = DailySeries(day0=day0, close=close, volume=volume, filled=filled, n_candles=n_candles)
    if first_candle_day > day0 + DAY:
        s.notes.append(f"history starts {(first_candle_day - day0)//DAY}d after creation")
    if first_candle_day in high and by_day[first_candle_day][0] > 0:
        s.day0_wick_ratio = high[first_candle_day] / by_day[first_candle_day][0]
    early_peak: dict[int, float] = {}
    for row in early_hourly or ():
        ts, c = float(row[0]), float(row[4])
        i = (day_floor(ts) - day0) // DAY
        if 0 <= i < len(close):
            early_peak[i] = max(early_peak.get(i, 0.0), c)
    label_death(s, early_peak)
    return s


def label_death(s: DailySeries, early_peak: dict[int, float] | None = None) -> None:
    peak = 0.0
    run = 0
    early_peak = early_peak or {}
    was_active, arun = False, 0
    for i, v in enumerate(s.volume):
        if s.abandon_onset_day is None and was_active:
            arun = arun + 1 if v < VOL_FLOOR_USD else 0
            if arun >= CONSEC_DAYS:
                s.abandon_onset_day = i - CONSEC_DAYS + 1
        if v >= VOL_FLOOR_USD:
            was_active, arun = True, 0
    for i, (c, v) in enumerate(zip(s.close, s.volume)):
        peak = max(peak, c, early_peak.get(i, 0.0))
        cond = peak > 0 and c <= (1 - PRICE_DROP) * peak and v < VOL_FLOOR_USD
        run = run + 1 if cond else 0
        if run >= CONSEC_DAYS and s.death_day is None:
            s.death_day = i
            s.onset_day = i - CONSEC_DAYS + 1
    s.peak_close = peak
    if s.death_day is not None:
        s.revived = any(v >= VOL_FLOOR_USD for v in s.volume[s.death_day + 1:])


def volume_bucket(v: float) -> str:
    for name, lo, hi in VOLUME_BUCKETS:
        if lo <= v < hi:
            return name
    return VOLUME_BUCKETS[-1][0]


def wilson(k: float, n: float, z: float = 1.96) -> tuple[float, float]:
    if n <= 0:
        return (float("nan"), float("nan"))
    p = k / n
    den = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return (max(0.0, centre - half), min(1.0, centre + half))


@dataclass
class Cell:
    n: int = 0              # unweighted at-risk count (observable for the horizon)
    events: int = 0         # unweighted deaths within horizon
    w_n: float = 0.0        # weighted at-risk
    w_events: float = 0.0   # weighted deaths
    w_sq: float = 0.0       # sum of squared weights (Kish effective n)

    def add(self, died: bool, w: float) -> None:
        self.n += 1
        self.w_n += w
        self.w_sq += w * w
        if died:
            self.events += 1
            self.w_events += w

    @property
    def rate(self) -> float:
        return self.w_events / self.w_n if self.w_n else float("nan")

    @property
    def n_eff(self) -> float:
        return (self.w_n ** 2) / self.w_sq if self.w_sq else 0.0

    def ci(self) -> tuple[float, float]:
        ne = self.n_eff
        return wilson(self.rate * ne, ne) if ne else (float("nan"), float("nan"))

    def as_dict(self) -> dict:
        lo, hi = self.ci()
        return {"n": self.n, "deaths": self.events, "rate": self.rate, "n_eff": round(self.n_eff, 1),
                "ci95": [lo, hi]}


def conditional_rates(series: list[tuple[DailySeries, float]],
                      ages: Sequence[int] = SURVIVAL_AGES,
                      horizons: Sequence[int] = HORIZONS, event: str = "onset") -> dict:
    """series: list of (DailySeries, sampling weight).

    event="onset": death dated at the first qualifying day; needs CONSEC_DAYS-1 extra observed days.
    event="confirm": death dated at the end of the 3rd qualifying day (claim-trigger time).

    Returns {"overall": {age: {h: Cell}}, "by_volume": {age: {bucket: {h: Cell}}},
             "censored": {age: {h: count}}}
    """
    overall = {a: {h: Cell() for h in horizons} for a in ages}
    by_vol = {a: {b[0]: {h: Cell() for h in horizons} for b in VOLUME_BUCKETS} for a in ages}
    censored = {a: {h: 0 for h in horizons} for a in ages}
    dead_before = {a: 0 for a in ages}
    if event not in ("onset", "confirm", "abandon"):
        raise ValueError(event)
    lag = 0 if event == "confirm" else CONSEC_DAYS - 1
    for s, w in series:
        ev = {"onset": s.onset_day, "confirm": s.death_day, "abandon": s.abandon_onset_day}[event]
        for a in ages:
            if a > s.last_day:
                continue
            if ev is not None and ev <= a:
                dead_before[a] += 1
                continue  # already dead: not at risk
            bucket = volume_bucket(s.volume[a])
            for h in horizons:
                if a + h + lag > s.last_day:
                    censored[a][h] += 1
                    continue
                died = ev is not None and ev <= a + h
                overall[a][h].add(died, w)
                by_vol[a][bucket][h].add(died, w)
    return {"overall": overall, "by_volume": by_vol, "censored": censored, "dead_before": dead_before}


def rates_to_dict(out: dict) -> dict:
    """JSON-friendly version of conditional_rates() output (string keys, Cell -> dict)."""
    return {
        "overall": {str(a): {str(h): c.as_dict() for h, c in hs.items()} for a, hs in out["overall"].items()},
        "by_volume": {str(a): {b: {str(h): c.as_dict() for h, c in hs.items()} for b, hs in bs.items()}
                      for a, bs in out["by_volume"].items()},
        "censored": {str(a): {str(h): n for h, n in hs.items()} for a, hs in out["censored"].items()},
        "dead_before": {str(a): n for a, n in out["dead_before"].items()},
    }
