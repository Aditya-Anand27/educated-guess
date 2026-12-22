"""Agent 1: the case setter. Prepares the day's set of about 5 cases.

Mock mode: picks from the hand-written bank in data/cases.json.
Live mode: also finds fresh cases. Claude searches recent statistics and filings for figures that make
good guesstimates, and the code keeps a case only if its source page came back from the search.
Either way, every candidate goes through the same quality gate, and every rejection is traced.

Run on its own (e.g. from a nightly scheduled job):  python3 -m agents.case_setter
In live mode that also finds 2 fresh cases (about $0.40); add --mock to skip.
"""
import json, random, sys, time
from datetime import date

import engine
import store
from agents import llm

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
        {"market_name": store.MARKETS[case["market"]], "custom": bool(case.get("custom")), "fresh": bool(case.get("fresh")),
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


# ---------- live: fresh cases from recent published figures ----------

FIND_SYSTEM = """You find material for MBA case-interview guesstimates ("market sizing" questions). Search for
recent published figures (2023 or later) from credible sources: government statistics, regulators, industry
bodies, company filings. A good figure:
- answers a question a candidate can reason towards from everyday drivers (people x share x frequency x
  amount, or population / people served by each), NOT a count of a category they could only recall;
- has a clear definition (what counts, which period, which area);
- is a single number, and credible sources roughly agree on it.
For each candidate report the figure, unit, definition, period, publisher, year and the page it came from."""

PICK_SYSTEM = """From the research notes, write guesstimate cases. Each needs a figure from a page in the list
given (url must be one of them). question: how an interviewer would ask it, naming the market and the period.
definition: exactly what counts, so the answer can be scored fairly. answer: the figure as a plain number
with optional scale words ("1.2 crore", "6.5M", "830000"). kind: stock (how many exist) or flow (per period).
drivers: the benchmark drivers from the list a good tree would use (at least two). difficulty 1-5 for an MBA
student. growth: true only for sales in a growing market. Skip any candidate that doesn't meet the bar."""


def _pick_schema(market_keys, urls, n):
    s = {"type": "string"}
    return {"type": "object", "additionalProperties": False, "required": ["cases"],
            "properties": {"cases": {"type": "array", "items": {
                "type": "object", "additionalProperties": False,
                "required": ["market", "industry", "question", "definition", "unit", "kind", "period", "answer",
                             "source", "url", "drivers", "difficulty", "growth"],
                "properties": {
                    "market": {"type": "string", "enum": ["IN", "SG"]}, "industry": s, "question": s,
                    "definition": s, "unit": s, "kind": {"type": "string", "enum": ["stock", "flow"]},
                    "period": {"type": "string", "enum": ["none", "day", "month", "year"]}, "answer": s,
                    "source": s, "url": {"type": "string", "enum": sorted(urls)[:60] + ["none"]},
                    "drivers": {"type": "array", "items": {"type": "string", "enum": market_keys}},
                    "difficulty": {"type": "integer", "enum": [1, 2, 3, 4, 5]}, "growth": {"type": "boolean"}}}}}}


def _fresh_cases():
    with store.db() as c:
        return [json.loads(r["case_json"]) for r in c.execute("SELECT case_json FROM custom_cases WHERE id LIKE 'fresh-%'")]


def find_fresh(day=None, n=2):
    """Search for n new cases (one per market where possible), gate them, and add them to the day's set."""
    day = day or date.today().isoformat()
    scope = f"set:{day}"
    if not llm.is_live():
        raise ValueError("live mode is off")
    build_set(day)
    current = get_set(day)["cases"]
    avoid = sorted({c["industry"] for c in current} | {c["industry"] for c in _fresh_cases()})
    avoid_q = [c["question"] for c in _fresh_cases()][-10:]
    weak = weak_driver_types()
    bench = [b for b in store.BENCH.values()]
    listing = "\n".join(f"- {b['key']} ({b['market']}): {b['label']}" for b in bench)
    ask = (f"Find {n + 2} candidates: about half for India, half for Singapore.\n"
           f"Avoid these industries: {', '.join(avoid)}.\n"
           + (f"Prefer questions whose tree needs these kinds of assumption: {', '.join(weak[:3])}.\n" if weak else "")
           + (f"Don't repeat: {'; '.join(avoid_q)}\n" if avoid_q else ""))
    store.trace(scope, "case_setter", "searching for fresh cases", {"want": n, "avoid_industries": avoid,
                                                                      "leaning_towards": weak[:3]}, mode="live")
    notes, urls = llm.call_web_research(scope, "case_setter", "search for fresh case material", FIND_SYSTEM, ask)
    out = llm.call_json(scope, "case_setter", "write cases from the research", PICK_SYSTEM,
                        f"{ask}\nBenchmark drivers:\n{listing}\n\nResearch notes:\n{notes or '(none)'}\n\n"
                        f"Pages the search returned:\n" + ("\n".join(sorted(urls)[:60]) or "(none)"),
                        _pick_schema(list(store.BENCH), urls, n + 2), effort="medium")
    added, rejected = [], []
    for c in sorted(out["cases"], key=lambda c: c["market"] == "IN"):  # Singapore first: it has fewer candidates
        answer = engine.parse_number(c["answer"])
        case = {"id": None, "market": c["market"], "industry": c["industry"], "difficulty": c["difficulty"],
                "question": c["question"], "definition": c["definition"], "unit": c["unit"], "kind": c["kind"],
                "period": "none" if c["kind"] == "stock" else (c["period"] if c["period"] != "none" else "year"),
                "growth": c["growth"], "answer": answer,
                "source": f"{c['source']} ({c['url']})" if c["url"] != "none" else None, "url": None if c["url"] == "none" else c["url"],
                "drivers": [k for k in c["drivers"] if store.BENCH[k]["market"] == c["market"]], "fresh": True}
        why = gate(case)
        if not why and not case["url"]:
            why = {"problem": "unsourced", "detail": "its figure didn't come from a page the search returned"}
        if not why and len(case["drivers"]) < 2:
            why = {"problem": "no driver tree", "detail": "fewer than two benchmark drivers to check your assumptions against"}
        if not why and (c["industry"] in avoid or any(x["market"] == c["market"] and x["industry"] == c["industry"] for x in added)):
            why = {"problem": "repeat industry", "detail": c["industry"]}
        if not why and sum(x["market"] == c["market"] for x in added) >= (n + 1) // 2 \
                and any(o["market"] != c["market"] for o in out["cases"]):
            continue  # keep the markets balanced when the other market has a candidate too
        if why or len(added) >= n:
            if why:
                rejected.append({"question": c["question"], **why})
                store.trace(scope, "case_setter", "rejected by quality gate", {"question": c["question"], **why}, mode="live")
            continue
        saved = store.add_custom(case, {"by": "case_setter"}, prefix="fresh")
        add_to_set(day, saved["id"])
        added.append(saved)
        store.trace(scope, "case_setter", "fresh case added", {"case": saved["id"], "question": case["question"],
                                                               "source": case["source"]}, mode="live")
    return {"added": [public_case(a) for a in added], "rejected": rejected}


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
    if "--mock" not in sys.argv:
        ok, why = llm.enable_live()
        print("Claude:", why)
        if ok:
            r = find_fresh(s["day"])
            print(f"Fresh cases: {len(r['added'])} added, {len(r['rejected'])} rejected")
            for c in r["added"]:
                print(" +", c["question"])
            print(llm.spend())
