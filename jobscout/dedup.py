"""Never send the same job twice, and never send a job the user already applied to.

state/seen.tsv     every posting already sent, one per line: key, date, company, title, url
state/applied.csv  applications: date, company, title, url, status. Edit it by hand or with
                   `python -m jobscout applied add URL`.
"""
import csv
import re
from datetime import date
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


class Ledger:
    def __init__(self, state_dir):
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

    def status(self, p):
        """NEW, SEEN or APPLIED for a Posting."""
        k = url_key(p.url)
        rks = self._keys(p.company, p.title, p.url)
        if k in self.applied_urls or not rks.isdisjoint(self.applied_roles):
            return "APPLIED"
        if k in self.seen_urls or not rks.isdisjoint(self.seen_roles):
            return "SEEN"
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
