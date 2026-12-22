"""Agent 1: the case setter. Prepares the day's set of about 5 cases.

Mock mode: picks from the hand-written bank in data/cases.json.
Live mode (to be wired): searches recent news, filings and statistics for new cases.
Either way, every candidate goes through the same quality gate, and every rejection is traced.

Run on its own (e.g. from a nightly scheduled job):  python3 -m agents.case_setter
"""
import json, random, time
from datetime import date

import store

SET_SIZE = 5
REPEAT_AFTER_DAYS = 7


def gate(case):
    """Quality gate: a case must have a single checkable answer, an exact definition and a source.
    Returns None if it passes, else the reason it was rejected."""
    if case.get("gate"):
        return case["gate"]
    if not case.get("answer"):
        return {"problem": "no checkable answer", "detail": "no published figure to score against"}
    if not case.get("source"):
        return {"problem": "no source", "detail": "answer has no source"}
    if len(case.get("definition", "")) < 20:
        return {"problem": "ambiguous definition", "detail": "definition too vague to score fairly"}
    return None


def weak_driver_types():
    """Driver types (penetration, lifespan, ...) you've been furthest off on, from past reviews."""
    worst = {}
    with store.db() as c:
        for r in c.execute("SELECT review FROM attempts WHERE review IS NOT NULL"):
            for a in json.loads(r["review"]).get("assumptions", []):
                if a.get("factor") and a["factor"] >= 1.5:
                    worst[a["type"]] = worst.get(a["type"], 0) + 1
    return sorted(worst, key=worst.get, reverse=True)


def _recent_attempts():
    with store.db() as c:
        return {r["case_id"]: r["submitted"] for r in
                c.execute("SELECT case_id, MAX(submitted) AS submitted FROM attempts GROUP BY case_id")}


def build_set(day=None, force=False, seed=None):
    day = day or date.today().isoformat()
    scope = f"set:{day}"
    with store.db() as c:
        existing = c.execute("SELECT * FROM sets WHERE day=?", (day,)).fetchone()
    if existing and not force:
        return get_set(day)

    rng = random.Random(seed if seed is not None else time.time())
    store.trace(scope, "case_setter", "preparing today's cases", {"bank_size": len(store.CASES), "target": SET_SIZE})

    passed, rejected = [], []
    for case in store.CASES:
        why = gate(case)
        if why:
            rejected.append({"id": case["id"], "question": case["question"], **why})
            store.trace(scope, "case_setter", "rejected by quality gate",
                        {"case": case["id"], "question": case["question"], **why})
        else:
            passed.append(case)

    done = _recent_attempts()
    now = time.time()
    fresh = [c for c in passed if c["id"] not in done]
    stale_ok = [c for c in passed if c["id"] in done and now - done[c["id"]] > REPEAT_AFTER_DAYS * 86400]
    weak = weak_driver_types()

    def score(case):
        types = {store.BENCH[k]["type"] for k in case["drivers"] if k in store.BENCH}
        bonus = sum(3 - i for i, t in enumerate(weak[:3]) if t in types)  # lean towards your weak spots
        return bonus + rng.random()

    pool = sorted(fresh, key=score, reverse=True) + sorted(stale_ok, key=score, reverse=True)
    chosen, industries, markets = [], set(), {"IN": 0, "SG": 0}
    for case in pool:  # first pass: no repeated industry, keep the two markets balanced
        if len(chosen) == SET_SIZE:
            break
        if case["industry"] in industries or markets[case["market"]] >= (SET_SIZE + 1) // 2:
            continue
        chosen.append(case); industries.add(case["industry"]); markets[case["market"]] += 1
    for case in pool:  # second pass: fill up if the first was too strict
        if len(chosen) == SET_SIZE:
            break
        if case not in chosen:
            chosen.append(case)

    ids = [c["id"] for c in chosen]
    store.trace(scope, "case_setter", "set ready", {
        "cases": ids, "repeats": [i for i in ids if i in done], "leaning_towards": weak[:3],
        "markets": {m: sum(c["market"] == m for c in chosen) for m in ("IN", "SG")},
        "short_by": max(0, SET_SIZE - len(ids))})
    with store.db() as c:
        c.execute("INSERT OR REPLACE INTO sets VALUES (?,?,?,?)", (day, now, json.dumps(ids), json.dumps(rejected)))
    return get_set(day)


def public_case(case):
    """What you see before answering: never the answer or the real driver values."""
    return {k: case[k] for k in ("id", "market", "industry", "difficulty", "question", "definition", "unit")} | \
        {"market_name": store.MARKETS[case["market"]], "custom": bool(case.get("custom")),
         "scored": case.get("answer") is not None}


def add_to_set(day, case_id):
    """Put a case you brought yourself into the day's set."""
    build_set(day)
    with store.db() as c:
        r = c.execute("SELECT case_ids FROM sets WHERE day=?", (day,)).fetchone()
        ids = json.loads(r["case_ids"])
        if case_id not in ids:
            ids.insert(0, case_id)
        c.execute("UPDATE sets SET case_ids=? WHERE day=?", (json.dumps(ids), day))
    store.trace(f"set:{day}", "case_setter", "added your own case", {"case": case_id})


def get_set(day):
    with store.db() as c:
        r = c.execute("SELECT * FROM sets WHERE day=?", (day,)).fetchone()
        tried = {a["case_id"]: dict(a) for a in c.execute(
            "SELECT case_id, id, factor, outcome FROM attempts WHERE day=? AND review IS NOT NULL", (day,))}
    if not r:
        return None
    cases = []
    for cid in json.loads(r["case_ids"]):
        pc = public_case(store.get_case(cid))
        if cid in tried:
            pc["attempt"] = tried[cid]
        cases.append(pc)
    return {"day": day, "cases": cases, "rejected": json.loads(r["rejected"])}


if __name__ == "__main__":
    store.init()
    s = build_set(force=True)
    print(f"{s['day']}: {len(s['cases'])} cases ready, {len(s['rejected'])} rejected by the quality gate")
