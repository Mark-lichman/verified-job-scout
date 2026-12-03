"""Shared helpers for the offline tests."""
import os
from datetime import date, timedelta

from jobscout import config
from jobscout.ats import Posting

RECENT = (date.today() - timedelta(days=3)).isoformat()


def job(i, title="Senior Product Manager", loc="Remote", posted=RECENT, comp="", board="acmehealth"):
    return Posting("ashby", board, i, title, "Acme Health", loc, f"https://jobs.ashbyhq.com/{board}/{i}",
                   posted=posted, remote=loc == "Remote", comp_text=comp,
                   description="We help patients and clinicians. Health care for everyone.")


def make_cfg(tmp, **over):
    user = {"state_dir": os.path.join(tmp, "state"), "digest_dir": os.path.join(tmp, "digests"),
            "profile": os.path.join(tmp, "no-profile.md"),
            "boards": {"lists": [], "extra": ["ashby acmehealth"], "watch": []},
            "discovery": {"enabled": False}, "registry": {"overrides": os.path.join(tmp, "overrides.txt")}}
    for k, v in over.items():
        user[k] = dict(user.get(k, {}), **v) if isinstance(v, dict) else v
    cfg = config._merge(config.DEFAULTS, user)
    cfg["_root"] = tmp
    return cfg
