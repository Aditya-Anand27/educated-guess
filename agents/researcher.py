"""Agent 3: the reference-deck researcher.

After a review, each assumption that was 1.5x or more off becomes a card: the benchmark you
should know, its source, and a way to remember it. Cards come back as a warm-up before a later
case that needs that same driver, and in the deck's daily review (spaced: 1, 2, 4, 8... days).

Mock: cards come from data/benchmarks.json (hand-written, unverified).
Live: before a card is made, Claude checks the benchmark with web search. A figure counts only
if it came from a page the search actually returned; then it replaces the bank's figure
everywhere, including in later reviews. Otherwise the bank figure stays, flagged unverified.

Check the whole bank at once (about $0.25 per 4 benchmarks):  python3 -m agents.researcher --verify-all
"""
import json, sys, time

import engine
import store
from agents import llm

OFF_THRESHOLD = 1.5   # an assumption this far off becomes a card
RECALL_OK = 1.3       # a recall guess within this factor counts as remembered
DAY = 86400


def make_cards(attempt_id, review, case, scope):
    made, refreshed = [], []
    now = time.time()
    with store.db() as c:
        for a in review.get("assumptions", []):
            if not a["factor"] or a["factor"] < OFF_THRESHOLD:
                continue
            d = store.BENCH[a["driver"]]
            card = {"key": d["key"], "label": d["label"], "value": d["value"], "unit": d["unit"],
                    "value_fmt": engine.fmt(d["value"], d["market"]), "market": d["market"], "hook": d["hook"],
                    "source": d["source"], "url": d.get("url"), "verified": d["verified"],
                    "you_said": a["yours_fmt"], "case": case["question"]}
            row = c.execute("SELECT * FROM cards WHERE driver_key=?", (d["key"],)).fetchone()
            if row:  # missed it again: bring it forward
                c.execute("UPDATE cards SET due=?, interval_days=1, lapses=lapses+1 WHERE driver_key=?", (now, d["key"]))
                refreshed.append(card)
            else:
                c.execute("INSERT INTO cards VALUES (?,?,?,?,?,?,?,?)",
                          (d["key"], now, json.dumps(card), now + DAY, 1, 0, 0, attempt_id))
                made.append(card)
    if made or refreshed:
        store.trace(scope, "researcher", "reference cards", {
            "new": [m["key"] for m in made], "missed_again": [r["key"] for r in refreshed],
            "verified": [m["key"] for m in made + refreshed if m["verified"]]}, mode=llm.MODE)
    return made, refreshed


# ---------- live: check benchmark figures against sources ----------

CHECK_SYSTEM = """You check benchmark figures used to coach MBA case-interview guesstimates. For each one,
search for the most authoritative recent published figure (government statistics, regulators, industry
bodies, well-known research). Report for each: the figure in the SAME unit as described, what exactly it
measures, the year, the publisher, and the page you got it from. If sources disagree, say so and give the
range. If you can't find a published figure, say so: don't estimate."""

JUDGE_SYSTEM = """Turn research notes into a verdict for each benchmark.
status: confirmed (a source supports the current figure within about 15%), corrected (a source gives a
different figure; report it), or not_found (no published figure in the notes).
value: the sourced figure as a plain number in the benchmark's unit; a share is a decimal (0.45, not 45).
"" if not_found. url: the page the figure came from, chosen from the list; "none" if it isn't there.
source: publisher and year, e.g. "MOSPI, 2024". note: one short sentence on what the figure measures or any
caveat. hook: one memorable sentence to recall the figure, e.g. "About 78% of households live in HDB flats."
"""


def _judge_schema(keys, urls):
    s = {"type": "string"}
    return {"type": "object", "additionalProperties": False, "required": ["checks"],
            "properties": {"checks": {"type": "array", "items": {
                "type": "object", "additionalProperties": False,
                "required": ["key", "status", "value", "source", "url", "note", "hook"],
                "properties": {"key": {"type": "string", "enum": keys},
                               "status": {"type": "string", "enum": ["confirmed", "corrected", "not_found"]},
                               "value": s, "source": s, "note": s, "hook": s,
                               "url": {"type": "string", "enum": sorted(urls)[:60] + ["none"]}}}}}}


def _describe(b):
    per = " per household" if b.get("per") == "household" else ""
    unit = "share (decimal)" if b["unit"] == "share" else b["unit"]
    return f"- {b['key']}: {b['label']} ({store.MARKETS[b['market']]}), unit: {unit}{per}; bank figure: {b['bank_value']}"


def verify(keys, scope):
    """Check benchmarks against sources (one search for a batch of up to 4). Returns {key: status}."""
    keys = [k for k in dict.fromkeys(keys) if k in store.BENCH][:4]
    if not keys or not llm.is_live():
        return {}
    listing = "\n".join(_describe(store.BENCH[k]) for k in keys)
    notes, urls = llm.call_web_research(scope, "researcher", "check benchmarks against sources", CHECK_SYSTEM,
                                        f"Benchmarks to check:\n{listing}", max_searches=2 * len(keys) + 1)
    out = llm.call_json(scope, "researcher", "judge each benchmark", JUDGE_SYSTEM,
                        f"Benchmarks:\n{listing}\n\nResearch notes:\n{notes or '(none)'}\n\nPages the search returned:\n"
                        + ("\n".join(sorted(urls)[:60]) or "(none)"), _judge_schema(keys, urls), effort="low")
    result = {}
    for ch in out["checks"]:
        b = store.BENCH[ch["key"]]
        value = engine.parse_number(ch["value"]) if ch["value"] else None
        if value and b["unit"] == "share" and value > 1:
            value = value / 100  # "45" meant 45%
        status, note = ch["status"], ch["note"]
        if status != "not_found" and (ch["url"] == "none" or not value):
            status, note = "unsourced", "A figure was reported, but not from a page the search returned, so it isn't used."
        elif status != "not_found" and engine.factor_off(value, b["bank_value"]) > 5:
            status, note = "unsourced", f"The sourced figure ({ch['value']}) is over 5x from the bank's, so it may measure something else. Not used."
        store.save_verified(ch["key"], status, value if status in ("confirmed", "corrected") else None,
                            ch["source"], None if ch["url"] == "none" else ch["url"], note, ch["hook"])
        result[ch["key"]] = status
        store.trace(scope, "researcher", "checked a benchmark", {
            "driver": ch["key"], "status": status, "bank": b["bank_value"],
            "sourced": value if status in ("confirmed", "corrected") else None, "source": ch["source"],
            "url": ch["url"]}, mode="live")
    return result


def unverified(keys):
    with store.db() as c:
        done = {r["driver_key"] for r in c.execute("SELECT driver_key FROM verified")}
    return [k for k in keys if k not in done]


def _row(r):
    card = json.loads(r["card"])
    card.update({"due": r["due"], "interval_days": r["interval_days"], "reps": r["reps"], "lapses": r["lapses"],
                 "is_due": r["due"] <= time.time()})
    return card


def all_cards():
    with store.db() as c:
        return [_row(r) for r in c.execute("SELECT * FROM cards ORDER BY due")]


def due_cards():
    return [c for c in all_cards() if c["is_due"]]


def warmup_for(case):
    """A card you hold for a driver this case needs, due or not. Asked before the case starts."""
    with store.db() as c:
        for key in case["drivers"]:
            r = c.execute("SELECT * FROM cards WHERE driver_key=?", (key,)).fetchone()
            if r:
                card = _row(r)
                return {k: card[k] for k in ("key", "label", "unit", "market")}
    return None


def recall(key, guess_text):
    guess = engine.parse_number(guess_text)
    with store.db() as c:
        r = c.execute("SELECT * FROM cards WHERE driver_key=?", (key,)).fetchone()
        if not r:
            raise KeyError("no such card")
        card = json.loads(r["card"])
        f = engine.factor_off(guess, card["value"]) if guess else None
        ok = f is not None and f <= RECALL_OK
        interval = r["interval_days"] * 2 if ok else 1
        c.execute("UPDATE cards SET due=?, interval_days=?, reps=reps+1, lapses=lapses+? WHERE driver_key=?",
                  (time.time() + interval * DAY, interval, 0 if ok else 1, key))
    store.trace("deck", "researcher", "recall", {"card": key, "guess": guess, "factor": f, "remembered": ok,
                                                 "next_in_days": interval})
    return {"remembered": ok, "factor": round(f, 2) if f else None, "value_fmt": card["value_fmt"],
            "hook": card["hook"], "next_in_days": interval}


if __name__ == "__main__" and "--verify-all" in sys.argv:
    store.init()
    print("Claude:", llm.enable_live()[1])
    todo = unverified(list(store.BENCH))
    print(f"{len(todo)} benchmarks to check, about ${0.25 * -(-len(todo) // 4):.2f}")
    for i in range(0, len(todo), 4):
        print(verify(todo[i:i + 4], "deck:verify-all"))
    print(llm.spend())
