"""The board registry: every known board, with a tag that says whether it is in your field.

state/boards.csv columns: ats, slug, name, tag, tag_src, jobs, hits, status, last_ok
  tag      your industry tag (config [registry] industry), other, quiet (no open jobs),
           dead (board gone), aggregator (reposts other employers' jobs), or empty (not looked at)
  tag_src  override (your overrides file, always wins), blocklist, name (import-time guess
           from the company name), tagger (from the board's own jobs)
  status   the last sweep's answer: 200, 404, 429 or -1

`python -m jobscout boards import <dir>` fills it from the ats-companies/*.csv files of
https://github.com/kalil0321/ats-scrapers (CC0; columns name, slug, url). Every run then
updates the tags and status of the boards it swept.

Tiers pick which boards a run sweeps:
  daily   your board lists, the watch list, and registry boards with your industry tag
  weekly  daily plus quiet, untagged and erroring registry boards, so their tags stay fresh
  full    every registry board
In weekly and full, Workday boards are swept only when tagged or named like your field:
Workday allows about one request at a time, so all of its tenants would take many hours.
  watch   the watch list only
Dead boards are skipped except in full; aggregators are always skipped.
"""
import csv
import os
import re
import urllib.parse
from datetime import date
from pathlib import Path

from .ats import SUPPORTED
from .changelog import board_id

FIELDS = ["ats", "slug", "name", "tag", "tag_src", "jobs", "hits", "status", "last_ok"]
TIERS = ("daily", "weekly", "full", "watch")
SLOW = ("workday",)  # one board at a time with a pause: weekly and full take only tenants named like your field


def _rx(terms):
    terms = [t for t in terms or [] if t]
    return re.compile("|".join(f"(?:{t})" for t in terms), re.I) if terms else None


def key(ats, slug):
    return ats.lower(), board_id(slug)


def tier_for(name, today=None):
    """'auto' becomes full on the 1st of the month, weekly on Wednesdays and Sundays, daily
    otherwise. Twice a week, because the daily tier no longer sweeps registry Workday boards."""
    if name != "auto":
        return name
    today = today or date.today()
    return "full" if today.day == 1 else "weekly" if today.weekday() in (2, 6) else "daily"


class Tagger:
    """Cheap industry tagger: keyword counts over job titles, departments and text."""

    def __init__(self, rc):
        self.tag = rc["industry"]
        self.name_rx = _rx(rc["name_keywords"])
        self.text_rx = _rx(rc["text_keywords"])
        self.min_hits = rc["min_hits"]
        self.min_share = rc["min_share"]

    def name_hit(self, name):
        return bool(self.tag and self.name_rx and self.name_rx.search(name or ""))

    def classify(self, name, postings):
        """(tag, hits) for a board that answered 200."""
        if not postings:
            return "quiet", 0
        if not self.tag or not self.text_rx:
            return "other", 0
        hits = sum(1 for p in postings
                   if self.text_rx.search(" ".join((p.title, p.department, p.description[:3000]))))
        if hits >= self.min_hits or hits / len(postings) >= self.min_share or (self.name_hit(name) and hits >= 1):
            return self.tag, hits
        return "other", hits


def slug_from_csv(ats, row):
    """The board name this tool uses, from an ats-scrapers row (name, slug, url)."""
    url = (row.get("url") or "").strip()
    host = urllib.parse.urlparse(url).netloc.lower()
    if ats == "workday":
        parts = [p for p in urllib.parse.urlparse(url).path.split("/") if p]
        parts = [p for p in parts if not re.fullmatch(r"[a-z]{2}-[A-Za-z]{2}", p)]
        site = parts[0] if parts else (row.get("slug") or "").split("/", 1)[-1]
        return f"{host} {site}" if host and site else ""
    if ats in ("teamtailor", "icims"):
        return host
    return (row.get("slug") or "").strip()


def read_csv_lists(folder):
    """Yield (ats, slug, name) from <folder>/ats_<system>.csv or <folder>/<system>.csv files.
    Systems this tool cannot sweep are skipped."""
    for f in sorted(Path(folder).glob("*.csv")):
        ats = f.stem.lower().removeprefix("ats_")
        if ats not in SUPPORTED:
            continue
        with f.open(encoding="utf-8", errors="replace", newline="") as fh:
            for row in csv.DictReader(fh):
                slug = slug_from_csv(ats, row)
                if slug:
                    yield ats, slug, (row.get("name") or "").strip()


class Registry:
    def __init__(self, cfg, state_dir):
        from .config import resolve
        rc = cfg["registry"]
        self.path = Path(state_dir) / rc["file"]
        self.overrides_path = resolve(cfg, rc["overrides"])
        self.blocklist = {x.lower() for x in rc["blocklist"]}
        self.tagger = Tagger(rc)
        self.industry = rc["industry"]
        self.only_industry = rc["only_industry_boards"]
        self.rows = {}
        if self.path.exists():
            with self.path.open(encoding="utf-8", newline="") as fh:
                for r in csv.DictReader(fh):
                    self.rows[key(r["ats"], r["slug"])] = {k: r.get(k) or "" for k in FIELDS}
        self.apply_rules()

    def __len__(self):
        return len(self.rows)

    def row(self, ats, slug, name=""):
        r = self.rows.get(key(ats, slug))
        if r is None:
            r = self.rows[key(ats, slug)] = {k: "" for k in FIELDS}
            r.update(ats=ats.lower(), slug=slug, name=name or slug)
        return r

    def blocked(self, ats, slug, name=""):
        return any(x and x.lower() in self.blocklist for x in (name, slug, board_id(slug)))

    def apply_rules(self):
        """Overrides win, then the aggregator blocklist."""
        if self.overrides_path.exists():
            for line in self.overrides_path.read_text(encoding="utf-8").splitlines():
                line = line.split("#")[0].strip()
                parts = line.rsplit(None, 1)
                if len(parts) != 2 or len(parts[0].split(None, 1)) != 2:
                    continue
                ats, slug = parts[0].split(None, 1)
                r = self.row(ats, slug)
                r["tag"], r["tag_src"] = parts[1].lower(), "override"
        for r in self.rows.values():
            if r["tag_src"] != "override" and self.blocked(r["ats"], r["slug"], r["name"]):
                r["tag"], r["tag_src"] = "aggregator", "blocklist"

    def import_lists(self, folder):
        """Add boards from the CSV lists. Existing rows keep their tags and status."""
        added = 0
        for ats, slug, name in read_csv_lists(folder):
            if key(ats, slug) in self.rows:
                continue
            r = self.row(ats, slug, name)
            if self.tagger.name_hit(name):
                r["tag"], r["tag_src"] = self.industry, "name"
            added += 1
        self.apply_rules()
        return added

    def record(self, ats, slug, status, postings, today=None):
        """Update one board's row after a sweep."""
        r = self.row(ats, slug)
        r["status"] = str(status)
        if r["tag_src"] in ("override", "blocklist"):
            pass
        elif status == 404:
            r["tag"], r["tag_src"] = "dead", "sweep"
        elif status == 200:
            r["tag"], hits = self.tagger.classify(r["name"], postings)
            r["tag_src"], r["hits"] = "tagger", str(hits)
        if status == 200:
            r["jobs"], r["last_ok"] = str(len(postings)), today or date.today().isoformat()

    def in_industry(self, ats, slug):
        if not self.only_industry or not self.industry:
            return True
        r = self.rows.get(key(ats, slug))
        return bool(r) and r["tag"] == self.industry

    def pick(self, tier, own=(), watch=()):
        """Boards to sweep for a tier: a sorted list of (ats, slug). own = your board lists."""
        if tier not in TIERS:
            raise ValueError(f"unknown tier '{tier}' (use {', '.join(TIERS)} or auto)")
        out = {}
        for ats, slug in watch:
            out[key(ats, slug)] = (ats, slug)
        if tier != "watch":
            for ats, slug in own:
                out.setdefault(key(ats, slug), (ats, slug))
            for k, r in self.rows.items():
                if k in out or r["ats"] not in SUPPORTED or r["tag"] == "aggregator":
                    continue
                if r["tag"] == "dead" and tier != "full":
                    continue
                # With no industry set, "other" (a board that had open jobs) is the daily set.
                tagged = r["tag"] == (self.industry or "other")
                ok = tagged or tier == "full" or (
                    tier == "weekly" and (r["tag"] in ("quiet", "") or r["status"] not in ("200", "404")))
                if ok and not tagged and r["ats"] in SLOW and not self.tagger.name_hit(r["name"] or r["slug"]):
                    ok = False  # thousands of untagged Workday tenants would take many hours
                if ok and tier == "daily" and r["ats"] in SLOW:
                    # Registry Workday boards took 1.75 to 2.75 hours of a 2 to 3.6 hour sweep, with
                    # many 429s, for about a quarter of the new roles. Your own lists still run daily.
                    ok = False
                if ok:
                    out[k] = (r["ats"], r["slug"])
        blocked = [b for b in out.values() if self.blocked(b[0], b[1], (self.rows.get(key(*b)) or {}).get("name", ""))]
        return sorted(b for b in out.values() if b not in blocked)

    def counts(self):
        """{ats: {tag: n}} for `boards show`."""
        out = {}
        for r in self.rows.values():
            t = out.setdefault(r["ats"], {})
            tag = r["tag"] or "untagged"
            t[tag] = t.get(tag, 0) + 1
        return out

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=FIELDS, extrasaction="ignore")
            w.writeheader()
            for k in sorted(self.rows):
                w.writerow(self.rows[k])
        os.replace(tmp, self.path)
