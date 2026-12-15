"""The fishing log: one SQLite table, one row per event, the shape the proposal gives.

Event types follow the sportfishing funnel: raised, bite, hookup, catch (released or boated), lost.
The tally is counts per species per event type per day, the "3 raised, 2 bit, 1 released" the
captain wants at the dock. Undo and corrections land on the most recent matching event, and
undo never deletes: a row is marked, so the day's record stays whole. Setting a total by voice
("only three raised") adds an adjustment row for the difference rather than rewriting anything.

The control service opens the same file for the log page, where rows are reviewed and edited,
so the database runs in WAL mode and waits its turn rather than failing when both write.
"""

from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id        INTEGER PRIMARY KEY,
    at        REAL NOT NULL,          -- unix time
    day       TEXT NOT NULL,          -- local date, YYYY-MM-DD, for the tally
    lat       REAL, lon REAL, sog REAL, cog REAL, depth REAL, temp REAL,
    reporter  TEXT NOT NULL,          -- who said it
    event     TEXT NOT NULL,          -- raised, bite, hookup, catch, lost
    species   TEXT,
    count     INTEGER NOT NULL DEFAULT 1,
    spread    TEXT,                   -- left long, right long, shotgun, ...
    outcome   TEXT,                   -- catch: released or boated
    notes     TEXT,
    deleted   INTEGER NOT NULL DEFAULT 0,
    transcript TEXT,                  -- what was heard, for the record
    status    TEXT NOT NULL DEFAULT 'confirmed',  -- provisional until the minutes pass or the tracker agrees
    source    TEXT NOT NULL DEFAULT 'ask',        -- ask, spotter, page
    clip      TEXT                    -- the audio around a spotted call, relative to the clips folder
);
"""
# Columns added since the first file was made; an older file gets them on open.
ADDED_COLUMNS = (("status", "TEXT NOT NULL DEFAULT 'confirmed'"), ("source", "TEXT NOT NULL DEFAULT 'ask'"), ("clip", "TEXT"))

EVENT_SAID = {"raised": "raised", "bite": "bite", "hookup": "hookup", "catch": "caught", "lost": "lost"}
PLURAL = {"raised": "raised", "bite": "bites", "hookup": "hookups", "catch": "caught", "lost": "lost"}


@dataclass
class Event:
    id: int
    at: float
    reporter: str
    event: str
    species: Optional[str]
    count: int
    spread: Optional[str]
    outcome: Optional[str]
    lat: Optional[float]
    lon: Optional[float]
    notes: Optional[str] = None
    status: str = "confirmed"
    source: str = "ask"
    clip: Optional[str] = None

    def said(self) -> str:
        """How the assistant reads the entry back: "bite, sailfish, right long"."""
        parts = [self.event if self.event != "catch" else (self.outcome or "catch")]
        if self.count < 0:  # an adjustment row
            parts[0] = f"{-self.count} fewer {PLURAL[self.event]}"
        elif self.count > 1:
            parts[0] = f"{self.count} {PLURAL[self.event] if self.event != 'catch' else parts[0]}"
        if self.species:
            parts.append(self.species)
        if self.spread:
            parts.append(self.spread)
        return ", ".join(parts)


class FishLog:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=5)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA busy_timeout=5000")
        self.db.executescript(SCHEMA)
        have = {r["name"] for r in self.db.execute("PRAGMA table_info(events)").fetchall()}
        for name, kind in ADDED_COLUMNS:
            if name not in have:
                self.db.execute(f"ALTER TABLE events ADD COLUMN {name} {kind}")
        self.db.commit()

    @staticmethod
    def day(at: float) -> str:
        return time.strftime("%Y-%m-%d", time.localtime(at))

    def add(self, reporter: str, event: str, species: Optional[str], count: Optional[int], spread: Optional[str],
            outcome: Optional[str], transcript: str, position: Optional[dict] = None, notes: Optional[str] = None,
            status: str = "confirmed", source: str = "ask", clip: Optional[str] = None, at: Optional[float] = None) -> Event:
        at = at or time.time()
        pos = position or {}
        cur = self.db.execute(
            "INSERT INTO events (at, day, lat, lon, sog, cog, depth, temp, reporter, event, species, count, spread, outcome,"
            " notes, transcript, status, source, clip) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (at, self.day(at), pos.get("lat"), pos.get("lon"), pos.get("sog"), pos.get("cog"), pos.get("depth"),
             pos.get("temp"), reporter, event, species, count if count is not None else 1, spread, outcome, notes, transcript,
             status, source, clip),
        )
        self.db.commit()
        return self.get(cur.lastrowid)

    def since(self, seconds: float, events: tuple[str, ...] = ()) -> list[Event]:
        """Live entries of these kinds in the last seconds, oldest first."""
        rows = self.db.execute("SELECT * FROM events WHERE deleted = 0 AND at >= ? ORDER BY at", (time.time() - seconds,)).fetchall()
        return [self._event(r) for r in rows if not events or r["event"] in events]

    def confirm(self, event_id: int, note: Optional[str] = None, position: Optional[dict] = None) -> Optional[Event]:
        """The tracker agreed: the entry stands, with how it was confirmed noted, and a position if it had none."""
        ev = self.get(event_id)
        if ev is None:
            return None
        notes = ev.notes
        if note:
            notes = f"{ev.notes}; {note}" if ev.notes else note
        self.db.execute("UPDATE events SET status = 'confirmed', notes = ? WHERE id = ?", (notes, event_id))
        if position and ev.lat is None:
            self.db.execute("UPDATE events SET lat = ?, lon = ? WHERE id = ?", (position.get("lat"), position.get("lon"), event_id))
        self.db.commit()
        return self.get(event_id)

    def confirm_older_than(self, seconds: float) -> list[Event]:
        """Provisional entries that have stood uncorrected this long become confirmed."""
        rows = self.db.execute("SELECT * FROM events WHERE status = 'provisional' AND deleted = 0 AND at < ?",
                               (time.time() - seconds,)).fetchall()
        if rows:
            self.db.execute("UPDATE events SET status = 'confirmed' WHERE status = 'provisional' AND deleted = 0 AND at < ?",
                            (time.time() - seconds,))
            self.db.commit()
        return [self._event(r) for r in rows]

    def set_clip(self, event_id: int, clip: Optional[str]) -> None:
        self.db.execute("UPDATE events SET clip = ? WHERE id = ?", (clip, event_id))
        self.db.commit()

    def total(self, event: str, species: Optional[str] = None, day: Optional[str] = None) -> int:
        """Today's total for one event type, and one species when given."""
        clauses, args = ["deleted = 0", "day = ?", "event = ?"], [day or self.day(time.time()), event]
        if species:
            clauses.append("species = ?"); args.append(species)
        row = self.db.execute(f"SELECT COALESCE(SUM(count), 0) AS n FROM events WHERE {' AND '.join(clauses)}", args).fetchone()
        return int(row["n"])

    def set_total(self, reporter: str, event: str, species: Optional[str], total: int, transcript: str,
                  position: Optional[dict] = None) -> tuple[int, int]:
        """Brings the day's total to `total` with an adjustment row for the difference. Returns (before, after).

        Nothing already logged is rewritten: the log page shows the adjustment as a row of its own,
        which can be edited or undone like any other.
        """
        before = self.total(event, species)
        if total != before:
            self.add(reporter, event, species, total - before, None, None, transcript, position,
                     notes=f"count set to {total}, was {before}")
        return before, total

    def get(self, event_id: int) -> Optional[Event]:
        return self._event(self.db.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone())

    @staticmethod
    def _event(row) -> Event:
        return Event(id=row["id"], at=row["at"], reporter=row["reporter"], event=row["event"], species=row["species"],
                     count=row["count"], spread=row["spread"], outcome=row["outcome"], lat=row["lat"], lon=row["lon"],
                     notes=row["notes"], status=row["status"], source=row["source"], clip=row["clip"])

    def latest(self, reporter: Optional[str] = None, event: Optional[str] = None, species: Optional[str] = None,
               within: float = 12 * 3600) -> Optional[Event]:
        """The most recent live event, by the reporter when given and one exists, else anyone's."""
        clauses, args = ["deleted = 0", "at > ?"], [time.time() - within]
        if event:
            clauses.append("event = ?"); args.append(event)
        if species:
            clauses.append("species = ?"); args.append(species)
        if reporter:
            row = self.db.execute(f"SELECT * FROM events WHERE {' AND '.join(clauses + ['reporter = ?'])} ORDER BY at DESC LIMIT 1",
                                  args + [reporter]).fetchone()
            if row:
                return self._event(row)
        row = self.db.execute(f"SELECT * FROM events WHERE {' AND '.join(clauses)} ORDER BY at DESC LIMIT 1", args).fetchone()
        return self._event(row) if row else None

    def undo(self, reporter: str) -> Optional[Event]:
        """Marks the most recent event, the reporter's own when they have one in the last minute."""
        ev = self.latest(reporter, within=60) or self.latest(reporter)
        if ev:
            self.db.execute("UPDATE events SET deleted = 1 WHERE id = ?", (ev.id,))
            self.db.commit()
        return ev

    def correct(self, reporter: str, event: Optional[str], species: Optional[str], count: Optional[int],
                spread: Optional[str]) -> Optional[Event]:
        ev = self.latest(reporter)
        if not ev:
            return None
        sets, args = [], []
        if event:
            sets.append("event = ?"); args.append(event)
            if event == "catch":
                sets.append("outcome = COALESCE(outcome, 'released')")
        if species:
            sets.append("species = ?"); args.append(species)
        if count:
            sets.append("count = ?"); args.append(count)
        if spread:
            sets.append("spread = ?"); args.append(spread)
        if sets:
            self.db.execute(f"UPDATE events SET {', '.join(sets)} WHERE id = ?", args + [ev.id])
            self.db.commit()
        return self.get(ev.id)

    def tally(self, day: Optional[str] = None) -> dict:
        """Counts per event type, and per species, for the day."""
        day = day or self.day(time.time())
        rows = self.db.execute("SELECT event, species, SUM(count) AS n FROM events WHERE deleted = 0 AND day = ?"
                               " GROUP BY event, species", (day,)).fetchall()
        by_event: dict[str, int] = {}
        by_species: dict[str, int] = {}
        for row in rows:
            by_event[row["event"]] = by_event.get(row["event"], 0) + row["n"]
            if row["species"]:
                by_species[row["species"]] = by_species.get(row["species"], 0) + row["n"]
        return {"day": day, "events": by_event, "species": by_species}

    def tally_said(self, day: Optional[str] = None) -> str:
        t = self.tally(day)
        if not t["events"]:
            return "Nothing logged today."
        order = ("raised", "bite", "hookup", "catch", "lost")
        parts = [f"{t['events'][e]} {PLURAL[e] if t['events'][e] != 1 or e in ('raised', 'lost') else EVENT_SAID[e]}"
                 for e in order if e in t["events"]]
        said = "Today: " + ", ".join(parts) + "."
        if t["species"]:
            said += " " + ", ".join(f"{s} {n}" for s, n in sorted(t["species"].items(), key=lambda x: -x[1])) + "."
        return said

    # MARK: - The log page

    def days(self) -> list[str]:
        """Every day with an entry, newest first."""
        return [r["day"] for r in self.db.execute("SELECT DISTINCT day FROM events ORDER BY day DESC").fetchall()]

    def list_day(self, day: Optional[str] = None) -> list[dict]:
        """Every row of the day, marked ones included, oldest first, as plain dicts for the page."""
        rows = self.db.execute("SELECT * FROM events WHERE day = ? ORDER BY at", (day or self.day(time.time()),)).fetchall()
        return [dict(r) for r in rows]

    EDITABLE = ("event", "species", "count", "spread", "outcome", "notes")

    def edit(self, event_id: int, fields: dict) -> Optional[dict]:
        """Changes the editable columns of one row from the page. Unknown keys are ignored."""
        sets = [f"{k} = ?" for k in self.EDITABLE if k in fields]
        args = [fields[k] for k in self.EDITABLE if k in fields]
        if sets:
            self.db.execute(f"UPDATE events SET {', '.join(sets)} WHERE id = ?", args + [event_id])
            self.db.commit()
        row = self.db.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
        return dict(row) if row else None

    def set_deleted(self, event_id: int, deleted: bool) -> Optional[dict]:
        self.db.execute("UPDATE events SET deleted = ? WHERE id = ?", (1 if deleted else 0, event_id))
        self.db.commit()
        row = self.db.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
        return dict(row) if row else None

    def today_for_context(self, limit: int = 12) -> list[str]:
        """The day's entries as short lines, for the model's state block."""
        rows = self.db.execute("SELECT * FROM events WHERE deleted = 0 AND day = ? ORDER BY at DESC LIMIT ?",
                               (self.day(time.time()), limit)).fetchall()
        return [f"{time.strftime('%H:%M', time.localtime(r['at']))} {self._event(r).said()} ({r['reporter']})" for r in rows]
