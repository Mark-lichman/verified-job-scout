"""Load config.toml and the board lists. Every setting has a default, so a near-empty config runs."""
import os
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

DEFAULTS = {
    "profile": "profile.md",
    "state_dir": "state",
    "digest_dir": "digests",
    "search": {
        # Product management roles by default. Change these two lists for any other job family.
        "title_include": [r"product (manager|management|lead|leader|director|officer)",
                          # \bproducts?\b, not \bproduct: "Director of Production" is not a product role.
                          r"\b(head|director|vp|vice president|chief|svp|evp)\b.*\bproducts?\b",
                          r"\b(group|principal|staff|senior|lead) product\b", r"\bcpo\b"],
        "title_exclude": ["marketing", "designer", "analyst", "engineer", "intern", "associate product",
                          "junior", r"\bapm\b", "counsel", "support", "specialist", "reviewer", "sales",
                          "contract(or)?\\b"],
        # Newer product titles. Each phrase is a whole-word match that also lifts title_exclude
        # for its own words, so "engineer" still drops "Forward Deployed Engineer".
        "title_extra": [r"member of product staff", r"product engineer", r"agent deployment",
                        r"deployment strategist", r"head of ai"],
        "workday_terms": ["product manager", "director product", "head of product",
                          "vice president product", "principal product", "senior product manager"],
        "location_include": [],     # regexes; empty means any location
        "remote_ok": True,
        "location_exclude": [],
        "max_age_days": 14,
        # Near misses: senior titles on your boards that missed title_include but carry one of
        # these hint words. Listed at the end of the digest, unscored. 0 turns the list off.
        "near_miss_max": 10,
        "near_miss_senior": [r"\b(chief|head of|vp|vice president|director|principal|staff|lead)\b"],
        "near_miss_hints": ["platform", "solution", "strateg", "innovation", "general manager", "portfolio",
                            "roadmap", "offering", "digital", "growth", "monetization"],
    },
    # tier: daily (your lists, the watch list and registry boards tagged with your industry, except
    # registry Workday boards), weekly (daily plus registry Workday boards and quiet, untagged and erroring registry boards), full (every registry
    # board), auto (full on the 1st of the month, weekly on Wednesdays and Sundays, daily otherwise).
    "boards": {"lists": ["health"], "extra": [], "watch": [], "tier": "daily"},
    # The board registry (state/boards.csv) is built by `python -m jobscout boards import <dir>`
    # from public board lists, and updated by every run.
    "registry": {
        "file": "boards.csv",          # in state_dir
        "overrides": "overrides.txt",  # "<ats> <slug> <tag>" lines that win over the tagger
        "industry": "health",          # the tag for boards in your field; "" counts every board in
        "only_industry_boards": True,  # report roles only from your lists, the watch list and boards with that tag
        # Cheap tagger. A board is tagged when min_hits of its jobs (or min_share of them) match
        # text_keywords, or when its name matches name_keywords and at least one job does.
        # The defaults are for health care; replace both lists for another field.
        "name_keywords": [r"health", r"care\b", r"medic", r"clinic", r"patient", r"pharm", r"thera", r"dental",
                          r"nurse", r"hospital", r"onco", r"cardio", r"neuro", r"genom", r"ortho", r"derm",
                          r"surg", r"wellness", r"telehealth", r"rx\b", r"\bmd\b", r"dx\b", r"bio(?!n)"],
        "text_keywords": [r"\b(health ?care|healthtech|health plans?|health systems?|clinical|clinicians?|patients?"
                          r"|medical|medicine|nurses?|nursing|physicians?|pharmacy|pharmacists?|hospitals?"
                          r"|care (?:coordinat|manag|navigat|team|deliver)|behavioral health|hipaa|ehr|emr"
                          r"|payers?|payors?|medicare|medicaid|revenue cycle|credentialing|prior auth"
                          r"|utilization management|telehealth|value-based|diagnostics?|radiology|oncology"
                          r"|provider (?:network|data|enrollment)|life sciences|biotech|pharma(?:ceutical)?)\b"],
        "min_hits": 3,
        "min_share": 0.25,
        # Boards that repost other companies' jobs, talent networks and test boards. Matched
        # against the board's name or slug, without case. Never swept, never reported.
        "blocklist": ["jobgether", "signalfire", "embedding vc", "pear-vc", "leverdemo",
                      "lever implementation training environment",
                      "clera"],  # an AI recruiter that reposts the same roles from many companies
    },
    # Only look at jobs that are new since the last run (state/snapshots/). See changelog.py.
    "changelog": {"enabled": True},
    # Hold a role when you recently applied to a related one at the same company. Same title
    # family (PM ladder, or Director and above) within rejected_days of a rejection or
    # pending_days of a pending application, or company_cap pending applications at one company.
    # An interview there lifts every hold. Held roles are listed at the end of the digest.
    "cooldown": {"enabled": True, "rejected_days": 90, "pending_days": 60, "company_cap": 2},
    # Skips you log with a reason (python -m jobscout skip). A role that asks for something you
    # skipped twice loses `penalty` points. `python -m jobscout taste --review` proposes at most
    # max_proposals title_exclude changes; it never changes anything itself.
    "taste": {"penalty": 15, "max_proposals": 3},
    # Remove a Claude-written line that states a number found in neither your profile, the
    # facts file nor the posting. facts: optional extra file, one claim per line.
    "factcheck": {"enabled": True, "facts": ""},
    # The watch list grows from companies you pursue (python -m jobscout lookalikes).
    "lookalikes": {"cap": 80, "seeds_per_run": 5, "research_days": 56, "expire_days": 60},
    "pay": {"floor": 0},
    "discovery": {"enabled": True, "queries": [], "num_results": 10, "find_companies": []},
    "community": {"mindtheproduct": False},
    "scoring": {"model": "claude-haiku-5-5", "max_candidates": 40, "max_results": 15,
                "tier_a": 70, "tier_b": 55, "batch_size": 8},
    # Share swept companies, boards and open roles with Lodelock (jobscout/lodelock.py). Off by default.
    # Nothing about you is sent. only_industry: send only your lists, the watch list and your industry's boards.
    "lodelock": {"enabled": False, "api": "", "only_industry": True,
                 "key_env": "LODELOCK_SENDER_KEY"},
    "notify": {"method": "file", "to": "", "from": "", "smtp_host": "smtp.gmail.com", "smtp_port": 587,
               "subject": "Job shortlist for {date}: {count} roles",
               "watch_subject": "New on your watch list: {first}{more}"},
}


def _merge(base, over):
    out = dict(base)
    for k, v in (over or {}).items():
        out[k] = _merge(base[k], v) if isinstance(v, dict) and isinstance(base.get(k), dict) else v
    return out


def load(path=None):
    path = Path(path or os.environ.get("JOBSCOUT_CONFIG") or ROOT / "config.toml")
    user = tomllib.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    cfg = _merge(DEFAULTS, user)
    cfg["_root"] = str(path.parent if path.exists() else ROOT)
    return cfg


def resolve(cfg, rel):
    p = Path(rel)
    return p if p.is_absolute() else Path(cfg["_root"]) / p


def read_profile(cfg):
    p = resolve(cfg, cfg["profile"])
    return p.read_text(encoding="utf-8") if p.exists() else ""


def read_boards(cfg):
    """Boards from boards/<list>.txt, the config's extra list and the boards discovery found.
    Returns a sorted list of (ats, board)."""
    boards = set()
    files = [ROOT / "boards" / f"{name}.txt" for name in cfg["boards"]["lists"]]
    files.append(resolve(cfg, cfg["state_dir"]) / "boards-discovered.txt")
    lines = []
    for f in files:
        if f.exists():
            lines += f.read_text(encoding="utf-8").splitlines()
    lines += cfg["boards"]["extra"]
    for line in lines:
        b = parse_board_line(line)
        if b:
            boards.add(b)
    return sorted(boards)


def watch_boards(cfg):
    """The short watch list ([boards] watch plus state/watch-lookalike.txt), polled often by
    `python -m jobscout watch`."""
    extra = resolve(cfg, cfg["state_dir"]) / "watch-lookalike.txt"
    lines = list(cfg["boards"]["watch"])
    if extra.exists():
        lines += [l.split("#", 1)[0] for l in extra.read_text(encoding="utf-8").splitlines()]
    return sorted({b for b in map(parse_board_line, lines) if b})


def parse_board_line(line):
    """'<ats> <board>' -> (ats, board), or None for blank and comment lines."""
    line = line.split("#")[0].strip()
    if not line:
        return None
    ats, *rest = line.split()
    return (ats.lower(), " ".join(rest)) if rest else None
