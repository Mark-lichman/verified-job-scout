"""Sweep many boards politely: per-system parallelism limits, pauses, and a lock on the state.

Limits come from a sweep of about 14,000 boards: Greenhouse answered 429 for hundreds of boards
at 24 parallel requests and still for some at 8. Workday answered 429 to serial requests after
a burst of about 40 boards, so it runs one board at a time with a pause. Paylocity answered
429 for 7 of 40 boards at 8 parallel requests.
"""
import os
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from .ats import fetch_board

WORKERS = {"ashby": 24, "lever": 16, "greenhouse": 6, "smartrecruiters": 8, "workable": 4,
           "rippling": 8, "teamtailor": 8, "paylocity": 2, "icims": 4, "workday": 1}
PAUSE = {"workday": 3.0, "paylocity": 0.5}  # seconds after each board, per worker
LOCK_STALE = 6 * 3600


def sweep(boards, terms=(), log=print, fetch=fetch_board, pause=time.sleep):
    """Fetch every (ats, board). Returns {(ats, board): (status, postings)}. Systems run side by
    side, each within its own parallelism limit."""
    by_ats = {}
    for ats, board in boards:
        by_ats.setdefault(ats, []).append(board)
    results = {}

    def one_system(ats):
        t0 = time.time()

        def one(board):
            res = fetch(ats, board, terms)
            if PAUSE.get(ats):
                pause(PAUSE[ats])
            return board, res

        with ThreadPoolExecutor(WORKERS.get(ats, 4)) as pool:
            got = list(pool.map(one, by_ats[ats]))
        codes = {}
        for _board, (status, _) in got:
            codes[status] = codes.get(status, 0) + 1
        log(f"sweep: {ats} {len(got)} boards in {time.time() - t0:.0f}s, answers {dict(sorted(codes.items()))}")
        if len(got) >= 5 and not codes.get(200):
            # A whole system that answers nothing reads the same as "no new jobs" in the shortlist.
            log(f"sweep: WARNING {ats} answered no board with 200. Its jobs are missing from this run.")
        return ats, got

    if by_ats:
        with ThreadPoolExecutor(len(by_ats)) as pool:
            for ats, got in pool.map(one_system, sorted(by_ats)):
                for board, res in got:
                    results[(ats, board)] = res
    return results


class Locked(Exception):
    pass


@contextmanager
def state_lock(state_dir):
    """One sweep at a time: the watch and the daily run rewrite the same snapshot files.
    A lock older than six hours is treated as left over from a crash."""
    Path(state_dir).mkdir(parents=True, exist_ok=True)
    lock = Path(state_dir) / "sweep.lock"
    for _ in range(2):
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except FileExistsError:
            if time.time() - lock.stat().st_mtime < LOCK_STALE:
                raise Locked(f"another sweep holds {lock}: {lock.read_text(encoding='utf-8', errors='replace')}") from None
            lock.unlink(missing_ok=True)
    else:
        raise Locked(f"could not take {lock}")
    os.write(fd, f"pid {os.getpid()} since {datetime.now().isoformat(timespec='seconds')}".encode())
    os.close(fd)
    try:
        yield
    finally:
        lock.unlink(missing_ok=True)
