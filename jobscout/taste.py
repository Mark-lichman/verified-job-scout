"""Learn from the roles you skip. Nothing here changes a filter: it only reports and proposes.

Log a skip with `python -m jobscout skip <url> "<reason>"`. It goes into state/applied.csv
with the status "skipped: <reason>", so the role never comes back.

- Concern terms: a word from "requires ..." reasons that appears in 2 or more skips. A new
  posting that asks for one loses `penalty` points and gets a Concern line. It is never dropped.
- Review (`python -m jobscout taste --review`): at most `max_proposals` title words you skip
  clearly more often than you apply to, each with its evidence, how to accept it and how to
  undo it. You make each change yourself in config.toml.
"""
import re
from collections import Counter, defaultdict

CODES = [  # first match wins
    ("company", r"already applied|one (role|app)|interviewing|same req|repost|too big|too large|second role"),
    ("pay", r"\bcomp\b|\bpay\b|floor|salary|straddles|\$\d"),
    ("location", r"onsite|on-site|in-office|relocat|hybrid|eligib|commute"),
    ("license", r"licens|\brn\b|\bmd\b|board cert"),
    ("industry", r"not (my|our) industry|non-?health|outside"),
    ("requirement", r"requires|required|depth|gap|expertise|hands-on"),
    ("title", r"role type|wrong title|growth role|not a .* role"),
    ("not-interested", r"not interested"),
]
ASKS = re.compile(r"requires|required|depth|gap|expertise|licens|hands-on", re.I)
STOP = set("""requires required require and or the a an of in on to for with incl including yrs years year
experience plus leading lead led direct deep depth having built expertise gap gaps also not hands senior
multi level layer function workflow workflows platform platforms products product team teams global data
us pm ops""".split())
TITLE_GENERIC = set("""senior sr staff principal lead director head vp vice president of product products
manager management pm and the a technical group associate remote us usa""".split())


def is_skip(status):
    return (status or "").lower().startswith("skipped")


def reason_of(status):
    return re.sub(r"^skipped\s*[:(-]?\s*", "", status or "", flags=re.I).rstrip(")").strip()


def code(reason):
    r = (reason or "").lower()
    if not r.strip():
        return "no-reason"
    for name, rx in CODES:
        if re.search(rx, r):
            return name
    return "other"


def terms(reason):
    out = set()
    for w in re.findall(r"[A-Za-z][A-Za-z+/&-]+", re.split(r";", reason)[0]):
        for part in w.split("/"):
            t = part.lower().strip("-&")
            if len(t) >= 2 and t not in STOP:
                out.add(part if part.isupper() and len(part) <= 6 else t)
    return out


def split(applied_rows):
    """(skips, applications) from state/applied.csv rows."""
    skips, apps = [], []
    for a in applied_rows:
        if is_skip(a.get("status")):
            r = reason_of(a.get("status"))
            skips.append(dict(a, reason=r, code=code(r)))
        else:
            apps.append(a)
    return skips, apps


def concerns(skips, min_n=2):
    """[(phrase, [skips])]. Terms that always appear together are one phrase."""
    seen = defaultdict(list)
    for i, s in enumerate(skips):
        if s["code"] not in ("company", "no-reason") and ASKS.search(s["reason"]):
            for t in terms(s["reason"]):
                seen[t].append(i)
    groups = defaultdict(list)
    for t, ids in seen.items():
        if len(ids) >= min_n:
            groups[tuple(ids)].append(t)
    out = []
    for ids, ts in groups.items():
        first = skips[ids[0]]["reason"].lower()
        ts.sort(key=lambda t: first.find(t.lower()))
        out.append((" ".join(ts), [skips[i] for i in ids]))
    return sorted(out, key=lambda x: -len(x[1]))


def title_words(title):
    return {w for w in re.findall(r"[a-z]+", (title or "").lower()) if w not in TITLE_GENERIC and len(w) > 2}


def proposals(skips, apps, limit=3):
    """Title words skipped at least twice and more than twice as often as applied to."""
    s_count, a_count, ev = Counter(), Counter(), defaultdict(list)
    for s in skips:
        if s["code"] in ("title", "not-interested", "no-reason", "requirement", "industry"):
            for w in title_words(s.get("title")):
                s_count[w] += 1
                ev[w].append(s)
    for a in apps:
        for w in title_words(a.get("title")):
            a_count[w] += 1
    out = [(w, n, a_count[w], ev[w]) for w, n in s_count.most_common() if n >= 2 and n > 2 * a_count[w]]
    return out[:limit]


def apply_concerns(postings, skips, penalty=15):
    """Cut the score of a posting that asks for a concern term. Never drops one."""
    found = concerns(skips)
    for p in postings:
        text = f"{p.title} {p.description or ''}".lower()
        for phrase, ev in found:
            if all(re.search(rf"\b{re.escape(t.lower())}\b", text) for t in phrase.split()):
                if p.extra.get("score") is not None:
                    p.extra["score"] = max(0, p.extra["score"] - penalty)
                note = f"You skipped {len(ev)} roles asking for {phrase}."
                p.extra["concern"] = (p.extra.get("concern", "") + " " + note).strip()
                break


def report(applied_rows, review=False, limit=3):
    skips, apps = split(applied_rows)
    by = Counter(s["code"] for s in skips)
    lines = [f"{len(skips)} skips: " + (", ".join(f"{k} {v}" for k, v in by.most_common()) or "none"), "",
             "Concern terms (a posting that asks for one loses points; it is never dropped):"]
    lines += [f"- {t}: {len(v)} skips ({'; '.join(s.get('company', '') for s in v[:4])})"
              for t, v in concerns(skips)] or ["- none yet"]
    if review:
        lines += ["", f"Proposed changes (at most {limit}). Nothing changes until you edit config.toml."]
        props = proposals(skips, apps, limit)
        for i, (w, n, a, ev) in enumerate(props, 1):
            lines += [f"{i}. Exclude titles containing \"{w}\"",
                      f"   Evidence: skipped {n} times, applied {a} times: "
                      + "; ".join(f"{s.get('company')}, {s.get('title')} ({s['reason'] or 'no reason'})" for s in ev[:3]),
                      f"   To accept: add \"{w}\" to [search] title_exclude.",
                      "   To undo: remove it again."]
        if not props:
            lines.append("Nothing to propose: no title word is skipped clearly more often than applied to.")
        if by["no-reason"]:
            lines.append(f"{by['no-reason']} skips have no reason, so they teach nothing.")
    return "\n".join(lines)
