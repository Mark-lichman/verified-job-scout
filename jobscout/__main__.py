"""Command line: python -m jobscout <command>"""
import argparse
import sys

from . import config, factcheck, lookalike, pipeline, taste
from .ats import SEARCHED, list_board, parse_url, verify
from .dedup import CHECKIN_WINDOW, Ledger, checkin_due
from .registry import Registry, tier_for
from .sweep import Locked


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="jobscout", description="A daily job shortlist where every link is verified live.")
    ap.add_argument("--config", help="path to config.toml (default: ./config.toml or $JOBSCOUT_CONFIG)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="build today's shortlist and send it")
    r.add_argument("--dry-run", action="store_true", help="write the digest file only: no email, no state changes")
    r.add_argument("--tier", choices=["daily", "weekly", "full", "auto"],
                   help="which boards to sweep (default: [boards] tier in config, normally daily)")

    w = sub.add_parser("watch", help="poll the watch list; alert only when a new role appears")
    w.add_argument("--dry-run", action="store_true", help="show what would be alerted: no email, no state changes")

    bs = sub.add_parser("boards", help="build and inspect the board registry (state/boards.csv)")
    bsub = bs.add_subparsers(dest="action", required=True)
    imp = bsub.add_parser("import", help="add boards from a folder of ats-scrapers CSV lists (name,slug,url)")
    imp.add_argument("folder", help="e.g. a clone of github.com/kalil0321/ats-scrapers, folder ats-companies")
    bsub.add_parser("show", help="count registry boards by system and tag")
    pk = bsub.add_parser("pick", help="list the boards a tier would sweep")
    pk.add_argument("tier", choices=["daily", "weekly", "full", "watch", "auto"])

    v = sub.add_parser("verify", help="check whether posting links are open right now")
    v.add_argument("urls", nargs="+")

    a = sub.add_parser("applied", help="record or list applications, so they never come back")
    asub = a.add_subparsers(dest="action", required=True)
    add = asub.add_parser("add")
    add.add_argument("url", nargs="?", default="")
    add.add_argument("--company", default="")
    add.add_argument("--title", default="")
    add.add_argument("--status", default="applied")
    asub.add_parser("list")

    ck = sub.add_parser("checkin", help="pending applications that crossed three weeks: follow up or update the status")
    ck.add_argument("--all", action="store_true", help="every pending application past three weeks, not only this week's")

    sk = sub.add_parser("skip", help="you passed on a role: record why, so it never comes back and teaches the filters")
    sk.add_argument("url")
    sk.add_argument("reason", help='for example "requires RCM experience" or "onsite 5 days"')
    sk.add_argument("--company", default="")
    sk.add_argument("--title", default="")

    t = sub.add_parser("taste", help="what your skips say; --review proposes up to 3 filter changes")
    t.add_argument("--review", action="store_true")

    fc = sub.add_parser("factcheck", help="check outreach drafts for numbers and names that are not on file")
    fc.add_argument("drafts", help="a file of drafts, each headed '=== warm | Company' (or connect, cold, followup)")
    fc.add_argument("sources", nargs="*", help="extra files a draft may quote, such as the job post")

    lk = sub.add_parser("lookalikes", help="grow the watch list from companies you pursue")
    lsub = lk.add_subparsers(dest="action", required=True)
    lsub.add_parser("seeds", help="companies due a lookalike search")
    la = lsub.add_parser("add", help="add the boards of companies like a seed")
    la.add_argument("seed")
    la.add_argument("companies", nargs="+")
    lsub.add_parser("expire", help="drop lookalikes with no sent role in expire_days")

    b = sub.add_parser("board", help="list the open jobs on one board, e.g. 'board greenhouse abridge'")
    b.add_argument("ats")
    b.add_argument("board", nargs="+")

    args = ap.parse_args(argv)
    cfg = config.load(args.config)

    if args.cmd == "run":
        try:
            pipeline.run(cfg, dry_run=args.dry_run, tier=args.tier)
        except Locked as e:
            print(f"skipped: {e}")
            return 3
    elif args.cmd == "watch":
        try:
            pipeline.watch(cfg, dry_run=args.dry_run)
        except Locked as e:
            print(f"skipped: {e}")
            return 3
    elif args.cmd == "boards":
        reg = Registry(cfg, config.resolve(cfg, cfg["state_dir"]))
        if args.action == "import":
            added = reg.import_lists(args.folder)
            reg.save()
            print(f"registry: {added} boards added, {len(reg)} in {reg.path}")
            if not added:
                print("No boards added. Point at the folder that holds ats_<system>.csv files.")
        elif args.action == "show":
            for ats, tags in sorted(reg.counts().items()):
                print(f"{ats:<16} " + ", ".join(f"{t} {n}" for t, n in sorted(tags.items(), key=lambda x: -x[1])))
            print(f"{len(reg)} boards in {reg.path}")
        else:
            boards = reg.pick(tier_for(args.tier), config.read_boards(cfg), config.watch_boards(cfg))
            for a, b in boards:
                print(f"{a} {b}")
            print(f"# {len(boards)} boards", file=sys.stderr)
    elif args.cmd == "verify":
        bad = 0
        for u in args.urls:
            verdict, detail = verify(u)
            bad += verdict != "LIVE"
            print(f"{verdict:<10} {u} :: {detail}")
        return 1 if bad else 0
    elif args.cmd == "checkin":
        ledger = Ledger(config.resolve(cfg, cfg["state_dir"]), cfg.get("cooldown"))
        rows = checkin_due(ledger.applied, window=None if args.all else CHECKIN_WINDOW)
        for d, company, title, status, age in rows:
            print(f"{d} | {company} | {title} | {status or 'applied'} | {age} days")
        print(f"# {len(rows)} to check in on", file=sys.stderr)
    elif args.cmd == "skip":
        return main_applied(cfg, args.url, args.company, args.title, f"skipped: {args.reason}")
    elif args.cmd == "taste":
        ledger = Ledger(config.resolve(cfg, cfg["state_dir"]), cfg.get("cooldown"))
        print(taste.report(ledger.applied, args.review, cfg["taste"]["max_proposals"]))
    elif args.cmd == "factcheck":
        from pathlib import Path
        read = lambda p: Path(p).read_text(encoding="utf-8") if Path(p).exists() else ""
        facts = config.resolve(cfg, cfg["factcheck"]["facts"]) if cfg["factcheck"]["facts"] else None
        state = config.resolve(cfg, cfg["state_dir"])
        src = factcheck.Sources(config.read_profile(cfg), read(facts) if facts else "",
                                read(state / "applied.csv"), *[read(s) for s in args.sources])
        blocked = 0
        for i, (kind, company, text) in enumerate(factcheck.parse_drafts(read(args.drafts)), 1):
            why = factcheck.check_draft(kind, text, src)
            blocked += bool(why)
            print(f"BLOCK {i} {kind} {company} :: {'; '.join(why)}" if why else f"PASS {i} {kind} {company}")
        return 1 if blocked else 0
    elif args.cmd == "lookalikes":
        state = config.resolve(cfg, cfg["state_dir"])
        opts = cfg["lookalikes"]
        ledger = Ledger(state, cfg.get("cooldown"))
        if args.action == "seeds":
            print("\n".join(lookalike.seeds(ledger.applied, state, opts)) or "no seeds due")
        elif args.action == "add":
            reg = Registry(cfg, state)
            own = [b for b in map(config.parse_board_line, cfg["boards"]["watch"]) if b]
            print("\n".join(lookalike.add(args.seed, args.companies, reg, state, own, opts)))
        else:
            sent = []
            if ledger.seen_path.exists():
                for line in ledger.seen_path.read_text(encoding="utf-8").splitlines():
                    f = line.split("\t")
                    if len(f) >= 5:
                        sent.append((f[1], f[4]))
            print("\n".join("EXPIRED " + l for l in lookalike.expire(state, sent, opts)) or "nothing expired")
    elif args.cmd == "applied":
        if args.action == "list":
            ledger = Ledger(config.resolve(cfg, cfg["state_dir"]), cfg.get("cooldown"))
            for row in ledger.applied:
                print(" | ".join(row.get(k, "") for k in ("date", "company", "title", "status", "url")))
            return 0
        return main_applied(cfg, args.url, args.company, args.title, args.status)
    elif args.cmd == "board":
        cfg_terms = cfg["search"]["workday_terms"]
        for p in list_board(args.ats, " ".join(args.board), cfg_terms):
            print(f"{p.posted or '?':<10} | {p.title} | {p.location} | {p.url}")
    return 0


def main_applied(cfg, url, company, title, status):
    """Record an application or a skip. Reads company and title from the board when not given."""
    ledger = Ledger(config.resolve(cfg, cfg["state_dir"]), cfg.get("cooldown"))
    if url and not (company and title):
        ats, board, jid = parse_url(url)
        for p in list_board(ats, board) if ats not in SEARCHED else []:
            if p.job_id.lower() == jid.lower():
                company, title = company or p.company, title or p.title
    if not (company and title):
        print("Could not read the company and title from that link. Pass --company and --title.")
        return 1
    ledger.add_applied(company, title, url, status)
    print(f"recorded: {company} | {title} | {status}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
