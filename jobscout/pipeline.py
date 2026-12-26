"""One run: pick boards, sweep them, keep what is new, filter, dedupe, check pay, score, send.

The core guarantee: every posting in the shortlist came from a call to the employer's own job
board API during this run, so it was open when the shortlist was built. Search results and
community boards only ever add BOARDS to sweep, never postings to report.

With the change log on (the default), a run looks only at jobs whose IDs are new since the last
run on that board. See changelog.py for the rules.
"""
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path

from . import comp, community, config, digest, lodelock, notify
from .ats import SUPPORTED, fetch_detail
from .ats import verify as ats_verify
from .changelog import RELIST_MIN, ChangeLog, History
from . import factcheck, taste
from .dedup import Ledger, url_key
from .discover import discover
from .filters import Filter
from .registry import Registry, key, tier_for
from .score import Scorer
from .sweep import Locked, state_lock, sweep


class Run:
    """What one sweep found, counted by system and by drop reason."""

    def __init__(self):
        self.by_system = {}       # ats -> Counter(boards, found, new, matched, sent, answer <status>)
        self.drops = Counter()    # reason -> postings dropped
        self.near = []            # near-miss postings
        self.closed = []          # applied postings whose job left the board
        self.held = []            # postings held back by a cooldown (dedup.Ledger.cooldown)
        self.candidates = []

    def count(self, ats, what, n=1):
        self.by_system.setdefault(ats, Counter())[what] += n

    def total(self, what):
        return sum(c[what] for c in self.by_system.values())

    def system_lines(self):
        out = {}
        for ats, c in sorted(self.by_system.items()):
            names = {"answer 404": "gone", "answer 429": "rate limited", "answer -1": "no answer"}
            bad = ", ".join(f"{c[k]} {label}" for k, label in names.items() if c[k])
            out[ats] = (f"{c['boards']} boards, {c['found']} open, {c['new']} new, {c['matched']} matched, "
                        f"{c['sent']} sent" + (f" ({bad})" if bad else ""))
        return out


def collect(results, reg, changes, ledger, flt, listed, seed_only=False, history=None):
    """Sweep results -> candidate postings. Applies the change log, the board's industry tag,
    the title, age and location rules, the repost history, the sent and applied memory, and
    in-run duplicates."""
    run = Run()
    listed = {key(a, b) for a, b in listed}
    seen_jobs, seen_roles = set(), set()
    for (ats, board), (status, postings) in sorted(results.items()):
        run.count(ats, "boards")
        run.count(ats, f"answer {status}")
        run.count(ats, "found", len(postings))
        reg.record(ats, board, status, postings)
        if changes is None:
            new = postings
        else:
            ch = changes.update(ats, board, status, postings, seed_only=seed_only)
            new = ch.new
            if ch.first and seed_only and status == 200:
                run.count(ats, "seeded")
            run.closed += [(ats, board, title, url) for _, title, url in ch.removed
                           if url and url_key(url) in ledger.applied_urls]
            if history is not None:
                for jid, title, _url in ch.removed:
                    if flt.title_ok(title or ""):
                        history.closed(ats, board, jid, title)
        run.count(ats, "new", len(new))
        if key(ats, board) not in listed and not reg.in_industry(ats, board):
            run.drops["board outside your industry"] += len(new)
            continue
        for p in new:
            reason = flt.why_not(p)
            if reason == "title" and flt.near_miss(p):
                run.near.append(p)
            if not reason and history is not None:
                before = history.prior(ats, board, p.title, p.job_id)
                if len(before) >= RELIST_MIN:
                    reason = "reposted"
                elif before:
                    p.extra["reposted"] = before[-1]
            if not reason:
                st = ledger.status(p)
                reason = None if st == "NEW" else st.lower()
                if st == "COOLDOWN":
                    run.held.append(p)
            keys = Ledger._keys(p.company, p.title, p.url)
            if not reason and (p.key in seen_jobs or not keys.isdisjoint(seen_roles)):
                reason = "duplicate"
            if reason:
                run.drops[reason] += 1
                continue
            seen_jobs.add(p.key)
            seen_roles |= keys
            run.count(ats, "matched")
            run.candidates.append(p)
    return run


def check_pay(postings, floor, run):
    """Full posting text, then the pay gate (pay ranges sit at the end of a posting)."""
    with ThreadPoolExecutor(max_workers=8) as pool:
        postings = list(pool.map(fetch_detail, postings))
    out = []
    for p in postings:
        verdict, label = comp.check(p, floor)
        p.extra.update(comp=verdict, comp_label=label)
        if verdict == "BELOW_FLOOR":
            run.drops["below pay floor"] += 1
        else:
            out.append(p)
    return out


def run(cfg, dry_run=False, tier=None, log=print):
    tier = tier_for(tier or cfg["boards"]["tier"])
    if tier == "watch":
        return watch(cfg, dry_run, log)
    state = config.resolve(cfg, cfg["state_dir"])
    ledger = Ledger(state, cfg.get("cooldown"))
    flt = Filter(cfg["search"])
    reg = Registry(cfg, state)
    own = set(config.read_boards(cfg))
    watch_list = config.watch_boards(cfg)
    log(f"boards: {len(own)} in your lists, {len(watch_list)} on the watch list, {len(reg)} in the registry")

    # 1. Discovery adds boards, never postings.
    new_boards, _, exa = discover(cfg, own, log)
    if cfg["community"]["mindtheproduct"]:
        mtp = community.mindtheproduct(cfg["search"]["max_age_days"])
        found = {(p.ats, p.board) for p in mtp if p.ats in SUPPORTED and p.board and flt.title_ok(p.title)}
        log(f"community: Mind the Product had {len(mtp)} recent jobs on {len(found)} supported boards")
        new_boards |= {b for b in found if b not in own}
    own |= new_boards
    boards = reg.pick(tier, own, watch_list)
    log(f"sweep: {len(boards)} boards in the {tier} tier")

    # 2. Sweep every board through its own API, then keep only what is new since the last run.
    changes = ChangeLog(state) if cfg["changelog"]["enabled"] else None
    history = History(state) if changes else None
    with state_lock(state):
        results = sweep(boards, cfg["search"]["workday_terms"], log)
        r = collect(results, reg, changes, ledger, flt, set(own) | set(watch_list), history=history)
        kept = r.candidates
        log(f"sweep: {r.total('found')} open jobs, {r.total('new')} new since the last run" if changes else
            f"sweep: {r.total('found')} open jobs")
        log(f"filter: kept {len(kept)}; dropped {dict(r.drops)}")

        cap = cfg["scoring"]["max_candidates"]
        if len(kept) > cap:
            kept.sort(key=lambda p: p.posted or "", reverse=True)
            log(f"filter: {len(kept)} matches is over max_candidates ({cap}); keeping the {cap} newest. "
                "The rest stay new for the next run.")
            for p in kept[cap:]:
                if changes:
                    changes.forget(p)
            r.drops["over max_candidates"] += len(kept) - cap
            kept = kept[:cap]

        # 3. Pay, then score with Claude and keep the best.
        survivors = check_pay(kept, cfg["pay"]["floor"], r)
        scorer = Scorer(cfg, config.read_profile(cfg))
        ranked = scorer.score(survivors, log)
        r.drops["profile rules"] += len(survivors) - len(ranked)
        # Claude's lines must not state a number about you that is on no page (factcheck.py),
        # then skips you logged with a reason lower the score of roles that ask for the same thing.
        removed = 0
        if cfg["factcheck"]["enabled"]:
            facts = config.resolve(cfg, cfg["factcheck"]["facts"]) if cfg["factcheck"]["facts"] else None
            removed = factcheck.gate_postings(ranked, scorer.profile,
                                              facts.read_text(encoding="utf-8") if facts and facts.exists() else "")
        skips, _ = taste.split(ledger.applied)
        taste.apply_concerns(ranked, skips, cfg["taste"]["penalty"])
        if any(p.extra.get("score") is not None for p in ranked):
            ranked.sort(key=lambda p: p.extra.get("score") or 0, reverse=True)
        final = ranked[: cfg["scoring"]["max_results"]]
        for p in final:
            r.count(p.ats, "sent")

        stats = {"tier": tier, "boards": len(boards), "open jobs": r.total("found")}
        if changes:
            stats["new since last run"] = r.total("new")
        stats.update({"matched": len(r.candidates), "sent": len(final),
                      "dropped": digest.counts_line(+r.drops)})
        if r.closed:
            stats["applied roles now closed"] = len(r.closed)
        if removed:
            stats["lines removed by the fact check"] = removed
        if scorer.tokens_in:
            stats["Claude tokens"] = f"{scorer.tokens_in} in / {scorer.tokens_out} out"
        if exa.calls:
            stats["Exa cost"] = f"${exa.cost:.3f}"
        for ats, line in r.system_lines().items():
            stats[ats] = line
        for ats, board, title, url in r.closed:
            log(f"closed: an application's posting left its board: {title} ({ats} {board}) {url}")

        # 4. Write, send, remember.
        near = r.near[: cfg["search"]["near_miss_max"]]
        md = digest.markdown(final, stats, cfg["scoring"], near, held=r.held)
        out_dir = config.resolve(cfg, cfg["digest_dir"])
        out_dir.mkdir(parents=True, exist_ok=True)
        today = date.today().isoformat()
        (out_dir / f"{today}.md").write_text(md, encoding="utf-8")
        html_body = digest.to_html(md)
        (out_dir / f"{today}.html").write_text(html_body, encoding="utf-8")
        write_stats(out_dir / f"{today}-stats.json", tier, r)
        log(f"digest: {len(final)} roles written to {out_dir / (today + '.md')}")
        if dry_run:
            log("dry run: nothing sent, nothing recorded (the change log and registry are unchanged)")
            return final
        subject = cfg["notify"]["subject"].format(date=today, count=len(final))
        if final and notify.send(cfg, subject, md, html_body, log):
            log(f"notify: sent by {cfg['notify']['method']}")
        ledger.record_sent(final)
        if changes:
            changes.save()
            history.save()
        reg.save()
    if new_boards:
        with (Path(state) / "boards-discovered.txt").open("a", encoding="utf-8") as f:
            f.writelines(f"{a} {b}  # found {today}\n" for a, b in sorted(new_boards))
    # 5. Optional: share the companies and roles with Lodelock. Nothing about you is sent.
    if cfg["lodelock"]["enabled"]:
        lodelock.send(cfg, results, reg, set(own) | set(watch_list), log)
    return final


def write_stats(path, tier, r):
    path.write_text(json.dumps({"tier": tier, "at": datetime.now().isoformat(timespec="seconds"),
                                "by_system": r.by_system, "drops": r.drops, "near_misses": len(r.near),
                                "applied_closed": len(r.closed)}, indent=1, default=dict), encoding="utf-8")


def verify_live(postings, run, check=None):
    """Re-check each posting on the employer's own board right before an alert goes out, the
    same check `python -m jobscout verify` runs. Only LIVE postings are alerted. A board list
    call can be minutes old, and a role can be pulled in between. The check time goes in the alert."""
    check = check or ats_verify
    out = []
    for p in postings:
        verdict, detail = check(p.url)
        p.verified = verdict
        if verdict == "LIVE":
            p.extra["verified_at"] = datetime.now().strftime("%H:%M")
            out.append(p)
        else:
            run.drops[f"not live at alert time ({verdict.lower()})"] += 1
    return out


def read_alerted(path):
    if not path.exists():
        return set()
    return {line.split("\t")[0] for line in path.read_text(encoding="utf-8").splitlines() if line.strip()}


def watch(cfg, dry_run=False, log=print):
    """Poll the watch list and alert only when a NEW role appears. Run it often (every 15
    minutes is fine for a short list). The first look at a board saves a starting point and
    sends nothing. A role is never alerted twice (state/alerted.tsv), and alerted roles are
    recorded as sent, so the daily shortlist does not repeat them."""
    boards = config.watch_boards(cfg)
    if not boards:
        log("watch: no boards in [boards] watch, nothing to do")
        return []
    state = config.resolve(cfg, cfg["state_dir"])
    ledger = Ledger(state, cfg.get("cooldown"))
    reg = Registry(cfg, state)
    changes = ChangeLog(state)
    history = History(state)
    alerted_path = Path(state) / "alerted.tsv"
    alerted = read_alerted(alerted_path)
    with state_lock(state):
        results = sweep(boards, cfg["search"]["workday_terms"], log)
        r = collect(results, reg, changes, ledger, Filter(cfg["search"]), boards, seed_only=True, history=history)
        fresh = []
        for p in r.candidates:
            if url_key(p.url) in alerted:
                r.drops["already alerted"] += 1
            else:
                fresh.append(p)
        fresh = check_pay(fresh, cfg["pay"]["floor"], r)
        fresh = verify_live(fresh, r)
        seeded = r.total("seeded")
        log(f"watch: {len(boards)} boards, {r.total('new')} new jobs, {len(fresh)} to alert; dropped {dict(r.drops)}"
            + (f"; first look at {seeded} boards saved as a starting point, no alert" if seeded else ""))
        if dry_run:
            log("dry run: nothing sent, nothing recorded")
            return fresh
        sent = True
        if fresh:
            md = digest.alert_markdown(fresh)
            out_dir = config.resolve(cfg, cfg["digest_dir"])
            out_dir.mkdir(parents=True, exist_ok=True)
            with (out_dir / f"watch-{date.today().isoformat()}.md").open("a", encoding="utf-8") as f:
                f.write(md + "\n")
            first = f"{fresh[0].title} at {fresh[0].company}"
            more = f" and {len(fresh) - 1} more" if len(fresh) > 1 else ""
            subject = cfg["notify"]["watch_subject"].format(first=first, more=more, count=len(fresh))
            sent = notify.send(cfg, subject, md, digest.to_html(md), log)
            if sent:
                stamp = datetime.now().isoformat(timespec="minutes")
                with alerted_path.open("a", encoding="utf-8") as f:
                    for p in fresh:
                        f.write("\t".join([url_key(p.url), stamp, p.company, p.title, p.url]).replace("\n", " ") + "\n")
                ledger.record_sent(fresh)
                log(f"watch: alerted {len(fresh)} new roles by {cfg['notify']['method']}")
        if sent:
            changes.save()
            history.save()
            reg.save()
        else:
            log("watch: the alert was not sent; the change log is unchanged so the next run tries again")
    return fresh


__all__ = ["run", "watch", "collect", "Locked"]
