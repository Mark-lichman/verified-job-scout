"""Share what a sweep found with Lodelock, the public database of mission-protecting companies.

Off by default. Turn it on in config.toml:

    [lodelock]
    enabled = true

After each `run`, this sends the companies, boards and open roles the sweep saw on your boards.
It sends nothing about you: no profile, no scores, no shortlist, no applied or skipped list,
and no email address. The only hint of your interests is which boards you sweep.

The API: https://github.com/Mark-lichman/lodelock/blob/main/docs/database.md#intake
A sender key (environment variable LODELOCK_SENDER_KEY) raises the limits and lets a complete
board list close roles that left the board. Without a key, Lodelock checks every role against
the board itself and closes nothing.
"""
import os
import re
import urllib.parse
from collections import Counter
from datetime import datetime, timezone

from . import __version__
from .ats import AGGREGATORS, SEARCHED
from .http import request
from .registry import key

FORMAT = "lodelock-intake/1"
# Lodelock checks each new board and website before it answers, so a request with many boards runs long.
ITEMS_PER_REQUEST = 5
REQUEST_TIMEOUT = 180
ROLES_PER_ITEM = 500
ATS_HOSTS = re.compile(r"(^|\.)(greenhouse\.io|ashbyhq\.com|lever\.co|workable\.com|myworkdayjobs\.com|"
                       r"smartrecruiters\.com|rippling\.com|teamtailor\.com|paylocity\.com|icims\.com)$", re.I)
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def website_of(postings):
    """The company's own site, from apply links that point at it rather than at the board host.
    Greenhouse boards often link jobs to the company's careers page. Returns "" if none do."""
    hosts = Counter()
    for p in postings:
        host = urllib.parse.urlsplit(p.url or "").hostname or ""
        if not host or ATS_HOSTS.search(host) or AGGREGATORS.search(host):
            continue
        host = re.sub(r"^(www|careers|jobs|job|apply|work)\.", "", host.lower())
        if "." in host:
            hosts[host] += 1
    return f"https://{hosts.most_common(1)[0][0]}" if hosts else ""


def role(p):
    r = {"job_id": str(p.job_id)[:120], "title": (p.title or "").strip()[:200], "url": p.url[:500]}
    if p.location and p.location != "?":
        r["location"] = p.location[:200]
    if p.remote:
        r["remote"] = True
    if DATE.match(p.posted or ""):
        r["posted"] = p.posted
    return r


def build_items(results, reg, listed, only_industry=True):
    """One intake item per board that answered with open jobs."""
    listed = {key(a, b) for a, b in listed}
    items = []
    for (ats, board), (status, postings) in sorted(results.items()):
        if status != 200 or not postings:
            continue
        if only_industry and key(ats, board) not in listed and not reg.in_industry(ats, board):
            continue
        roles = [role(p) for p in postings if p.job_id and p.title and (p.url or "").startswith(("https://", "http://"))]
        if not roles:
            continue
        name = Counter(p.company for p in postings if p.company).most_common(1)
        company = {"name": (name[0][0] if name else board)[:120]}
        site = website_of(postings)
        if site:
            company["website"] = site
        items.append({"company": company, "board": {"ats": ats, "board": board[:200]},
                      "roles": roles[:ROLES_PER_ITEM],
                      # A searched board (Workday, iCIMS) lists only the jobs that matched your terms.
                      "complete": ats not in SEARCHED and len(roles) <= ROLES_PER_ITEM})
    return items


def send(cfg, results, reg, listed, log=print, post=None):
    """Send the sweep to Lodelock. Never raises: a failure is logged and the run goes on.
    Returns the totals Lodelock reported, or None if nothing was sent."""
    lc = cfg["lodelock"]
    if not lc.get("api"):
        log("lodelock: set [lodelock] api to the Lodelock intake URL; nothing sent")
        return None
    items = build_items(results, reg, listed, lc["only_industry"])
    if not items:
        log("lodelock: nothing to send")
        return None
    post = post or _post
    sender_key = os.environ.get(lc["key_env"] or "", "")
    totals = Counter()
    for i in range(0, len(items), ITEMS_PER_REQUEST):
        body = {"format": FORMAT, "sent_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "client": f"verified-job-scout {__version__}", "items": items[i:i + ITEMS_PER_REQUEST]}
        status, data = post(lc["api"], body, sender_key)
        if status != 200 or not isinstance(data, dict):
            log(f"lodelock: the server answered {status}; sent {i} of {len(items)} boards")
            break
        for k in ("accepted", "merged", "rejected"):
            totals[k] += int(data.get(k) or 0)
    log(f"lodelock: {len(items)} boards: {totals['accepted']} new companies, {totals['merged']} known, "
        f"{totals['rejected']} rejected")
    return dict(totals)


def _post(url, body, sender_key):
    headers = {"Authorization": f"Bearer {sender_key}"} if sender_key else {}
    r = request(url, data=body, headers=headers, method="POST", timeout=REQUEST_TIMEOUT)
    return r.status, (r.json() if r.status == 200 else None)
