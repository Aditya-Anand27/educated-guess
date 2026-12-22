"""How reliable is the reviewer? Runs it on answers with deliberately planted mistakes
(data/planted.json) and reports what it caught, what it missed, and false alarms.

Run:  python3 eval_reviewer.py          (the rules)
      python3 eval_reviewer.py --live   (Claude; 18 calls, about $0.25)
"""
import json, os, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import engine, store
from agents import llm, reviewer

RESULT_PATHS = {"rules": os.path.join(store.DATA, "reviewer_eval.json"),
                "claude": os.path.join(store.DATA, "reviewer_eval_live.json")}
COUNTED = {"stock_flow", "period_mismatch", "wrong_base", "double_count", "final_mismatch",
           "missing_growth", "checkpoint_slip"}  # the checks with a clear right answer


def run(save=True, live=False):
    """live=False tests the rules even when the app is in live mode."""
    if live and not llm.is_live():
        raise ValueError("live mode is off, so Claude can't be tested")
    mode, llm.MODE = llm.MODE, ("live" if live else "mock")
    try:
        return _run(save, "claude" if live else "rules")
    finally:
        llm.MODE = mode


def _run(save, by):
    planted = json.load(open(os.path.join(store.DATA, "planted.json")))
    rows, caught, missed, false_alarms, outcome_ok = [], 0, 0, 0, 0
    for p in planted:
        case = store.CASE_BY_ID[p["case"]]
        tree, notes = reviewer.read(p["reasoning"], f"eval:{p['id']}")
        try:
            steps = engine.parse_tree(tree)
        except engine.TreeError as e:  # the reader produced nothing usable: everything planted is missed
            missed += len(p["expect"])
            rows.append({"id": p["id"], "case": p["case"], "planted": p["planted"], "caught": [],
                         "missed": sorted(p["expect"]), "false_alarms": [], "outcome": f"unread ({e})",
                         "expected_outcome": p["outcome"]})
            continue
        r = reviewer.review(steps, case, p["reasoning"], engine.parse_number(p["final"]),
                            engine.parse_number(p["low"]), engine.parse_number(p["high"]), notes, f"eval:{p['id']}")
        found = {f["id"] for f in r["findings"]} & COUNTED
        exp = set(p["expect"])
        c, m, fa = exp & found, exp - found, found - exp
        caught += len(c); missed += len(m); false_alarms += len(fa)
        outcome_ok += r["outcome"] == p["outcome"]
        rows.append({"id": p["id"], "case": p["case"], "planted": p["planted"], "caught": sorted(c),
                     "missed": sorted(m), "false_alarms": sorted(fa),
                     "outcome": r["outcome"], "expected_outcome": p["outcome"]})
    res = {"ran": time.time(), "by": by, "model": llm.MODEL if by == "claude" else None, "planted_errors": caught + missed, "caught": caught, "missed": missed,
           "false_alarms": false_alarms, "outcomes_right": outcome_ok, "cases": len(planted), "rows": rows}
    if save:
        json.dump(res, open(RESULT_PATHS[by], "w"), indent=1)
    return res


def last():
    return {by: json.load(open(p)) for by, p in RESULT_PATHS.items() if os.path.exists(p)}


if __name__ == "__main__":
    store.init()
    live = "--live" in sys.argv
    if live:
        print("Claude:", llm.enable_live()[1])
    res = run(live=live)
    for r in res["rows"]:
        mark = "ok " if not r["missed"] and not r["false_alarms"] and r["outcome"] == r["expected_outcome"] else "!! "
        print(f"{mark}{r['id']} {r['case']:<15} caught={r['caught']} missed={r['missed']} "
              f"false_alarms={r['false_alarms']} outcome={r['outcome']} (expected {r['expected_outcome']})")
    print(f"\nCaught {res['caught']} of {res['planted_errors']} planted errors, {res['false_alarms']} false alarms, "
          f"outcome right on {res['outcomes_right']} of {res['cases']}.")
