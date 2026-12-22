"""How reliable is the reviewer? Runs it on answers with deliberately planted mistakes
(data/planted.json) and reports what it caught, what it missed, and false alarms.

Run:  python3 eval_reviewer.py
"""
import json, os, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import engine, store
from agents import reviewer

RESULT_PATH = os.path.join(store.DATA, "reviewer_eval.json")
COUNTED = {"stock_flow", "period_mismatch", "wrong_base", "double_count", "final_mismatch",
           "missing_growth", "checkpoint_slip"}  # the checks with a clear right answer


def run(save=True):
    planted = json.load(open(os.path.join(store.DATA, "planted.json")))
    rows, caught, missed, false_alarms, outcome_ok = [], 0, 0, 0, 0
    for p in planted:
        case = store.CASE_BY_ID[p["case"]]
        tree, notes = reviewer.read_reasoning(p["reasoning"])
        steps = engine.parse_tree(tree)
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
    res = {"ran": time.time(), "mode": "mock", "planted_errors": caught + missed, "caught": caught, "missed": missed,
           "false_alarms": false_alarms, "outcomes_right": outcome_ok, "cases": len(planted), "rows": rows}
    if save:
        json.dump(res, open(RESULT_PATH, "w"), indent=1)
    return res


def last():
    return json.load(open(RESULT_PATH)) if os.path.exists(RESULT_PATH) else None


if __name__ == "__main__":
    store.init()
    res = run()
    for r in res["rows"]:
        mark = "ok " if not r["missed"] and not r["false_alarms"] and r["outcome"] == r["expected_outcome"] else "!! "
        print(f"{mark}{r['id']} {r['case']:<15} caught={r['caught']} missed={r['missed']} "
              f"false_alarms={r['false_alarms']} outcome={r['outcome']} (expected {r['expected_outcome']})")
    print(f"\nCaught {res['caught']} of {res['planted_errors']} planted errors, {res['false_alarms']} false alarms, "
          f"outcome right on {res['outcomes_right']} of {res['cases']}.")
