"""Grow the watch list from the companies you actually pursue.

  python -m jobscout lookalikes seeds                      companies due a lookalike search
  python -m jobscout lookalikes add "<seed>" "<Company>" ...  add their boards to the watch list
  python -m jobscout lookalikes expire                     drop lookalikes that stayed quiet

Seeds: a company where you have an interview, or 2 or more applications in 60 days
(state/applied.csv). Finding the lookalikes (competitors, companies with the same investors)
is up to you or your own search step: this module only resolves names it is given.

Add: a name must match a registry board (state/boards.csv) that is not tagged dead,
aggregator or outside your industry. No match is printed as NOT_FOUND and never guessed.
Entries go to state/watch-lookalike.txt, next to your own [boards] watch list, which this
never edits. The whole watch list is capped ([lookalikes] cap, 80), because each board costs
one request per watch poll. A lookalike with no sent role in expire_days (60) is dropped.
"""
import re
from datetime import date

from .dedup import board_slug, norm_company

DEFAULTS = {"cap": 80, "seeds_per_run": 5, "research_days": 56, "expire_days": 60}
FILE = "watch-lookalike.txt"
SEARCHED = "lookalike-searched.txt"


def read_lines(path):
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def entries(state_dir):
    """(ats, slug, seed, added) for each line of state/watch-lookalike.txt."""
    out = []
    for line in read_lines(state_dir / FILE):
        m = re.match(r"(\S+)\s+(.+?)\s+#\s*lookalike of (.+?), (\d{4}-\d\d-\d\d)", line)
        if m:
            out.append((m.group(1).lower(), m.group(2), m.group(3), m.group(4)))
    return out


def seeds(applied, state_dir, opts=None, today=None):
    o = dict(DEFAULTS, **(opts or {}))
    today = today or date.today()
    by = {}
    for a in applied:
        st = (a.get("status") or "").lower()
        if st.startswith(("skipped", "blocked", "not submitted")):
            continue
        try:
            d = date.fromisoformat((a.get("date") or "")[:10])
        except ValueError:
            continue
        c = by.setdefault(norm_company(a.get("company")), {"name": a.get("company"), "recent": 0,
                                                          "interview": False, "last": d})
        c["recent"] += (today - d).days < 60
        c["interview"] |= "interview" in st
        c["last"] = max(c["last"], d)
    done = {}
    for line in read_lines(state_dir / SEARCHED):
        p = line.split("|", 1)
        if len(p) == 2:
            done[norm_company(p[1])] = date.fromisoformat(p[0].strip())
    due = [c for k, c in by.items() if k and (c["interview"] or c["recent"] >= 2)
           and (k not in done or (today - done[k]).days >= o["research_days"])]
    due.sort(key=lambda c: (not c["interview"], -c["recent"], -c["last"].toordinal()))
    return [c["name"] for c in due[:o["seeds_per_run"]]]


def resolve(name, reg):
    """(usable rows, all matching rows) for a company name, best first."""
    n = norm_company(name)
    if len(n) < 3:
        return [], []
    hits = [r for r in reg.rows.values() if n in (norm_company(r["name"]), norm_company(r["slug"]))]
    bad = {"dead", "aggregator"}
    if reg.industry:
        bad.add("other")  # a board tagged outside your industry
    ok = [r for r in hits if r["tag"] not in bad]
    ok.sort(key=lambda r: (r["tag"] != (reg.industry or "other"), r["tag"] == "quiet"))
    return ok, hits


def add(seed, names, reg, state_dir, watch, opts=None, today=None):
    """watch: the boards already watched, as (ats, slug). Returns one result line per name."""
    o = dict(DEFAULTS, **(opts or {}))
    today = (today or date.today()).isoformat()
    have = {(a.lower(), s.lower()) for a, s in watch} | {(a, s.lower()) for a, s, _, _ in entries(state_dir)}
    out, new = [], []
    for name in names:
        ok, hits = resolve(name, reg)
        if not hits:
            out.append(f"NOT_FOUND {name}")
        elif not ok:
            out.append(f"REFUSED {name} :: " + ", ".join(f"{r['ats']} {r['slug']} tagged {r['tag']}" for r in hits[:3]))
        else:
            r = ok[0]
            k = (r["ats"], r["slug"].lower())
            if k in have:
                out.append(f"ALREADY {name} :: {r['ats']} {r['slug']}")
            elif len(have) >= o["cap"]:
                out.append(f"CAP {name} :: the watch list already has {o['cap']} boards")
            else:
                have.add(k)
                new.append(f"{r['ats']} {r['slug']}  # lookalike of {seed}, {today}")
                out.append(f"ADDED {name} :: {r['ats']} {r['slug']}")
    state_dir.mkdir(parents=True, exist_ok=True)
    if new:
        with (state_dir / FILE).open("a", encoding="utf-8") as f:
            f.write("\n".join(new) + "\n")
    with (state_dir / SEARCHED).open("a", encoding="utf-8") as f:
        f.write(f"{today} | {seed}\n")
    return out


def expire(state_dir, sent_urls_by_day, opts=None, today=None):
    """sent_urls_by_day: [(date_iso, url)] from the sent ledger. Returns the dropped lines."""
    o = dict(DEFAULTS, **(opts or {}))
    today = today or date.today()
    last_hit = {}
    for day, url in sent_urls_by_day:
        s = board_slug(url).lower()
        last_hit[s] = max(last_hit.get(s, ""), day)
    keep, dropped = [], []
    for line in read_lines(state_dir / FILE):
        m = re.match(r"(\S+)\s+(.+?)\s+#.*?(\d{4}-\d\d-\d\d)", line)
        if not m:
            keep.append(line)
            continue
        last = max(m.group(3), last_hit.get(m.group(2).lower(), ""))
        (dropped if (today - date.fromisoformat(last)).days >= o["expire_days"] else keep).append(line)
    if dropped:
        (state_dir / FILE).write_text("\n".join(keep) + ("\n" if keep else ""), encoding="utf-8")
    return dropped
