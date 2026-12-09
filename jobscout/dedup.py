"""Never send the same job twice, and never send a job the user already applied to.

state/seen.tsv     every posting already sent, one per line: key, date, company, title, url
state/applied.csv  applications: date, company, title, url, status. Edit it by hand or with
                   `python -m jobscout applied add URL`.
"""
import csv
import re
from datetime import date, timedelta
from pathlib import Path

from .ats import parse_url

APPLIED_FIELDS = ["date", "company", "title", "url", "status"]


def url_key(url):
    """A stable id for a job across URL variants: Ashby/Lever UUID, Greenhouse id, Workday requisition."""
    u = (url or "").strip().rstrip(".,)")
    for rx in (r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", r"gh_jid=(\d+)",
               r"[?&]token=(\d{5,})", r"/jobs/(\d{5,})", r"_((?:R|JR|REQ)?[A-Z0-9-]*\d{4,}(?:-\d+)?)(?:[/?#]|$)"):
        m = re.search(rx, u, re.I)
        if m:
            return m.group(1).lower()
    return u.lower()


_ABBREV = [(r"\bsr\.?\b", "senior"), (r"\bpm\b", "product manager"), (r"\bdir\.?\b", "director"),
           (r"\bvp\b", "vice president"), (r"\bmgr\b", "manager"), (r"[^a-z0-9 ]", " ")]


def norm(s):
    s = (s or "").lower()
    for a, b in _ABBREV:
        s = re.sub(a, b, s)
    return " ".join(s.split())


def role_key(company, title):
    return f"{norm(company)}|{norm(title)}"


# Words that differ between a company's board name, its legal name and its ATS slug.
_COMPANY_NOISE = re.compile(r"\b(inc|llc|ltd|corp|corporation|co|company|pbc|plc|gmbh|technologies|"
                            r"health ?care|health|labs?|ai|hq)\b")


def norm_company(company):
    """'Acme Health, Inc.' and 'ACME (US)' both become 'acme'. A slug has no word breaks, so
    'acmehealth' stays as it is; role_keys() matches on the name and the slug separately."""
    c = re.sub(r"\(.*?\)", " ", (company or "").lower())
    return re.sub(r"[^a-z0-9]", "", _COMPANY_NOISE.sub(" ", c))


def board_slug(url):
    """The employer part of an ATS posting URL: the Greenhouse, Ashby, Lever, Workable,
    SmartRecruiters or Rippling slug, the Workday tenant, the Teamtailor or iCIMS subdomain."""
    ats, board, _ = parse_url(url or "")
    if ats in ("aggregator", "unknown") or not board:
        return ""
    if ats == "workday":
        return board.split(".")[0]
    if ats in ("teamtailor", "icims"):
        return board.split(".")[0].removeprefix("careers-")
    return board


def role_keys(company, title, url=""):
    """Repost check: the same role under a NEW job id (a repost, a second board, a renamed
    board) has a new URL, so match on company plus title. The company is taken two ways, from
    its name and from the board slug in the URL, because boards and ledgers spell it
    differently. Known limit: two real openings with the same title at one company count as one."""
    t = norm(title)
    if not t:
        return set()
    names = {norm_company(company), norm_company(board_slug(url))}
    return {f"{n}|{t}" for n in names if len(n) >= 3}


_LEAD = re.compile(r"\b(director|head|vice president|chief|cpo|cto|gm|general manager|svp|evp)\b")


def family(title):
    """'lead' for product leadership (Director, Head, VP, CPO), 'ic' for the PM ladder."""
    return "lead" if _LEAD.search(norm(title)) else "ic"


def status_kind(status):
    """What an applied.csv status means for cooldowns: ignore, interview, rejected or pending."""
    s = (status or "").lower().strip()
    if re.match(r"(skipped|blocked|not submitted)", s):
        return "ignore"
    if "interview" in s:
        return "interview"
    if re.search(r"reject|declin|\bclosed\b", s):
        return "rejected"
    return "pending"


CHECKIN_AFTER, CHECKIN_WINDOW = 21, 7


def checkin_due(applied, today=None, window=CHECKIN_WINDOW):
    """Pending applications CHECKIN_AFTER or more days old, as (date, company, title, status, age).
    With the default window each one shows up once, in the week it crosses three weeks, so a
    weekly check lists it a single time. window=None lists every pending one past three weeks."""
    today = today or date.today()
    out = []
    for a in applied:
        try:
            age = (today - date.fromisoformat((a.get("date") or "")[:10])).days
        except ValueError:
            continue
        if age < CHECKIN_AFTER or (window and age >= CHECKIN_AFTER + window):
            continue
        if status_kind(a.get("status")) == "pending":
            out.append((a["date"][:10], a.get("company", ""), a.get("title", ""), a.get("status", ""), age))
    return sorted(out)


COOLDOWN_DEFAULTS = {"enabled": True, "rejected_days": 90, "pending_days": 60, "company_cap": 2}


class Ledger:
    def __init__(self, state_dir, cooldown=None):
        self.cool = dict(COOLDOWN_DEFAULTS, **(cooldown or {}))
        self.dir = Path(state_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.seen_path = self.dir / "seen.tsv"
        self.applied_path = self.dir / "applied.csv"
        self.seen_urls, self.seen_roles = {}, set()
        if self.seen_path.exists():
            for line in self.seen_path.read_text(encoding="utf-8").splitlines():
                f = line.split("\t")
                if len(f) >= 5:
                    self.seen_urls[f[0]] = f[1]
                    self.seen_roles |= self._keys(f[2], f[3], f[4])
        self.applied = self.read_applied()
        self.applied_urls = {url_key(a["url"]): a for a in self.applied if a.get("url")}
        self.applied_roles = {}
        for a in self.applied:
            for k in self._keys(a.get("company"), a.get("title"), a.get("url")):
                self.applied_roles.setdefault(k, a)

    @staticmethod
    def _keys(company, title, url):
        """The old company|title key plus the repost keys (company name and board slug)."""
        keys = role_keys(company, title, url)
        if title:
            keys.add(role_key(company, title))
        return keys

    def read_applied(self):
        if not self.applied_path.exists():
            return []
        with self.applied_path.open(encoding="utf-8", newline="") as f:
            return [r for r in csv.DictReader(f) if r.get("company") or r.get("url")]

    def cooldown(self, company, title, url="", today=None):
        """Hold a role when the user recently applied to a related one at the same company.
        Same title family within rejected_days of a rejection or pending_days of a pending
        application, or company_cap pending applications within pending_days. An interview at
        the company lifts every hold. Returns (until_date, applied_row) or None."""
        if not self.cool["enabled"] or not title:
            return None
        today = today or date.today()
        names = {n for n in (norm_company(company), norm_company(board_slug(url))) if len(n) >= 3}
        slug = board_slug(url)
        apps = []
        for a in self.applied:
            same = norm_company(a.get("company")) in names or (slug and board_slug(a.get("url")) == slug)
            kind = status_kind(a.get("status"))
            if not same or kind == "ignore":
                continue
            try:
                when = date.fromisoformat((a.get("date") or "")[:10])
            except ValueError:
                continue
            apps.append((when, kind, a))
        if any(k == "interview" for _, k, _ in apps):
            return None
        apps.sort(key=lambda x: x[0], reverse=True)
        fam = family(title)
        for when, kind, a in apps:
            days = self.cool["rejected_days"] if kind == "rejected" else self.cool["pending_days"]
            if family(a.get("title")) == fam and (today - when).days < days:
                return when + timedelta(days), a
        recent = [x for x in apps if x[1] == "pending" and (today - x[0]).days < self.cool["pending_days"]]
        cap = self.cool["company_cap"]
        if cap and len(recent) >= cap:
            return recent[cap - 1][0] + timedelta(self.cool["pending_days"]), recent[cap - 1][2]
        return None

    def status(self, p):
        """NEW, SEEN, APPLIED or COOLDOWN for a Posting."""
        k = url_key(p.url)
        rks = self._keys(p.company, p.title, p.url)
        if k in self.applied_urls or not rks.isdisjoint(self.applied_roles):
            return "APPLIED"
        if k in self.seen_urls or not rks.isdisjoint(self.seen_roles):
            return "SEEN"
        held = self.cooldown(p.company, p.title, p.url)
        if held:
            p.extra["held_until"], p.extra["held_by"] = held[0].isoformat(), held[1]
            return "COOLDOWN"
        return "NEW"

    def record_sent(self, postings):
        today = date.today().isoformat()
        with self.seen_path.open("a", encoding="utf-8") as f:
            for p in postings:
                clean = [x.replace("\t", " ").replace("\n", " ") for x in (p.company, p.title, p.url)]
                f.write("\t".join([url_key(p.url), today, *clean]) + "\n")

    def add_applied(self, company, title, url="", status="applied", when=None):
        new = not self.applied_path.exists()
        with self.applied_path.open("a", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=APPLIED_FIELDS)
            if new:
                w.writeheader()
            w.writerow({"date": when or date.today().isoformat(), "company": company, "title": title,
                        "url": url, "status": status})
