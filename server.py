"""Educated Guess: local server.
Run:  python3 server.py          live if the anthropic package and credentials are found, else mock
      python3 server.py --mock   force mock mode (rules only, no AI)
then open http://localhost:8766"""
import json, os, statistics, sys, time
from datetime import date
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import engine, store, eval_reviewer
from agents import case_setter, llm, reviewer, researcher, vetter

STATIC = os.path.join(store.ROOT, "static")
PORT = int(os.environ.get("PORT", 8766))
VETS = {}  # vetter results by scope, so adding a topic doesn't pay for a second web search


class ApiError(Exception):
    pass


def today():
    return date.today().isoformat()


def load_attempt(aid):
    with store.db() as c:
        r = c.execute("SELECT * FROM attempts WHERE id=?", (int(aid),)).fetchone()
    if not r:
        raise ApiError("unknown attempt")
    return dict(r)


def get_case(cid):
    try:
        return store.get_case(cid)
    except KeyError:
        raise ApiError("unknown case")


# ---------- API ----------

def mode_info():
    return {"mode": llm.MODE, "model": llm.MODEL if llm.is_live() else None,
            "why_mock": None if llm.is_live() else llm.WHY_MOCK}


def api_today(q):
    s = case_setter.build_set(today())
    return {"set": s, "due_cards": len(researcher.due_cards()), **mode_info()}


def api_new_set(body):
    return {"set": case_setter.build_set(today(), force=True), **mode_info()}


def api_fresh(body):
    try:
        r = case_setter.find_fresh(today())
    except llm.LiveError as e:
        raise ApiError(f"Claude call failed: {e}")
    return dict(r, set=case_setter.get_set(today()), **mode_info())


def api_start(body):
    case = get_case(body["case_id"])
    with store.db() as c:
        cur = c.execute("INSERT INTO attempts (case_id, day, started) VALUES (?,?,?)",
                        (case["id"], today(), time.time()))
        aid = cur.lastrowid
    store.trace(f"attempt:{aid}", "app", "case started", {"case": case["id"], "question": case["question"]})
    return {"attempt_id": aid, "case": case_setter.public_case(case), "warmup": researcher.warmup_for(case)}


def _numbers(body):
    final, low, high = (engine.parse_number(body.get(k)) for k in ("final", "low", "high"))
    if not final:
        raise ApiError("give a final number")
    if low and high and low > high:
        low, high = high, low
    return final, low, high


def api_read(body):
    """Step 1: your sentences -> a driver tree for you to confirm."""
    a = load_attempt(body["attempt_id"])
    reasoning = (body.get("reasoning") or "").strip()
    if len(reasoning) < 15:
        raise ApiError("write out your reasoning first")
    final, low, high = _numbers(body)
    scope = f"attempt:{a['id']}"
    tree, notes = reviewer.read(reasoning, scope)
    store.trace(scope, "reviewer", "read your reasoning into a tree",
                {"from": notes["source"], "by": notes.get("reader", "rules"), "steps": len(tree.splitlines()), "stated_totals": len(notes.get("checkpoints", [])),
                 "error": notes.get("error")}, mode=llm.MODE)
    now = time.time()
    with store.db() as c:
        c.execute("UPDATE attempts SET submitted=?, seconds=?, reasoning=?, final=?, low=?, high=?, notes=? WHERE id=?",
                  (now, now - a["started"], reasoning, final, low, high, json.dumps(notes), a["id"]))
    out = {"tree": tree, "seconds": round(now - a["started"]), "reader": notes.get("reader", "rules")}
    out.update(_eval_tree(tree))
    if notes.get("error"):
        out["error"] = notes["error"] + ": write each step as  name = value  in the box, or add numbers to your reasoning"
    return out


def _eval_tree(tree):
    try:
        steps = engine.parse_tree(tree)
        return {"lines": [dict(l, value_fmt=engine.fmt(l["value"])) for l in engine.public(steps)], "error": None}
    except engine.TreeError as e:
        return {"lines": [], "error": str(e)}


def api_tree_eval(body):
    return _eval_tree(body.get("tree", ""))


def api_review(body):
    """Pass A (logic, no answer) then pass B (with the answer), then reference cards."""
    a = load_attempt(body["attempt_id"])
    if a["review"]:
        raise ApiError("already reviewed")
    case = get_case(a["case_id"])
    try:
        steps = engine.parse_tree(body["tree"])
    except engine.TreeError as e:
        raise ApiError(f"fix the tree first: {e}")
    notes = json.loads(a["notes"] or "{}")
    if body["tree"].strip() != body.get("original_tree", "").strip():
        notes["checkpoints"] = []  # you edited the tree, so stated totals no longer line up with it
        notes["source"] = "tree"  # and its comments are now your own words
        store.trace(f"attempt:{a['id']}", "reviewer", "you corrected the tree before review", {})
    scope = f"attempt:{a['id']}"
    r = reviewer.review(steps, case, a["reasoning"], a["final"], a["low"], a["high"], notes, scope)
    if llm.is_live():  # check the benchmarks you missed against sources before they become cards
        off = [x["driver"] for x in r["assumptions"] if x["factor"] and x["factor"] >= researcher.OFF_THRESHOLD]
        todo = researcher.unverified(off)
        if todo:
            try:
                checked = researcher.verify(todo, scope)
                if any(v in ("confirmed", "corrected") for v in checked.values()):
                    r = reviewer.rescore(steps, case, r, a["final"], a["low"], a["high"])
                    store.trace(scope, "reviewer", "pass B re-run with sourced benchmarks", {"checked": checked}, mode="live")
            except (llm.LiveError, KeyError, ValueError) as e:
                llm.fell_back(scope, "researcher", "benchmark check", e)
    made, again = researcher.make_cards(a["id"], r, case, scope)
    r["new_cards"], r["missed_again"] = made, again
    r["question"], r["market"] = case["question"], case["market"]
    with store.db() as c:
        c.execute("UPDATE attempts SET tree=?, review=?, factor=?, in_range=?, outcome=? WHERE id=?",
                  (body["tree"], json.dumps(r), r["factor"], int(r["in_range"]), r["outcome"], a["id"]))
    return r


def api_attempt(q):
    a = load_attempt(q["id"])
    return {"attempt": {k: a[k] for k in ("id", "case_id", "reasoning", "tree", "seconds")},
            "review": json.loads(a["review"]) if a["review"] else None}


def api_dispute(body):
    a = load_attempt(body["attempt_id"])
    with store.db() as c:
        c.execute("INSERT INTO disputes (attempt_id, finding, note, ts) VALUES (?,?,?,?)",
                  (a["id"], body["finding"], body.get("note", ""), time.time()))
    store.trace(f"attempt:{a['id']}", "reviewer", "you disagreed with a finding",
                {"finding": body["finding"], "note": body.get("note", "")})
    return {"ok": True}


def api_vet(body):
    if body.get("market") not in store.MARKETS:
        raise ApiError("pick India or Singapore")
    v = vetter.vet(body.get("question", ""), body["market"])
    VETS[v["scope"]] = v
    return v


def api_custom_add(body):
    """Uses the vetter result held on the server, never a proposal sent back by the page."""
    v = VETS.get(body.get("scope")) or vetter.vet(body.get("question", ""), body.get("market"))
    if not v["verdict"]["can_add"]:
        raise ApiError("the vetter didn't approve this topic")
    case = store.add_custom(v["proposal"], {k: v[k] for k in ("answerable", "reasonable", "verdict")})
    case_setter.add_to_set(today(), case["id"])
    return {"case_id": case["id"]}


def api_deck(q):
    return {"cards": researcher.all_cards(), "due": len(researcher.due_cards())}


def api_recall(body):
    return researcher.recall(body["key"], body.get("guess", ""))


def api_eval(body):
    return eval_reviewer.run(live=bool(body.get("live")))


def api_progress(q):
    with store.db() as c:
        rows = [dict(r) for r in c.execute("SELECT * FROM attempts WHERE review IS NOT NULL ORDER BY submitted")]
        disputes = [dict(r) for r in c.execute("SELECT * FROM disputes")]
    hist, findings, driver_types, markets = [], {}, {}, {}
    n_findings = 0
    for r in rows:
        rv = json.loads(r["review"])
        case = get_case(r["case_id"])
        hist.append({"id": r["id"], "day": r["day"], "question": case["question"], "market": case["market"],
                     "factor": r["factor"], "direction": rv["direction"], "in_range": bool(r["in_range"]),
                     "outcome": r["outcome"], "outcome_label": rv["outcome_label"], "seconds": r["seconds"],
                     "scored": rv.get("scored", True)})
        for f in rv["findings"]:
            n_findings += 1
            e = findings.setdefault(f["id"], {"title": f["title"], "severity": f["severity"], "count": 0})
            e["count"] += 1
        for a in rv["assumptions"]:
            if a["factor"] and a["factor"] >= 1.5:
                driver_types[a["type"]] = driver_types.get(a["type"], 0) + 1
        if r["factor"]:
            markets.setdefault(case["market"], []).append(r["factor"])
    factors = [h["factor"] for h in hist if h["factor"]]
    half = len(factors) // 2
    return {
        "attempts": len(hist), "history": hist,
        "median_factor": round(statistics.median(factors), 2) if factors else None,
        "trend": {"first": round(statistics.median(factors[:half]), 2) if half else None,
                  "recent": round(statistics.median(factors[half:]), 2) if half else None},
        "range_hits": sum(h["in_range"] for h in hist if h["scored"]),
        "range_total": sum(h["scored"] for h in hist),
        "avg_seconds": round(statistics.mean(h["seconds"] for h in hist)) if hist else None,
        "findings": sorted(findings.values(), key=lambda f: -f["count"]),
        "driver_types": sorted(({"type": k, "count": v} for k, v in driver_types.items()), key=lambda d: -d["count"]),
        "markets": {store.MARKETS[m]: round(statistics.median(v), 2) for m, v in markets.items() if v},
        "outcomes": {k: sum(h["outcome"] == k for h in hist) for k in reviewer.OUTCOMES},
        "outcome_labels": reviewer.OUTCOMES,
        "reviewer": {"eval": eval_reviewer.last(), "disputes": len(disputes), "findings_shown": n_findings},
        **mode_info(),
    }


def api_traces(q):
    scope = q.get("scope")
    traces = store.traces(scope) if scope else store.traces(limit=80)
    for t in traces:  # the page shows what the agents did, not what it cost
        hide = {"cost_usd"} | ({"value"} if t["agent"] == "vetter" else set())  # vetter: don't spoil the answer
        t["detail"] = {k: v for k, v in t["detail"].items() if k not in hide}
    return {"traces": traces}


GET_ROUTES = {"/api/today": api_today, "/api/attempt": api_attempt, "/api/deck": api_deck,
              "/api/progress": api_progress, "/api/traces": api_traces}
POST_ROUTES = {"/api/set/new": api_new_set, "/api/set/fresh": api_fresh, "/api/attempt/start": api_start, "/api/attempt/read": api_read,
               "/api/tree/eval": api_tree_eval, "/api/attempt/review": api_review, "/api/dispute": api_dispute,
               "/api/deck/recall": api_recall, "/api/custom/vet": api_vet, "/api/custom/add": api_custom_add, "/api/eval/run": api_eval}


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **k):
        super().__init__(*a, directory=STATIC, **k)

    def log_message(self, *a):
        pass

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")  # always serve the current page code
        super().end_headers()

    def send_json(self, obj, code=200):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def handle_api(self, fn, arg):
        try:
            self.send_json(fn(arg))
        except (ApiError, KeyError, ValueError) as e:
            self.send_json({"error": str(e)}, 400)

    def do_GET(self):
        u = urlparse(self.path)
        if u.path in GET_ROUTES:
            return self.handle_api(GET_ROUTES[u.path], {k: v[0] for k, v in parse_qs(u.query).items()})
        return super().do_GET()

    def do_POST(self):
        u = urlparse(self.path)
        if u.path not in POST_ROUTES:
            return self.send_json({"error": "not found"}, 404)
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n) or b"{}")
        return self.handle_api(POST_ROUTES[u.path], body)


if __name__ == "__main__":
    store.init()
    if "--mock" in sys.argv or os.environ.get("EG_MODE") == "mock":
        llm.WHY_MOCK = "started with --mock"
    else:
        ok, why = llm.enable_live()
        print(("Live mode: " if ok else "Mock mode: ") + why)
    print(f"Educated Guess on http://localhost:{PORT}  [mode: {llm.MODE}]")
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
