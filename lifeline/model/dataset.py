"""Pool-day units from data/lifeline.db for fitting and calibration."""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone

import numpy as np

DAY = 86400
SPLIT_TS = int(datetime(2026, 11, 15, tzinfo=timezone.utc).timestamp())       # test starts here
TEST_END_TS = int(datetime(2026, 12, 12, tzinfo=timezone.utc).timestamp())    # test days < Dec 12


@dataclass
class Units:
    pool: np.ndarray        # int pool index
    day: np.ndarray         # UTC day index (unix // 86400)
    hours: np.ndarray       # qualifying hours in the day
    age_b: np.ndarray
    vol_b: np.ndarray
    events: np.ndarray      # distinct events dated in this pool-day
    book_hit: np.ndarray    # 1 if a cover bought at the day's first qualifying hour pays
    pool_names: list[str]

    def __len__(self) -> int:
        return len(self.day)

    @property
    def pool_days(self) -> np.ndarray:
        return self.hours / 24.0

    def subset(self, mask: np.ndarray) -> "Units":
        return Units(self.pool[mask], self.day[mask], self.hours[mask], self.age_b[mask], self.vol_b[mask],
                     self.events[mask], self.book_hit[mask], self.pool_names)


def load_units(con: sqlite3.Connection, long_tail_only: bool = True) -> Units:
    where = "WHERE p.token_class = 'longtail'" if long_tail_only else ""
    rows = con.execute(
        "SELECT x.pool, x.day, x.hours, x.age_b, x.vol_b, x.events, x.book_hit FROM exposure x"
        f" JOIN pools p ON p.address = x.pool {where} ORDER BY x.pool, x.day").fetchall()
    names = sorted({r[0] for r in rows})
    idx = {n: i for i, n in enumerate(names)}
    a = np.array([[idx[r[0]], r[1], r[2], r[3], r[4], r[5], r[6]] for r in rows], dtype=np.int64).reshape(-1, 7)
    return Units(a[:, 0], a[:, 1], a[:, 2].astype(float), a[:, 3], a[:, 4], a[:, 5], a[:, 6], names)


def train_mask(u: Units, split_ts: int = SPLIT_TS) -> np.ndarray:
    """Pool-days whose every 24 h window ended before the split (day start + 48 h <= split)."""
    return u.day * DAY + 2 * DAY <= split_ts


def test_mask(u: Units, split_ts: int = SPLIT_TS, end_ts: int = TEST_END_TS) -> np.ndarray:
    return (u.day * DAY >= split_ts) & (u.day * DAY < end_ts)


def cell_counts(u: Units, n_age: int = 4, n_vol: int = 3) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(events k, pool-days n, distinct pools) per (age, vol) cell."""
    k = np.zeros((n_age, n_vol))
    n = np.zeros((n_age, n_vol))
    pools = np.zeros((n_age, n_vol))
    ok = (u.age_b >= 0) & (u.vol_b >= 0)
    np.add.at(k, (u.age_b[ok], u.vol_b[ok]), u.events[ok])
    np.add.at(n, (u.age_b[ok], u.vol_b[ok]), u.pool_days[ok])
    for a in range(n_age):
        for v in range(n_vol):
            m = ok & (u.age_b == a) & (u.vol_b == v)
            pools[a, v] = len(np.unique(u.pool[m]))
    return k, n, pools
