"""Employer job boards (ATS = applicant tracking system): list open jobs, fetch one job, verify a link.

Everything here talks to the employer's own public board API. Those answers are authoritative:
a job the API lists is open right now. Search engines and aggregators are not: they keep
closed postings indexed for weeks, and Greenhouse and Ashby answer a dead job page with
HTTP 200 and a board index, so a status code proves nothing.

fetch_board() is the one entry point for a sweep. It returns (status, postings):
  200  the board answered; postings is everything it lists (may be empty)
  404  the board is gone (also 400, 401, 403, 410)
  429  rate limited, even after retries
  -1   network or parse error, even after retries
Callers must treat 429 and -1 as "unknown", never as an empty board.
"""
import html
import json
import random
import re
import time
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

from .http import get_json, request

SUPPORTED = ("greenhouse", "ashby", "lever", "workable", "workday", "smartrecruiters", "rippling",
             "teamtailor", "paylocity", "icims")
# These have no "list everything" call and are searched with the configured terms, so a
# snapshot of one of these boards holds only the jobs that matched a term.
SEARCHED = ("workday", "icims")

# Job sites that repost other employers' jobs. Never report one of these as the apply link.
AGGREGATORS = re.compile(
    r"(^|\.)(builtin|virtualvocations|ziprecruiter|glassdoor|indeed|jobgether|remoterocketship|"
    r"theladders|zippia|swooped|jobleads|dynamitejobs|linkedin|simplyhired|talent|jooble|adzuna)\.",
    re.I,
)


@dataclass
class Posting:
    ats: str
    board: str            # greenhouse slug, ashby org, workday "host site", teamtailor/icims host
    job_id: str
    title: str
    company: str
    location: str
    url: str
    posted: str = ""      # YYYY-MM-DD, best available date from the API
    remote: bool = False
    description: str = ""  # plain text; filled by fetch_detail() when the list call lacks it
    comp_text: str = ""    # structured pay fields as text; filled by fetch_detail()
    department: str = ""   # team, department or industry label, when the board gives one
    source: str = "sweep"  # sweep | discovery | community
    verified: str = ""     # LIVE / DEAD / ... once checked
    extra: dict = field(default_factory=dict)

    @property
    def key(self):
        return f"{self.ats}:{self.board.lower()}:{self.job_id.lower()}"


class BoardError(Exception):
    def __init__(self, status):
        super().__init__(f"http {status}")
        self.status = status


def strip_html(t):
    t = html.unescape(t or "")
    t = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", t, flags=re.S | re.I)
    t = re.sub(r"<(br|/p|/li|/h\d)[^>]*>", "\n", t, flags=re.I)
    t = re.sub(r"<[^>]+>", " ", t)
    t = html.unescape(t)
    return re.sub(r"[ \t\r\f\v]+", " ", re.sub(r"\n\s*\n+", "\n", t)).strip()


def _date(v):
    """Normalize ISO strings and epoch milliseconds to YYYY-MM-DD."""
    if not v:
        return ""
    if isinstance(v, (int, float)):
        return datetime.fromtimestamp(v / 1000, timezone.utc).strftime("%Y-%m-%d")
    return str(v)[:10]


def _pretty(slug):
    return urllib.parse.unquote(slug).replace("-", " ").replace("_", " ").strip().title()


def q(slug):
    """URL-encode a slug exactly once. Slugs from public lists can hold spaces ('hippocratic ai');
    slugs already encoded ('Hippocratic%20AI') keep their %xx as is."""
    return urllib.parse.quote(slug.strip(), safe="%")


def _get(url, data=None, raw=False):
    """GET (or POST when data is given). Raises BoardError for any non-200 answer."""
    r = request(url, data=data, method="POST" if data is not None else None)
    if r.status != 200:
        raise BoardError(r.status or -1)
    if raw:
        return r
    d = r.json()
    if d is None:
        raise BoardError(-1)
    return d


# ---------------------------------------------------------------- URL parsing

def _drop_locale(parts):
    return parts[1:] if parts and re.fullmatch(r"[a-z]{2}-[A-Za-z]{2}", parts[0]) else parts


def parse_url(url):
    """Identify the board behind a posting URL. Returns (ats, board, job_id) or (kind, host, '')
    where kind is 'aggregator' or 'unknown'."""
    u = urllib.parse.urlparse(url.strip())
    host = u.netloc.lower()
    parts = [p for p in u.path.split("/") if p]
    q_ = urllib.parse.parse_qs(u.query)
    if host == "jobs.ashbyhq.com" and len(parts) >= 2:
        return "ashby", parts[0], parts[1]
    if host in ("job-boards.greenhouse.io", "boards.greenhouse.io"):
        if "embed" in parts and q_.get("for") and q_.get("token"):
            return "greenhouse", q_["for"][0], q_["token"][0]
        m = re.search(r"/jobs/(\d+)", u.path)
        if parts and m:
            return "greenhouse", parts[0], m.group(1)
    if "gh_jid" in q_:  # employer career page wrapping a Greenhouse job
        return "greenhouse", "", q_["gh_jid"][0]
    if host == "jobs.lever.co" and len(parts) >= 2:
        return "lever", parts[0], parts[1]
    if host == "apply.workable.com" and len(parts) >= 3 and parts[1] == "j":
        return "workable", parts[0], parts[2]
    if host.endswith(".myworkdayjobs.com"):
        parts = _drop_locale(parts)
        if len(parts) >= 2 and "job" in parts:
            return "workday", f"{host} {parts[0]}", "/" + "/".join(parts[1:])
    if host == "jobs.smartrecruiters.com" and len(parts) >= 2:
        m = re.match(r"(\d+)", parts[1])
        if m:
            return "smartrecruiters", parts[0], m.group(1)
    if host == "ats.rippling.com":
        parts = _drop_locale(parts)
        if len(parts) >= 3 and parts[1] == "jobs":
            return "rippling", parts[0], parts[2]
    if host.endswith(".teamtailor.com"):
        m = re.search(r"/jobs/(\d+)", u.path)
        if m:
            return "teamtailor", host, m.group(1)
    if host == "recruiting.paylocity.com":
        m = re.search(r"/Jobs/Details/(\d+)", u.path, re.I)
        if m:
            return "paylocity", "", m.group(1)
    if host.endswith(".icims.com"):
        m = re.search(r"/jobs/(\d+)", u.path)
        if m:
            return "icims", host, m.group(1)
    if AGGREGATORS.search(host):
        return "aggregator", host, ""
    return "unknown", host, ""


# ---------------------------------------------------------------- listing a board

GONE = (400, 401, 403, 404, 410)


def fetch_board(ats, board, title_terms=(), retries=2, sleep=time.sleep):
    """All open jobs on one board: (status, postings). See the module docstring for status.
    429 and network errors are retried with a growing, jittered wait: in a 14,000-board trial
    one 5 to 10 second retry still left many Greenhouse boards answering 429."""
    fn = LISTERS.get(ats)
    if not fn:
        return 404, []
    status = -1
    for attempt in range(retries + 1):
        try:
            return 200, fn(board, title_terms)
        except BoardError as e:
            if e.status in GONE:
                return 404, []
            status = 429 if e.status == 429 else -1
        except Exception:
            status = -1
        if attempt < retries:
            sleep((15 if status == 429 else 4) * (attempt + 1) + random.random() * 5)
    return status, []


def list_board(ats, board, title_terms=()):
    """All open jobs on one board, as Posting objects. Returns [] if the board does not answer."""
    return fetch_board(ats, board, title_terms, retries=0)[1]


def _list_greenhouse(slug, _terms=()):
    d = _get(f"https://boards-api.greenhouse.io/v1/boards/{q(slug)}/jobs")
    out = []
    for j in d.get("jobs", []):
        loc = (j.get("location") or {}).get("name") or "?"
        # first_published is the true first-post date. updated_at moves on every edit: in the
        # trial it was 14+ days newer than first_published for 64% of matching roles.
        p = Posting("greenhouse", slug, str(j.get("id")), j.get("title", ""),
                    j.get("company_name") or _pretty(slug), loc, j.get("absolute_url") or "",
                    posted=_date(j.get("first_published") or j.get("updated_at")),
                    remote="remote" in loc.lower())
        if j.get("requisition_id"):
            p.extra["requisition_id"] = str(j["requisition_id"])
        out.append(p)
    return out


def _list_ashby(org, _terms=()):
    d = _get(f"https://api.ashbyhq.com/posting-api/job-board/{q(org)}?includeCompensation=true")
    out = []
    for j in d.get("jobs", []):
        if j.get("isListed") is False:
            continue
        url = j.get("jobUrl") or ""
        jid = url.rstrip("/").split("/")[-1] if url else str(j.get("id"))
        loc = j.get("location") or "?"
        comp = j.get("compensation") or {}
        out.append(Posting("ashby", org, jid, j.get("title", ""), _pretty(org), loc, url,
                           posted=_date(j.get("publishedAt")),
                           remote=bool(j.get("isRemote")) or j.get("workplaceType") == "Remote",
                           description=j.get("descriptionPlain") or strip_html(j.get("descriptionHtml")),
                           comp_text=(comp.get("compensationTierSummary") or "") + " " + str(comp),
                           department=j.get("department") or ""))
    return out


def _list_lever(slug, _terms=()):
    d = _get(f"https://api.lever.co/v0/postings/{q(slug)}?mode=json")
    if not isinstance(d, list):  # a bad slug answers with an error object, not a 404
        raise BoardError(404)
    out = []
    for j in d:
        cats = j.get("categories") or {}
        loc = cats.get("location") or "?"
        sr = j.get("salaryRange") or {}
        comp = f"${sr.get('min')} - ${sr.get('max')} {sr.get('interval', '')}" if sr.get("min") else ""
        lists = " ".join((l.get("text") or "") + " " + strip_html(l.get("content")) for l in j.get("lists") or [])
        desc = " ".join([j.get("descriptionPlain") or strip_html(j.get("description")), lists,
                         j.get("additionalPlain") or strip_html(j.get("additional")),
                         j.get("salaryDescriptionPlain") or ""])
        out.append(Posting("lever", slug, j.get("id", ""), j.get("text", ""), _pretty(slug), loc,
                           j.get("hostedUrl") or "", posted=_date(j.get("createdAt")),
                           remote=j.get("workplaceType") == "remote" or "remote" in loc.lower(),
                           description=desc, comp_text=comp, department=cats.get("team") or ""))
    return out


def _list_workable(slug, _terms=()):
    d = _get(f"https://apply.workable.com/api/v1/widget/accounts/{q(slug)}?details=true")
    out = []
    for j in d.get("jobs") or []:
        loc = ", ".join(x for x in [j.get("city"), j.get("state"), j.get("country")] if x) or "?"
        url = j.get("url") or j.get("shortlink") or ""
        out.append(Posting("workable", slug, j.get("shortcode", ""), j.get("title", ""),
                           d.get("name") or _pretty(slug), loc, url, posted=_date(j.get("published_on")),
                           remote=bool(j.get("telecommuting")),
                           description=strip_html(j.get("description")),
                           department=j.get("department") or ""))
    return out


def _list_workday(board, title_terms=()):
    """Workday has no 'list everything' call, so search the board once per title term."""
    host, site = board.split()[:2]
    tenant = host.split(".")[0]
    seen, out = set(), []
    for term in title_terms or ("product",):
        d = _get(f"https://{host}/wday/cxs/{tenant}/{q(site)}/jobs",
                 data={"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": term})
        for j in d.get("jobPostings", []):
            path = j.get("externalPath") or ""
            if not path or path in seen:
                continue
            seen.add(path)
            loc = j.get("locationsText") or "?"
            out.append(Posting("workday", board, path, j.get("title", ""), _pretty(tenant), loc,
                               f"https://{host}/{site}{path}", posted=_workday_age(j.get("postedOn")),
                               remote="remote" in loc.lower()))
    return out


def _workday_age(text):
    """Workday lists say 'Posted Today', 'Posted Yesterday', 'Posted 5 Days Ago', 'Posted 30+ Days Ago'."""
    t = (text or "").lower()
    today = datetime.now(timezone.utc).date()
    if "today" in t:
        days = 0
    elif "yesterday" in t:
        days = 1
    else:
        m = re.search(r"(\d+)\+?\s*day", t)
        if not m:
            return ""
        days = int(m.group(1)) + (1 if "+" in t else 0)
    return (today - timedelta(days=days)).isoformat()


def _list_smartrecruiters(slug, _terms=()):
    """Public postings API. An unknown company answers 200 with no postings, not 404."""
    out, off = [], 0
    while True:
        d = _get(f"https://api.smartrecruiters.com/v1/companies/{q(slug)}/postings?limit=100&offset={off}")
        for j in d.get("content") or []:
            l = j.get("location") or {}
            loc = ", ".join(x for x in (l.get("city"), l.get("region"), (l.get("country") or "").upper()) if x) or "?"
            remote = bool(l.get("remote"))
            if remote:
                loc = "Remote, " + loc
            dept = " ".join(x for x in ((j.get("department") or {}).get("label"),
                                        (j.get("function") or {}).get("label"),
                                        (j.get("industry") or {}).get("label")) if x)
            jid = str(j.get("id") or "")
            out.append(Posting("smartrecruiters", slug, jid, j.get("name", ""),
                               (j.get("company") or {}).get("name") or _pretty(slug), loc,
                               f"https://jobs.smartrecruiters.com/{q(slug)}/{jid}",
                               posted=_date(j.get("releasedDate")), remote=remote, department=dept))
        off += 100
        if not d.get("content") or off >= min(d.get("totalFound") or 0, 1000):
            return out


def _list_rippling(slug, _terms=()):
    out, page = [], 0
    while True:
        d = _get(f"https://ats.rippling.com/api/v2/board/{q(slug)}/jobs?page={page}")
        for j in d.get("items") or []:
            locs = j.get("locations") or []
            loc = "; ".join(l.get("name") or "" for l in locs) or "?"
            out.append(Posting("rippling", slug, str(j.get("id") or ""), j.get("name", ""), _pretty(slug), loc,
                               j.get("url") or "",
                               remote=any(l.get("workplaceType") == "REMOTE" for l in locs),
                               department=(j.get("department") or {}).get("name") or ""))
        page += 1
        if page >= min(d.get("totalPages") or 1, 20):
            return out


def _tag(block, name):
    m = re.search(r"<%s[^>]*>(.*?)</%s>" % (name, name), block, re.S)
    if not m:
        return ""
    return html.unescape(m.group(1).replace("<![CDATA[", "").replace("]]>", "")).strip()


def _host(board, suffix):
    """Teamtailor and iCIMS boards are hosts. A bare name is expanded: 'acme' -> 'acme.teamtailor.com'."""
    return board.lower() if "." in board else suffix % board.lower()


def _list_teamtailor(board, _terms=()):
    """Teamtailor publishes every open job, with its full text, as RSS at /jobs.rss."""
    host = _host(board, "%s.teamtailor.com")
    body = _get(f"https://{host}/jobs.rss", raw=True).text
    if "<rss" not in body[:500]:
        raise BoardError(404)
    name = _tag(body.split("<item>")[0], "title") or _pretty(host.split(".")[0])
    out = []
    for m in re.finditer(r"<item>(.*?)</item>", body, re.S):
        b = m.group(1)
        link = _tag(b, "link")
        try:  # RFC 822 dates; the day can be one digit, so no fixed slicing
            posted = parsedate_to_datetime(_tag(b, "pubDate")).strftime("%Y-%m-%d")
        except (TypeError, ValueError):
            posted = ""
        locs = ", ".join(_tag(x, "tt:city") or _tag(x, "tt:name")
                         for x in re.findall(r"<tt:location>(.*?)</tt:location>", b, re.S))
        remote = _tag(b, "remoteStatus") == "fully"
        idm = re.search(r"/jobs/(\d+)", link)
        out.append(Posting("teamtailor", board, idm.group(1) if idm else _tag(b, "guid") or link,
                           _tag(b, "title"), name, ("Remote, " if remote else "") + (locs or "?"), link,
                           posted=posted, remote=remote, description=strip_html(_tag(b, "description")),
                           department=_tag(b, "tt:department")))
    return out


def _list_paylocity(board, _terms=()):
    """Paylocity has no JSON API, but its board page embeds every job as window.pageData JSON.
    An unknown board redirects to a 'job not found' page without that JSON."""
    body = _get(f"https://recruiting.paylocity.com/Recruiting/Jobs/All/{q(board)}", raw=True).text
    m = re.search(r"window\.pageData\s*=\s*(\{.*?\});\s*</script>", body, re.S)
    if not m:
        raise BoardError(404)
    d = json.loads(m.group(1))
    company = d.get("ModuleTitle") or board
    out = []
    for j in d.get("Jobs") or []:
        jl = j.get("JobLocation") or {}
        parts = [jl.get("City"), jl.get("State")] if isinstance(jl, dict) else []
        loc = ", ".join(x for x in parts + [j.get("LocationName")] if x) or "?"
        remote = bool(j.get("IsRemote"))
        if remote:
            loc = "Remote, " + loc
        out.append(Posting("paylocity", board, str(j.get("JobId") or ""), j.get("JobTitle") or "", company, loc,
                           f"https://recruiting.paylocity.com/Recruiting/Jobs/Details/{j.get('JobId')}",
                           posted=_date(j.get("PublishedDate")), remote=remote,
                           description=strip_html(j.get("Description")),
                           department=j.get("HiringDepartment") or ""))
    return out


_ICIMS_CARD = re.compile(r"iCIMS_JobCardItem(?P<body>.*?)(?=iCIMS_JobCardItem|</ul>|$)", re.S)
_ICIMS_HREF = re.compile(r'href="(?P<href>[^"]*/jobs/(?P<id>\d{2,})/[^"]*?/job[^"]*)"', re.I)
_ICIMS_TITLE = re.compile(r"<h3[^>]*>\s*(?P<t>[^<]{3,160})</h3>", re.I)
_ICIMS_LOC = re.compile(r"Job Locations?</span>\s*<span[^>]*>\s*(?P<loc>[^<]{2,120})", re.I)
_ICIMS_DATE = re.compile(r'Posted Date</span>\s*<span title="(?P<m>\d{1,2})/(?P<d>\d{1,2})/(?P<y>\d{4})', re.I)
_ICIMS_DESC = re.compile(r'class="col-xs-12 description">(?P<t>.*?)</div>', re.S)


def _list_icims(board, title_terms=()):
    """iCIMS has no public API. Its search page (in_iframe=1 gives the bare list) is searched once
    per title term, two pages each, like Workday."""
    host = _host(board, "careers-%s.icims.com")
    company = _pretty(host.split(".")[0].removeprefix("careers-"))
    out, seen = [], set()
    for term in title_terms or ("product",):
        for page in range(2):
            body = _get(f"https://{host}/jobs/search?ss=1&searchKeyword={urllib.parse.quote(term)}"
                        f"&in_iframe=1&pr={page}", raw=True).text
            found = 0
            for card in _ICIMS_CARD.finditer(body):
                b = card.group("body")
                hm, tm = _ICIMS_HREF.search(b), _ICIMS_TITLE.search(b)
                if not hm or not tm:
                    continue
                found += 1
                if hm.group("id") in seen:
                    continue
                seen.add(hm.group("id"))
                lm, dm, desc = _ICIMS_LOC.search(b), _ICIMS_DATE.search(b), _ICIMS_DESC.search(b)
                href = html.unescape(hm.group("href")).split("?")[0]
                loc = html.unescape(lm.group("loc")).strip() if lm else "?"
                out.append(Posting("icims", board, hm.group("id"), html.unescape(tm.group("t")).strip(), company, loc,
                                   href if href.startswith("http") else f"https://{host}{href}",
                                   posted=f"{dm['y']}-{int(dm['m']):02d}-{int(dm['d']):02d}" if dm else "",
                                   remote="remote" in loc.lower(),
                                   description=strip_html(desc.group("t")) if desc else ""))
            if not found:
                break
    return out


LISTERS = {"greenhouse": _list_greenhouse, "ashby": _list_ashby, "lever": _list_lever,
           "workable": _list_workable, "workday": _list_workday, "smartrecruiters": _list_smartrecruiters,
           "rippling": _list_rippling, "teamtailor": _list_teamtailor, "paylocity": _list_paylocity,
           "icims": _list_icims}


# ---------------------------------------------------------------- one job

def fetch_detail(p):
    """Fill description and comp_text for postings whose list call does not include them.
    Pay ranges usually sit at the END of a posting, so the whole body is kept."""
    try:
        if p.ats == "greenhouse" and not p.description:
            st, d = get_json(f"https://boards-api.greenhouse.io/v1/boards/{q(p.board)}/jobs/{p.job_id}"
                             "?pay_transparency=true")
            if d:
                p.description = strip_html(d.get("content"))
                p.comp_text = str(d.get("pay_input_ranges") or "")
        elif p.ats == "workday" and not p.description:
            host, site = p.board.split()[:2]
            st, d = get_json(f"https://{host}/wday/cxs/{host.split('.')[0]}/{q(site)}{p.job_id}")
            info = (d or {}).get("jobPostingInfo") or {}
            p.description = strip_html(info.get("jobDescription"))
            p.posted = info.get("startDate") or p.posted
            p.remote = p.remote or info.get("remoteType") == "Remote"
        elif p.ats == "smartrecruiters" and not p.description:
            st, d = get_json(f"https://api.smartrecruiters.com/v1/companies/{q(p.board)}/postings/{p.job_id}")
            sections = ((d or {}).get("jobAd") or {}).get("sections") or {}
            p.description = "\n".join(strip_html((s or {}).get("text")) for s in sections.values())
    except Exception:
        pass
    return p


def _on_board(ats, board, jid, terms=()):
    jobs = list_board(ats, board, terms)
    if not jobs:
        return "UNKNOWN", f"{ats} board '{board}' did not answer"
    for j in jobs:
        if j.job_id.lower() == jid.lower() or jid.lower() in j.url.lower():
            return "LIVE", f"{j.title} | {j.location}"
    return "DEAD", f"not on the live {ats} board ({len(jobs)} open roles)"


def verify(url):
    """Is this posting open right now? Returns (verdict, detail).
    verdict is LIVE, DEAD, AGGREGATOR or UNKNOWN. Only LIVE may reach a digest."""
    ats, board, jid = parse_url(url)
    try:
        if ats == "aggregator":
            return "AGGREGATOR", f"{board} reposts other employers' jobs; find the employer's own posting"
        if ats == "greenhouse" and board:
            r = request(f"https://boards-api.greenhouse.io/v1/boards/{q(board)}/jobs/{jid}")
            if r.status == 200:
                d = r.json() or {}
                return "LIVE", f"{d.get('title', '?')} | {(d.get('location') or {}).get('name', '?')}"
            return ("DEAD", "greenhouse api 404") if r.status == 404 else ("UNKNOWN", f"greenhouse http {r.status}")
        if ats in ("ashby", "lever", "workable", "rippling", "teamtailor"):
            return _on_board(ats, board, jid)
        if ats == "workday":
            host, site = board.split()
            r = request(f"https://{host}/wday/cxs/{host.split('.')[0]}/{q(site)}{jid}")
            if r.status == 200:
                info = (r.json() or {}).get("jobPostingInfo") or {}
                if info:
                    return "LIVE", f"{info.get('title', '?')} | {info.get('location', '?')}"
                return "DEAD", "workday returned no jobPostingInfo"
            return ("DEAD", "workday api 404") if r.status == 404 else ("UNKNOWN", f"workday http {r.status}")
        if ats == "smartrecruiters":
            r = request(f"https://api.smartrecruiters.com/v1/companies/{q(board)}/postings/{jid}")
            if r.status == 200:
                d = r.json() or {}
                if d.get("active") is False:
                    return "DEAD", "smartrecruiters says the posting is not active"
                return "LIVE", f"{d.get('name', '?')} | {(d.get('location') or {}).get('fullLocation', '?')}"
            if r.status in (400, 404, 410):
                return "DEAD", f"smartrecruiters api {r.status}"
            return "UNKNOWN", f"smartrecruiters http {r.status}"
        if ats == "paylocity":
            # A closed job redirects to /Recruiting/Jobs/JobNotFound with HTTP 200.
            r = request(f"https://recruiting.paylocity.com/Recruiting/Jobs/Details/{jid}", headers={"Accept": "text/html"})
            if r.status == 200 and "jobnotfound" in r.url.lower():
                return "DEAD", "paylocity says job not found"
            if r.status == 200:
                m = re.search(r"<title>(.*?)</title>", r.text, re.S)
                return "LIVE", strip_html(m.group(1)) if m else "paylocity job page"
            return ("DEAD", f"paylocity http {r.status}") if r.status in (404, 410) else \
                ("UNKNOWN", f"paylocity http {r.status}")
        if ats == "icims":
            # A closed job answers 410 (or 404); an open one has the job content block.
            r = request(f"https://{board}/jobs/{jid}/job?in_iframe=1", headers={"Accept": "text/html"})
            if r.status in (404, 410):
                return "DEAD", f"icims http {r.status}"
            if r.status == 200 and "iCIMS_JobContent" in r.text:
                m = re.search(r"<title>(.*?)</title>", r.text, re.S)
                return "LIVE", strip_html(m.group(1)) if m else "icims job page"
            return "UNKNOWN", f"icims http {r.status}"
    except Exception as e:
        return "UNKNOWN", f"verifier error: {e}"
    return "UNKNOWN", f"no authoritative API for {board or url}"


# ---------------------------------------------------------------- finding a company's board

_ATS_LINK = re.compile(
    r"([A-Za-z0-9_.-]+\.wd\d+\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?[A-Za-z0-9_-]+)|"
    r"(?:job-boards|boards)\.greenhouse\.io/(?:embed/job_board\?for=)?([A-Za-z0-9_-]+)|"
    r"jobs\.ashbyhq\.com/([A-Za-z0-9_.%-]+)|"
    r"jobs\.lever\.co/([A-Za-z0-9_-]+)|"
    r"apply\.workable\.com/([A-Za-z0-9_-]+)"
)
_NOT_SLUGS = {"embed", "api", "v1", "jobs", "j"}


def find_boards(domain):
    """Scan a company's careers pages for links to a supported job board.
    Returns a set of (ats, board) tuples."""
    domain = re.sub(r"^https?://", "", domain).split("/")[0]
    stem = domain[4:] if domain.startswith("www.") else domain
    found = set()
    for base in (f"https://{stem}", f"https://www.{stem}", f"https://careers.{stem}", f"https://jobs.{stem}"):
        for path in ("/careers", "/jobs", "", "/company/careers", "/about/careers"):
            r = request(base + path, headers={"Accept": "text/html"}, timeout=10)
            if r.status != 200:
                continue
            for m in _ATS_LINK.finditer(r.text):
                wd, gh, ash, lev, wk = m.groups()
                if wd:
                    host, *rest = wd.split("/")
                    rest = [x for x in rest if not re.fullmatch(r"[a-z]{2}-[A-Z]{2}", x)]
                    if rest:
                        found.add(("workday", f"{host.lower()} {rest[0]}"))
                elif gh and gh.lower() not in _NOT_SLUGS:
                    found.add(("greenhouse", gh))
                elif ash and ash.lower() not in _NOT_SLUGS:
                    found.add(("ashby", ash))
                elif lev and lev.lower() not in _NOT_SLUGS:
                    found.add(("lever", lev))
                elif wk and wk.lower() not in _NOT_SLUGS:
                    found.add(("workable", wk))
            if found:
                return found
    return found
