"""Agent 3: the reference-deck researcher.

After a review, each assumption that was 1.5x or more off becomes a card: the benchmark you
should know, its source, and a way to remember it. Cards come back as a warm-up before a later
case that needs that same driver, and in the deck's daily review (spaced: 1, 2, 4, 8... days).

Mock: cards come from data/benchmarks.json (hand-written, unverified).
Live (to be wired): Claude researches the number with web search, and any figure whose URL
the search didn't actually return is dropped.
"""
import json, time

import engine
import store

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
                    "source": "benchmark bank (mock, unverified)", "verified": False,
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
            "note": "mock: values from the benchmark bank; live mode would research and verify sources"})
    return made, refreshed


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
