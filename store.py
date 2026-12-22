"""Local storage: SQLite for sets, attempts and reference cards; a JSONL file for agent traces.
Everything stays on this machine."""
import json, os, sqlite3, time

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")
DB_PATH = os.path.join(DATA, "educated_guess.db")
TRACE_PATH = os.path.join(DATA, "traces.jsonl")

SCHEMA = """
CREATE TABLE IF NOT EXISTS sets     (day TEXT PRIMARY KEY, created REAL, case_ids TEXT, rejected TEXT);
CREATE TABLE IF NOT EXISTS attempts (id INTEGER PRIMARY KEY AUTOINCREMENT, case_id TEXT, day TEXT,
                                     started REAL, submitted REAL, seconds REAL, reasoning TEXT, tree TEXT,
                                     final REAL, low REAL, high REAL, review TEXT, factor REAL,
                                     in_range INTEGER, outcome TEXT, notes TEXT);
CREATE TABLE IF NOT EXISTS cards    (driver_key TEXT PRIMARY KEY, created REAL, card TEXT, due REAL,
                                     interval_days REAL, reps INTEGER, lapses INTEGER, from_attempt INTEGER);
CREATE TABLE IF NOT EXISTS custom_cases (id TEXT PRIMARY KEY, created REAL, question TEXT, market TEXT, vet TEXT, case_json TEXT);
CREATE TABLE IF NOT EXISTS verified (driver_key TEXT PRIMARY KEY, ts REAL, status TEXT, value REAL,
                                     source TEXT, url TEXT, note TEXT, hook TEXT);
CREATE TABLE IF NOT EXISTS disputes (id INTEGER PRIMARY KEY AUTOINCREMENT, attempt_id INTEGER, finding TEXT,
                                     note TEXT, ts REAL);
"""


def db():
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    return c


def init():
    os.makedirs(DATA, exist_ok=True)
    with db() as c:
        c.executescript(SCHEMA)
    apply_verified()


def _load(name):
    with open(os.path.join(DATA, name)) as f:
        return json.load(f)


BENCH = {k: dict(v, key=k, bank_value=v["value"], verified=False, source="benchmark bank (from memory, unverified)")
         for k, v in _load("benchmarks.json").items() if not k.startswith("_")}


def apply_verified():
    """Benchmarks the live researcher checked against a source replace the bank's figures."""
    with db() as c:
        rows = [dict(r) for r in c.execute("SELECT * FROM verified")]
    for r in rows:
        b = BENCH.get(r["driver_key"])
        if not b:
            continue
        if r["status"] in ("confirmed", "corrected") and r["value"]:
            b.update(value=r["value"], verified=True, source=r["source"], url=r["url"], check_note=r["note"],
                     hook=r["hook"] or b["hook"])
        else:
            b.update(check_note=r["note"])  # searched, but no source backed it: keep the bank figure, flagged


def save_verified(key, status, value, source, url, note, hook):
    with db() as c:
        c.execute("INSERT OR REPLACE INTO verified VALUES (?,?,?,?,?,?,?,?)",
                  (key, time.time(), status, value, source, url, note, hook))
    apply_verified()
CASES = _load("cases.json")
CASE_BY_ID = {c["id"]: c for c in CASES}
MARKETS = {"IN": "India", "SG": "Singapore"}


def get_case(cid):
    """A bank case, or one you added yourself."""
    if cid in CASE_BY_ID:
        return CASE_BY_ID[cid]
    with db() as c:
        r = c.execute("SELECT case_json FROM custom_cases WHERE id=?", (cid,)).fetchone()
    if not r:
        raise KeyError(f"unknown case {cid}")
    return json.loads(r["case_json"])


def add_custom(case, vet, prefix="custom"):
    """A case you brought (custom-N) or one the live case setter found (fresh-N)."""
    with db() as c:
        n = c.execute("SELECT COUNT(*) FROM custom_cases WHERE id LIKE ?", (prefix + "-%",)).fetchone()[0] + 1
        case = dict(case, id=f"{prefix}-{n}")
        c.execute("INSERT INTO custom_cases VALUES (?,?,?,?,?,?)",
                  (case["id"], time.time(), case["question"], case["market"], json.dumps(vet), json.dumps(case)))
    return case


def trace(scope, agent, event, detail=None, mode="mock"):
    """scope: what the trace belongs to, e.g. 'set:2026-12-22' or 'attempt:7'."""
    rec = {"ts": time.time(), "scope": scope, "agent": agent, "event": event, "detail": detail or {}, "mode": mode}
    with open(TRACE_PATH, "a") as f:
        f.write(json.dumps(rec) + "\n")
    return rec


def traces(scope=None, limit=300):
    if not os.path.exists(TRACE_PATH):
        return []
    with open(TRACE_PATH) as f:
        out = [json.loads(l) for l in f if l.strip()]
    if scope:
        out = [r for r in out if r["scope"] == scope]
    return out[-limit:]
