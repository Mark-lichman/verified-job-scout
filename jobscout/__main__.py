"""Command line: python -m jobscout <command>"""
import argparse
import sys

from . import config, pipeline
from .ats import SEARCHED, list_board, parse_url, verify
from .dedup import Ledger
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
    elif args.cmd == "applied":
        ledger = Ledger(config.resolve(cfg, cfg["state_dir"]), cfg.get("cooldown"))
        if args.action == "list":
            for row in ledger.applied:
                print(" | ".join(row.get(k, "") for k in ("date", "company", "title", "status", "url")))
            return 0
        company, title = args.company, args.title
        if args.url and not (company and title):
            ats, board, jid = parse_url(args.url)
            for p in list_board(ats, board) if ats not in SEARCHED else []:
                if p.job_id.lower() == jid.lower():
                    company, title = company or p.company, title or p.title
        if not (company and title):
            print("Could not read the company and title from that link. Pass --company and --title.")
            return 1
        ledger.add_applied(company, title, args.url, args.status)
        print(f"recorded: {company} | {title}")
    elif args.cmd == "board":
        cfg_terms = cfg["search"]["workday_terms"]
        for p in list_board(args.ats, " ".join(args.board), cfg_terms):
            print(f"{p.posted or '?':<10} | {p.title} | {p.location} | {p.url}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
