"""Rule checks on text written about you, before it reaches the digest. No AI.

Two uses:
- In each run, the "why", "concern" and "lead_with" lines Claude writes are checked against
  your profile (and [factcheck] facts file, if set) plus the posting. A line with a number
  that is in neither, or with an em or en dash, is removed and counted in the run stats.
- `python -m jobscout factcheck drafts.txt [post.txt ...]` checks your own outreach drafts.
  One block per draft, headed `=== connect | Company` (300 characters at most),
  `=== warm | Company` (75 words), `=== cold | Company` or `=== followup | Company` (120 words).
  A draft is also blocked for a capitalized name that is in no source, and for stock phrases.

Facts file format: one claim per line. Tag a rough figure `[estimate]`: a draft that states
an estimate as a fact is blocked.
"""
import re

LIMITS = {"connect": ("chars", 300), "warm": ("words", 75), "cold": ("words", 120), "followup": ("words", 120)}
BANNED = ["hope this finds you well", "hope you are well", "reach out", "touch base", "circle back", "synergy",
          "passionate", "excited to", "leverage", "game-changer", "game changer", "rockstar", "pick your brain",
          "thought leader", "world-class", "best-in-class", "i came across your profile", "just wanted to",
          "quick question", "would love to connect", "perfect fit", "unique opportunity"]
COMMON = set("""I Hi Hello Hey Dear Thanks Thank Best Regards Cheers Monday Tuesday Wednesday Thursday Friday
Saturday Sunday January February March April May June July August September October November December Jan Feb
Mar Apr Jun Jul Aug Sep Sept Oct Nov Dec AI PM CPO CEO CTO VP US USA LinkedIn Series Seed Product Head
Director Senior Staff Principal""".split())
NUM = re.compile(r"\$?\d[\d,]*(?:\.\d+)?(?:%|x(?![a-z])|[kKmM](?![a-zA-Z])|\+)?")
NAME = re.compile(r"\b[A-Z][a-zA-Z'&.-]*(?:\s+[A-Z][a-zA-Z'&.-]*)*")
DASH = re.compile("[–—]")


def core(n):
    """'$1M+' -> '1m', '2.4x' -> '2.4', '50%' -> '50', '$500K' -> '500k'."""
    return n.lower().replace("$", "").replace(",", "").replace(" ", "").rstrip("+").rstrip("%").rstrip("x")


class Sources:
    def __init__(self, *texts):
        self.text = "\n".join(t for t in texts if t)
        est = "\n".join(l for l in self.text.splitlines() if "[estimate]" in l)
        rest = self.text.replace(est, "") if est else self.text
        self.nums = {core(n) for n in NUM.findall(rest)}
        self.estimates = {core(n) for n in NUM.findall(est)}


def number_problems(text, src):
    why = []
    for m in NUM.finditer(text):
        after = text[m.end():m.end() + 16].lower()
        if re.match(r"\s*-?\s*min", after) or re.match(r"\s*(to|or)\s*\d+\s*-?\s*min", after):
            continue  # "a 20-minute call": an ask, not a claim
        c = core(m.group())
        if c in src.estimates and c not in src.nums:
            why.append(f"estimate stated as fact: {m.group().strip()}")
        elif c not in src.nums:
            why.append(f"number not on file: {m.group().strip()}")
    return why


def check_line(text, src):
    """For lines Claude wrote: numbers and dashes only (company and product names are fine)."""
    why = number_problems(text, src)
    if DASH.search(text):
        why.append("em or en dash")
    return why


def check_draft(kind, text, src):
    why = []
    if DASH.search(text):
        why.append("em or en dash")
    low = text.lower()
    why += [f'stock phrase "{b}"' for b in BANNED if b in low]
    unit, cap = LIMITS.get(kind, ("words", 120))
    size = len(text.strip()) if unit == "chars" else len(text.split())
    if size > cap:
        why.append(f"{size} {unit}, limit {cap}")
    why += number_problems(text, src)
    starts = {0} | {m.end() for m in re.finditer(r"[.!?:]\s+|\n\s*", text)}
    for m in NAME.finditer(text):
        if m.start() in starts and len(m.group().split()) == 1:
            continue  # one capitalized word opening a sentence
        for w in m.group().split():
            w = w.strip(".'&-")
            if len(w) > 1 and w not in COMMON and w not in src.text:
                why.append(f"name not on file: {w}")
    return list(dict.fromkeys(why))


def parse_drafts(text):
    blocks, cur = [], None
    for line in text.splitlines():
        m = re.match(r"===\s*(\w+)\s*\|\s*(.+)", line)
        if m:
            cur = [m.group(1).lower(), m.group(2).strip(), []]
            blocks.append(cur)
        elif cur is not None:
            cur[2].append(line)
    return [(k, c, "\n".join(b).strip()) for k, c, b in blocks]


def gate_postings(postings, profile, facts=""):
    """Remove Claude-written lines that fail check_line. Returns how many were removed."""
    removed = 0
    for p in postings:
        src = Sources(profile, facts, p.title, p.company, p.location, p.extra.get("comp_label", ""), p.description)
        for k in ("why", "concern", "lead_with"):
            line = p.extra.get(k) or ""
            if line and check_line(line, src):
                p.extra[k] = ""
                removed += 1
    return removed
