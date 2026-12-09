"""The change log: one snapshot of job IDs per board, so a run looks only at jobs that are new
since the last run.

state/snapshots/<ats>.jsonl holds one line per board:
    {"board": ..., "checked": "YYYY-MM-DD", "jobs": {id: [title, url]}, "missing": {id: misses}}

Rules, learned from two full sweeps of about 14,000 boards ten minutes apart:
- Compare by job ID, never by date. Ashby resets publishedAt when a job is republished.
- A 429 or network error keeps the board's last snapshot. It is "unknown", never "empty".
  Almost every Greenhouse change between the two sweeps was a 429 flip, not a real change.
- A job counts as removed only after MISSES sweeps in a row without it. Boards drop and
  re-add postings between calls, so a job that comes back inside that window is not new.
- The first look at a board reports its jobs like any run (the age filter still applies),
  except with seed_only (the watch list), where a first look saves a starting point silently.
"""
import json
import os
import urllib.parse
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from .dedup import norm

MISSES = 2
# A role posted and closed RELIST_MIN or more times on one board inside RELIST_DAYS is a
# standing repost (an evergreen opening), not a real new role. One earlier closing is a note.
RELIST_MIN, RELIST_DAYS = 2, 180


def board_id(board):
    """One spelling per board: 'Hippocratic%20AI' and 'hippocratic ai' are the same board."""
    return urllib.parse.unquote(board).strip().lower()


@dataclass
class Change:
    status: int
    first: bool = False           # no snapshot before this sweep
    new: list = field(default_factory=list)       # Posting objects not in the last snapshot
    removed: list = field(default_factory=list)   # (job_id, title, url) gone for MISSES sweeps

    @property
    def unknown(self):
        return self.status != 200


class ChangeLog:
    def __init__(self, state_dir):
        self.dir = Path(state_dir) / "snapshots"
        self.snaps = {}  # ats -> {board_id: snapshot}

    def _load(self, ats):
        if ats not in self.snaps:
            snap = {}
            p = self.dir / f"{ats}.jsonl"
            if p.exists():
                for line in p.read_text(encoding="utf-8").splitlines():
                    if line.strip():
                        b = json.loads(line)
                        snap[b["board"]] = b
            self.snaps[ats] = snap
        return self.snaps[ats]

    def known(self, ats, board):
        return board_id(board) in self._load(ats)

    def update(self, ats, board, status, postings, seed_only=False, today=None):
        """Record one board's sweep. Returns a Change with the new postings and removed jobs."""
        if status != 200:
            return Change(status)  # keep the last snapshot untouched
        snap = self._load(ats)
        bid = board_id(board)
        prev = snap.get(bid)
        old = (prev or {}).get("jobs", {})
        missing = (prev or {}).get("missing", {})
        cur = {}
        for p in postings:
            if p.job_id and p.job_id not in cur:
                cur[p.job_id] = p
        ch = Change(200, first=prev is None)
        still_missing = {}
        for jid, (title, url) in old.items():
            if jid in cur:
                continue
            n = missing.get(jid, 0) + 1
            if n >= MISSES:
                ch.removed.append((jid, title, url))
            else:
                still_missing[jid] = n
        if not (ch.first and seed_only):
            ch.new = [p for jid, p in cur.items() if jid not in old]
        jobs = {jid: [p.title, p.url] for jid, p in cur.items()}
        for jid in still_missing:
            jobs[jid] = old[jid]
        snap[bid] = {"board": bid, "checked": today or date.today().isoformat(), "jobs": jobs,
                     "missing": still_missing}
        return ch

    def forget(self, p):
        """Drop one job from its board's snapshot, so the next run sees it as new again. Used for
        jobs this run could not look at (over the max_candidates cap)."""
        b = self._load(p.ats).get(board_id(p.board))
        if b:
            b["jobs"].pop(p.job_id, None)
            b["missing"].pop(p.job_id, None)

    def save(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        for ats, snap in self.snaps.items():
            p = self.dir / f"{ats}.jsonl"
            tmp = p.with_suffix(".tmp")
            with tmp.open("w", encoding="utf-8", newline="\n") as f:
                for bid in sorted(snap):
                    f.write(json.dumps(snap[bid], ensure_ascii=False) + "\n")
            os.replace(tmp, p)


class History:
    """state/history.jsonl: one line per closed job whose title passed your title rules,
    {"ats", "board", "key", "id", "closed"}. Some employers repost the same role every month
    or two under a new job ID. The change log sees each repost as new, and the sent list
    misses it when the earlier copy was never sent. This history catches it by board and title."""

    def __init__(self, state_dir):
        self.path = Path(state_dir) / "history.jsonl"
        self.rows = {}   # (ats, board_id, title key) -> {job_id: closed date}
        self.added = []
        if self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    e = json.loads(line)
                    self.rows.setdefault((e["ats"], e["board"], e["key"]), {})[e["id"]] = e["closed"]

    def closed(self, ats, board, job_id, title, today=None):
        e = {"ats": ats, "board": board_id(board), "key": norm(title), "id": job_id,
             "closed": today or date.today().isoformat()}
        self.rows.setdefault((e["ats"], e["board"], e["key"]), {})[job_id] = e["closed"]
        self.added.append(e)

    def prior(self, ats, board, title, job_id, today=None):
        """Dates this title closed on this board inside RELIST_DAYS, under other job IDs."""
        today = date.fromisoformat(today) if today else date.today()
        got = self.rows.get((ats, board_id(board), norm(title)), {})
        return sorted(d for jid, d in got.items()
                      if jid != job_id and (today - date.fromisoformat(d)).days <= RELIST_DAYS)

    def save(self):
        if self.added:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8", newline="\n") as f:
                f.writelines(json.dumps(e, ensure_ascii=False) + "\n" for e in self.added)
            self.added = []
