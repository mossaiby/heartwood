"""One SQLite file: the current definitions, and a log of every change.

The log is only ever appended to; undo adds an entry too. Each entry holds the definitions
before and after, so any past state can be rebuilt from the log alone.
"""
from __future__ import annotations

import json
import sqlite3
import time

from .graph import Program, from_json, to_json

_SCHEMA = """
CREATE TABLE IF NOT EXISTS defs (id INTEGER PRIMARY KEY, json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS log (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    time REAL NOT NULL,
    kind TEXT NOT NULL,        -- 'edit' or 'undo'
    undoes INTEGER,            -- for 'undo': the entry it reverts
    note TEXT NOT NULL,        -- free JSON, such as the edit as the agent wrote it
    changes TEXT NOT NULL,     -- [[id, before or null, after or null], ...]
    next_id INTEGER NOT NULL
);
CREATE TRIGGER IF NOT EXISTS log_no_update BEFORE UPDATE ON log BEGIN SELECT RAISE(ABORT, 'log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS log_no_delete BEFORE DELETE ON log BEGIN SELECT RAISE(ABORT, 'log is append-only'); END;
"""


def _dump(d) -> str:
    return json.dumps(to_json(d), separators=(",", ":"), ensure_ascii=False)


class Store:
    def __init__(self, path: str = ":memory:"):
        self.db = sqlite3.connect(path)
        self.db.executescript(_SCHEMA)

    def close(self) -> None:
        self.db.close()

    def _state(self) -> dict[int, str]:
        return dict(self.db.execute("SELECT id, json FROM defs"))

    def _next_id(self) -> int:
        row = self.db.execute("SELECT next_id FROM log ORDER BY seq DESC LIMIT 1").fetchone()
        return row[0] if row else 1

    def load(self) -> Program:
        return self._program(self._state(), self._next_id())

    @staticmethod
    def _program(state: dict[int, str], next_id: int) -> Program:
        return Program({i: from_json(json.loads(state[i])) for i in sorted(state)}, next_id)

    def _append(self, kind: str, changes: list, next_id: int, note, undoes: int | None = None) -> int:
        with self.db:  # one transaction: all of it or nothing
            for i, _, after in changes:
                if after is None:
                    self.db.execute("DELETE FROM defs WHERE id = ?", (i,))
                else:
                    self.db.execute("INSERT OR REPLACE INTO defs VALUES (?, ?)", (i, after))
            cur = self.db.execute(
                "INSERT INTO log (time, kind, undoes, note, changes, next_id) VALUES (?, ?, ?, ?, ?, ?)",
                (time.time(), kind, undoes, json.dumps(note), json.dumps(changes), next_id))
        return cur.lastrowid

    def commit(self, p: Program, note=None) -> int | None:
        """Record the difference from the last state. Returns the log entry, or None if nothing changed."""
        old = self._state()
        new = {i: _dump(d) for i, d in p.defs.items()}
        changes = [[i, old.get(i), new.get(i)] for i in sorted({*old, *new}) if old.get(i) != new.get(i)]
        return self._append("edit", changes, p.next_id, note) if changes else None

    def undo(self) -> int | None:
        """Revert the latest edit that is not reverted yet. Returns the new log entry, or None.

        A restored definition gets a new revision, so edits based on either older one stay refused.
        """
        row = self.db.execute(
            "SELECT seq, changes FROM log WHERE kind = 'edit'"
            " AND seq NOT IN (SELECT undoes FROM log WHERE kind = 'undo') ORDER BY seq DESC LIMIT 1").fetchone()
        if not row:
            return None
        seq, changes = row[0], json.loads(row[1])
        now = self._state()
        reverse = []
        for i, before, after in changes:
            if before is not None:
                j = json.loads(before)
                j["rev"] = max(json.loads(x)["rev"] for x in (before, after, now.get(i)) if x) + 1
                # handles and member IDs used since then must not be reused either
                for k in ("next_h", "next_m"):
                    j[k] = max(json.loads(x)[k] for x in (before, after, now.get(i)) if x)
                before = json.dumps(j, separators=(",", ":"), ensure_ascii=False)
            reverse.append([i, now.get(i), before])
        return self._append("undo", reverse, self._next_id(), None, seq)

    def history(self) -> list[dict]:
        rows = self.db.execute("SELECT seq, kind, undoes, note, changes FROM log ORDER BY seq")
        return [{"seq": s, "kind": k, "undoes": u, "note": json.loads(n), "defs": [c[0] for c in json.loads(ch)]}
                for s, k, u, n, ch in rows]

    def replay(self, seq: int | None = None) -> Program:
        """The program after entry `seq` (default: the last), rebuilt from the log alone."""
        state: dict[int, str] = {}
        next_id = 1
        for changes, next_id in self.db.execute(
                "SELECT changes, next_id FROM log WHERE ? IS NULL OR seq <= ? ORDER BY seq", (seq, seq)):
            for i, before, after in json.loads(changes):
                if state.get(i) != before:
                    raise ValueError(f"the log is inconsistent at definition {i}")
                if after is None:
                    del state[i]
                else:
                    state[i] = after
        return self._program(state, next_id)
