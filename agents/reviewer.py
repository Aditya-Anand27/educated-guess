"""Agent 2: the reasoning reviewer.

Step 1  read_reasoning: turns your sentences into a driver tree, which you then confirm.
        Mock: rules that follow a chain of clauses. Live: Claude transcribes it, faithfully,
        mistakes included; the code then evaluates the tree.
Pass A  logic_checks: looks for logic errors WITHOUT seeing the real answer, so the
        critique can't be "it's wrong, so the logic must be bad". Live: Claude does the
        judgement calls; arithmetic checks stay in code either way.
Pass B  compare: with the answer, checks each assumption against benchmark data and
        works out, in code, what fixing each one alone would have done.
"""
import re

import engine
import store
from agents import llm

STOP = set("""a an the of in on at to for and or but so is are was were be been it its it's that this these those
there their they them we i you my our your about around roughly approx approximately say let let's assume assuming
maybe perhaps guess per each every with by from as into than then which who whom what when where how many much
one ones also just like more less some any all most out up down over under say lets would could should will can
do does did have has had get gets got say take takes""".split())

TIME_WORDS = re.compile(r"\b(year|years|yearly|annual|annually|day|days|daily|month|months|monthly|week|weekly|"
                        r"life|lifespan|replace|replaced|replacement|cycle|every|times|frequency|per\s+day|a\s+day)\b")
BASIS_WORDS = re.compile(r"\b(because|since|based on|census|data|report|survey|nfhs|typical|typically|usually|"
                         r"on average|i know|known|source|as per|given that|benchmark|industry|published|"
                         r"rule of thumb|from experience|official|statistic|statistics)\b")
SANITY_WORDS = re.compile(r"\b(sanity|cross[- ]?check|check|compare|compared|benchmark|triangulate|sense[- ]check|"
                          r"seems right|seems reasonable|reasonable|plausible|validate)\b")
GROWTH_WORDS = re.compile(r"\b(growth|grow|growing|new buyer|new buyers|first[- ]time|new owner|new owners|"
                          r"expansion|additions|net new)\b")
CHECKPOINT = re.compile(r"^(so|that's|that is|that gives|which gives|which is|giving|this gives|gives|total|=|hence|"
                        r"therefore|i get|we get|comes to|that makes)\b")
DIVIDE = re.compile(r"\b(every|replace|replaced|replacement|lifespan|life|last|lasts|keep|kept|divide|divided|once in|"
                    r"out of every|per \d|serves?|served|serving|caters? to|covers?)\b")
TOPUP = re.compile(r"\b(add|plus|extra|another|increase|on top|top up|top-up|uplift)\b")
DOUBLE_COUNT_DRIVERS = {"sg_changi_movements"}  # already counts landings AND take-offs
BOTH_WAYS = re.compile(r"\b(both ways|both directions|arrivals and departures|in and out|round trip|times 2|x 2|\* ?2)\b")


# ---------- step 1: sentences -> driver tree ----------

def _numbers(clause):
    out = []
    for m in engine.NUM_TOKEN.finditer(clause):
        out.append((m.start(), engine.parse_number(m.group(0)), m.group(0)))
    for w, v in engine.WORD_NUMBERS.items():
        for m in re.finditer(r"\b" + w + r"\b", clause.lower()):
            if not any(abs(m.start() - p) < 3 for p, _, _ in out):
                out.append((m.start(), v, f"{v * 100:.3g}%"))  # 'half' -> 50%
    return sorted(out)


def _only_a_number(clause):
    """'about 36M', 'roughly 2 crore' -> a stated result, not a new driver."""
    rest = engine.NUM_TOKEN.sub(" ", clause.lower())
    words = [w for w in re.findall(r"[a-z]+", rest) if w not in STOP and w not in ("approximately", "roughly", "around", "nearly", "total", "overall", "final", "answer", "estimate")]
    return not words


def _name(clause, used):
    words = [w for w in re.findall(r"[a-z][a-z\-]+", clause.lower()) if w not in STOP and w not in engine.SCALES
             and w not in ("percent", "lakh", "crore")]
    base = "_".join(words[:2]).replace("-", "_") or "value"
    name, i = base, 2
    while name in used:
        name, i = f"{base}_{i}", i + 1
    used.add(name)
    return name


def read_reasoning(text):
    """Mock version of 'Claude turns your sentences into a tree'. Returns (tree_text, notes).
    If you already wrote  name = value  lines, they are used as they are."""
    lines = [l for l in text.splitlines() if re.match(r"^\s*[A-Za-z_][\w ]*=\s*\S", l)]
    if len(lines) >= 2:
        return "\n".join(l.strip() for l in lines), {"source": "tree", "checkpoints": []}

    clauses = [c.strip() for c in re.split(r"(?<=[.!?;:])\s+|\n+|,\s+(?=[a-zA-Z\d])|\s+and\s+(?=so\b)", text) if c.strip()]
    used, leaves, formula, checkpoints = set(), [], [], []
    for clause in clauses:
        low = clause.lower().strip(" .")
        if SANITY_WORDS.match(low) or low.startswith(("sanity", "check")):
            break  # the sanity check at the end isn't part of the estimate
        claim = BASIS_WORDS.split(clause.strip(" ."))[0]  # numbers after "because ..." are justification
        nums = _numbers(claim)
        if not nums:
            continue
        if (CHECKPOINT.match(low) or _only_a_number(low)) and formula:
            checkpoints.append({"said": nums[0][1], "after": len(formula), "clause": clause})
            continue
        for i, (pos, val, raw) in enumerate(nums):
            end = nums[i + 1][0] if i + 1 < len(nums) else len(claim)
            near = claim[pos + len(raw):end]  # the words right after the number say what it is
            name = _name(near if re.search(r"[a-z]{3}", near.lower()) else claim, used)
            pct = val < 1 or raw.strip().endswith("%") or "percent" in raw
            if not formula:
                op = None
            elif DIVIDE.search(low) and not pct:
                op = "/"
            elif TOPUP.search(low) and pct:
                op = "*1+"
            elif TOPUP.search(low):
                op = "+"
            else:
                op = "*"
            leaves.append((name, raw.strip(), clause.strip(" .")))
            formula.append((op, name))
    if not formula:
        return "", {"source": "sentences", "checkpoints": [], "error": "no numbers found in your reasoning"}

    expr = formula[0][1]
    for op, name in formula[1:]:
        expr = f"{expr} * (1 + {name})" if op == "*1+" else f"{expr} {op} {name}"
    w = max(len(n) for n, _, _ in leaves + [("answer", 0, 0)])
    out = [f"{n.ljust(w)} = {raw}   # you said: \"{clause}\"" for n, raw, clause in leaves]
    out.append(f"{'answer'.ljust(w)} = {expr}")
    return "\n".join(out), {"source": "sentences", "checkpoints": checkpoints,
                            "formula": [[op, n] for op, n in formula]}


# ---------- matching your assumptions to benchmark drivers ----------

def _plausible(d, v):
    """Sanity limits before a step counts as the same thing as a benchmark driver."""
    if (d["unit"] == "share") != (0 < v < 1):
        return False
    if d["type"] == "base" and v < 1e4:
        return False
    return not (d["type"] == "lifespan" and not 0.5 <= v <= 60)


def match_drivers(steps, case):
    """Greedy match of each leaf to at most one of the case's benchmark drivers, by keywords
    in the step's name and reason, with sanity limits on the value (shares must be < 1, etc.)."""
    env = engine.evaluate(steps)
    cands = []
    for s in steps:
        if not s["leaf"]:
            continue
        text = (s["name"].replace("_", " ") + " " + s["reason"]).lower()
        v = env[s["name"]]
        for key in case["drivers"]:
            d = store.BENCH[key]
            hits = sum(1 for k in d["keywords"] if k in text)
            if not hits:
                continue
            if not _plausible(d, v):
                continue
            cands.append((hits, s["name"], key))
    matched, used_keys = {}, set()
    for hits, name, key in sorted(cands, key=lambda c: -c[0]):
        if name not in matched and key not in used_keys:
            matched[name] = key
            used_keys.add(key)
    return matched


# ---------- pass A: logic, without the answer ----------

def _f(id_, severity, title, detail, lines=None):
    return {"id": id_, "severity": severity, "title": title, "detail": detail, "lines": lines or []}


def logic_checks(steps, case, reasoning, typed_final, notes):
    findings = []
    env = engine.evaluate(steps)
    tree_val = env[steps[-1]["name"]]
    matched = match_drivers(steps, case)
    # what each step IS (its name, formula, and reason minus the justification), not why you believe it
    claim = lambda r: BASIS_WORDS.split(r.lower())[0]
    text = " ".join(s["name"].replace("_", " ") + " " + claim(s["reason"]) + " " + s["expr"] for s in steps).lower()
    alltext = text
    consts = [env[s["name"]] for s in steps if s["leaf"]] + \
             [float(x) for x in re.findall(r"(?<![\w.])\d+(?:\.\d+)?(?![\w.])", " ".join(s["expr"] for s in steps))]
    types = {store.BENCH[k]["type"] for k in matched.values()}

    # 1. stock vs flow
    if case["kind"] == "flow" and not TIME_WORDS.search(alltext) and not types & {"lifespan", "frequency"}:
        findings.append(_f("stock_flow", "major", "You counted a stock, but the question asks for a flow",
            f"The question is about {case['unit']}, which happens over time. Your tree counts how many exist "
            "at one moment. To convert, divide that number by how long each one lasts, or multiply by how often it happens."))

    # 2. time period
    has = lambda *vals: any(abs(c - v) < 0.5 for c in consts for v in vals)
    daily = re.search(r"\b(day|days|daily|a day|per day)\b", text)
    yearly = re.search(r"\b(year|years|yearly|annual|annually)\b", text) and not types & {"lifespan"}
    monthly = re.search(r"\b(month|months|monthly)\b", text)
    if case["period"] == "year" and daily and not has(365, 360, 300, 250, 52):
        findings.append(_f("period_mismatch", "major", "Your drivers are per day, but the question is per year",
            "Somewhere a daily figure needs multiplying by 365 (or by working days) and the tree never does it."))
    elif case["period"] == "year" and monthly and not has(12):
        findings.append(_f("period_mismatch", "major", "Your drivers are per month, but the question is per year",
            "A monthly figure needs multiplying by 12 and the tree never does it."))
    elif case["period"] == "day" and yearly and not has(365, 360, 300, 250):
        findings.append(_f("period_mismatch", "major", "Your tree is annual, but the question is per day",
            "An annual figure needs dividing by 365 (or by working days) and the tree never does it."))
    elif case["period"] == "month" and daily and not has(30, 31, 28):
        findings.append(_f("period_mismatch", "major", "Your drivers are per day, but the question is per month",
            "A daily figure needs multiplying by about 30 and the tree never does it."))

    # 3. wrong base: a per-household share applied to people
    keys = set(matched.values())
    hh_share = [n for n, k in matched.items() if store.BENCH[k].get("per") == "household"]
    people = [n for n, k in matched.items() if k.endswith("population") or k.endswith("_pop")]
    households = [n for n, k in matched.items() if "households" in k]
    if hh_share and people and not households:
        findings.append(_f("wrong_base", "major", "A household share applied to people",
            f"'{hh_share[0]}' is a share of households, but you multiplied it by a population of people "
            f"('{people[0]}'). Convert people to households first (divide by people per household).",
            [hh_share[0], people[0]]))

    # 4. double counting
    for n, k in matched.items():
        if k in DOUBLE_COUNT_DRIVERS and (BOTH_WAYS.search(alltext) or has(2) and re.search(r"\*\s*2\b", text)):
            findings.append(_f("double_count", "major", "Counted twice",
                f"'{n}' already counts landings and take-offs separately, so multiplying by 2 again for "
                "both directions counts every passenger twice.", [n]))

    # 5. sales = replacement + growth
    if case.get("growth") and "lifespan" in types and not GROWTH_WORDS.search(alltext):
        findings.append(_f("missing_growth", "minor", "Replacement only; no new buyers",
            "In a growing market, sales = replacement of the existing fleet + first-time buyers. "
            "Your tree only covers replacement, so it will tend to come out low."))

    # 6. arithmetic
    if typed_final and tree_val and engine.factor_off(typed_final, tree_val) > 1.1:
        findings.append(_f("final_mismatch", "major", "Your final number doesn't match your own tree",
            f"Your tree gives {engine.fmt(tree_val, case['market'])}, but you answered "
            f"{engine.fmt(typed_final, case['market'])}. That's an arithmetic slip, or a step you did in your head "
            "and didn't write down."))
    for cp in notes.get("checkpoints", []):
        if cp.get("step"):  # the live reader ties each stated total to a step of the tree
            partial = env.get(cp["step"])
            if partial and engine.factor_off(cp["said"], partial) > 1.1:
                findings.append(_f("checkpoint_slip", "minor", "A sum along the way doesn't add up",
                    f"You said \"{cp['clause']}\", but your numbers up to that point give {engine.fmt(partial, case['market'])}.",
                    [cp["step"]]))
            continue
        formula = notes.get("formula", [])[:cp["after"]]
        if not formula:
            continue
        sub = "answer = " + formula[0][1] + "".join(
            f" * (1 + {n})" if op == "*1+" else f" {op} {n}" for op, n in formula[1:])
        try:
            partial = engine.final(steps[:-1] + engine.parse_tree(sub))
        except engine.TreeError:
            continue
        if engine.factor_off(cp["said"], partial) and engine.factor_off(cp["said"], partial) > 1.1:
            findings.append(_f("checkpoint_slip", "minor", "A sum along the way doesn't add up",
                f"You said \"{cp['clause']}\", but your numbers up to that point give {engine.fmt(partial, case['market'])}."))

    # 7. unstated assumptions (interview risk)
    bare = [s["name"] for s in steps if s["leaf"] and not BASIS_WORDS.search(s["reason"].lower())
            and not (notes.get("source") == "tree" and len(s["reason"].split()) >= 3 and "guess" not in s["reason"].lower())]
    if bare:
        findings.append(_f("no_basis", "minor", "Assumptions with no stated reason",
            "An interviewer will ask \"why that number?\" for: " + ", ".join(bare) +
            ". Say where each comes from: a known figure, a comparison, or how people behave.", bare))

    # 8. sanity check
    if not SANITY_WORDS.search(reasoning.lower()):
        findings.append(_f("no_sanity_check", "minor", "No sanity check at the end",
            "Close by checking the answer from a second angle, e.g. per person, per store, or against a number you know."))

    return findings, matched


# ---------- pass B: with the answer ----------

ORDER = ["final_mismatch", "stock_flow", "period_mismatch", "wrong_base", "double_count", "unit_error",
         "wrong_structure", "missing_segment", "other"]
OUTCOMES = {
    "solid": "Solid: sound logic and close to the answer",
    "wrong_facts": "Sound logic, wrong facts",
    "flawed_logic": "Flawed logic",
    "accident": "Right by accident: errors cancelled out",
    "off_unclear": "Off target, cause unclear",
    "unscored": "Logic reviewed; no answer to score against",
}


def compare(steps, case, findings, matched, typed_final, low, high):
    real = case["answer"]
    m = case["market"]
    env = engine.evaluate(steps)
    yours = typed_final or env[steps[-1]["name"]]
    tree_val = env[steps[-1]["name"]]
    factor = engine.factor_off(yours, real)
    scored = real is not None  # a custom case with no published answer gets a logic review only
    in_range = bool(scored and low and high and low <= real <= high)

    real_vals = {n: store.BENCH[k]["value"] for n, k in matched.items()}
    rows, all_fixed = engine.sensitivity(steps, real_vals)
    assumptions = []
    for r in rows:
        d = store.BENCH[matched[r["name"]]]
        mine = env[r["name"]]
        f = engine.factor_off(mine, d["value"])
        moved = r["fixed_answer"] / tree_val if tree_val else 1
        assumptions.append({
            "name": r["name"], "driver": d["key"], "label": d["label"], "type": d["type"],
            "verified": d["verified"], "source": d["source"], "url": d.get("url"),
            "yours": mine, "yours_fmt": engine.fmt(mine, m), "real": d["value"], "real_fmt": engine.fmt(d["value"], m),
            "factor": round(f, 2) if f else None,
            "fixed_answer": r["fixed_answer"], "fixed_fmt": engine.fmt(r["fixed_answer"], m),
            "fixed_factor": round(engine.factor_off(r["fixed_answer"], real), 2) if scored else None,
            "pushed": "high" if moved < 1 else "low"})
    # a share you applied to the wrong base (per person instead of per household) can't be compared
    # with the benchmark like-for-like, so it isn't scored or turned into a card
    wrong_base = {f["lines"][0] for f in findings if f["id"] == "wrong_base" and f["lines"]}
    for a in assumptions:
        if a["name"] in wrong_base:
            a.update(factor=None, fixed_fmt="–", fixed_factor=None,
                     note="Not comparable: you applied a per-household share to people.")
    base_f = (engine.factor_off(tree_val, real) if scored else None) or 99
    assumptions.sort(key=lambda a: (a["fixed_factor"] or 99) - base_f)  # biggest single improvement first

    off = [a for a in assumptions if a["factor"] and a["factor"] >= 1.5]
    majors = [f for f in findings if f["severity"] == "major"]
    cancelling = {a["pushed"] for a in off} == {"high", "low"}
    close = factor is not None and factor <= 1.5
    if not scored:
        outcome = "flawed_logic" if majors else "unscored"
    elif close and (majors or cancelling):
        outcome = "accident"
    elif majors:
        outcome = "flawed_logic"
    elif close:
        outcome = "solid"
    elif off:
        outcome = "wrong_facts"
    else:
        outcome = "off_unclear"

    # biggest mistake
    biggest = None
    for fid in ORDER:
        hit = next((f for f in majors if f["id"] == fid), None)
        if hit:
            biggest = {"title": hit["title"], "detail": hit["detail"]}
            break
    if not biggest and off:
        a = off[0] if (off[0]["fixed_factor"] or 99) < base_f else max(off, key=lambda x: x["factor"])
        biggest = {"title": f"Your assumption for {a['label'].lower()}",
                   "detail": f"You used {a['yours_fmt']}; the benchmark is about {a['real_fmt']} "
                             f"({a['factor']}x off). Fixing this one driver alone moves your tree from "
                             f"{engine.fmt(tree_val, m)} to {a['fixed_fmt']}"
                             + (f", which is {a['fixed_factor']}x off instead of {round(base_f, 2)}x." if scored else ".")}
    if not biggest:
        minor = next((f for f in findings if f["severity"] == "minor"), None)
        if minor:
            biggest = {"title": minor["title"], "detail": minor["detail"]}
    if outcome == "accident" and cancelling:
        hi = next(a for a in off if a["pushed"] == "high"); lo = next(a for a in off if a["pushed"] == "low")
        biggest = {"title": "Two errors cancelled out",
                   "detail": f"Your {hi['label'].lower()} pushed the answer too high, and your {lo['label'].lower()} "
                             "pushed it too low. The final number looks good, but an interviewer probing either "
                             "assumption would find the problem."}

    # what went well
    ids = {f["id"] for f in findings}
    alltext = " ".join(s["name"] + " " + s["reason"] for s in steps).lower()
    good = []
    if "lifespan" in {a["type"] for a in assumptions} or re.search(r"replace|lifespan|life", alltext):
        if case["kind"] == "flow":
            good.append("You converted a stock into a flow using a replacement cycle: that's the right structure.")
    if "no_sanity_check" not in ids:
        good.append("You sanity-checked your answer, which interviewers look for.")
    if "no_basis" not in ids:
        good.append("Every assumption came with a reason.")
    if in_range:
        good.append("Your 90% range contained the real answer.")
    if sum(1 for s in steps if "+" in s["expr"]) >= 1 and "missing_growth" not in ids:
        good.append("You segmented the problem instead of using one long chain.")
    close_ones = [a for a in assumptions if a["factor"] and a["factor"] < 1.3]
    if close_ones:
        good.append(f"Your {close_ones[0]['label'].lower()} ({close_ones[0]['yours_fmt']}) was right on.")
    if not good:
        good.append("You committed to a number and showed your working; that's the habit to build on.")

    # range feedback
    if not scored:
        rng = "No published answer, so your range can't be checked."
    elif not (low and high):
        rng = "You didn't give a range."
    elif in_range:
        rng = f"Your range {engine.fmt(low, m)} – {engine.fmt(high, m)} contained the answer."
    else:
        side = "above" if real > high else "below"
        rng = (f"The answer was {side} your range {engine.fmt(low, m)} – {engine.fmt(high, m)}. "
               + ("It was also narrow (less than 2x wide): at 90% confidence, most people need 3–5x."
                  if high / low < 2 else "Widen it on the side you're least sure of."))

    return {
        "real": real, "real_fmt": engine.fmt(real, m) if scored else "not published", "yours": yours, "yours_fmt": engine.fmt(yours, m),
        "tree_fmt": engine.fmt(tree_val, m), "factor": round(factor, 2) if factor else None,
        "direction": ("high" if yours > real else "low") if scored else None, "scored": scored, "in_range": in_range, "range_note": rng,
        "outcome": outcome, "outcome_label": OUTCOMES[outcome], "biggest": biggest, "good": good[0],
        "assumptions": assumptions, "all_fixed_fmt": engine.fmt(all_fixed, m),
        "unchecked": [s["name"] for s in steps if s["leaf"] and s["name"] not in matched],
        "source": case["source"], "definition": case["definition"],
    }


# ---------- live mode: Claude reads and judges; the code still does every sum ----------

READ_SYSTEM = """You turn a student's written guesstimate (an MBA case-interview estimate) into a driver tree.
Transcribe faithfully. Do NOT fix their mistakes, change their numbers, add steps they didn't take, or
skip steps they did take: the tree is checked for errors afterwards, so an error you correct is an error
the student never learns about.

Rules for the tree:
- One step per number the student used, in the order they used it, plus one step per operation they did.
- Leaf step: value is the number exactly as they wrote it, e.g. "1.44B", "50%", "2.5 crore", "3,000", "10".
- Computed step: value is an expression using only earlier step names, numbers, + - * / ( ).
- Names are short snake_case and say what the number is (households, share_with_bike, years_before_replace).
- The last step must be named answer and compute their estimate from their own steps, even if the final
  number they typed differs from their own arithmetic.
- Leave out the sanity check at the end: it isn't part of the estimate.
- "said" quotes the student's own words for that step, briefly.
- If they state a running total along the way ("so that's about 30 crore households"), make the computed
  step that total belongs to and list it under stated_totals with the step's name and the number they said.
- If there are no usable numbers at all, return no steps."""

READ_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["steps", "stated_totals"],
    "properties": {
        "steps": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["name", "value", "said"],
            "properties": {"name": {"type": "string"}, "value": {"type": "string"}, "said": {"type": "string"}}}},
        "stated_totals": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["step", "said_value", "said"],
            "properties": {"step": {"type": "string"}, "said_value": {"type": "string"}, "said": {"type": "string"}}}},
    },
}

FINDING_IDS = ["stock_flow", "period_mismatch", "wrong_base", "double_count", "missing_growth", "unit_error",
               "missing_segment", "wrong_structure", "no_basis", "no_sanity_check", "other"]

CRITIC_SYSTEM = """You review the LOGIC of a student's guesstimate for an MBA case interview. You are not
shown the real answer, on purpose: judge the structure, never whether the final number "looks right".

Look for these problems (use the id given):
- stock_flow: the question asks for a flow (sales, trips per day) but the tree counts a stock (things that
  exist), or the reverse, with no conversion (lifespan, replacement cycle, frequency).
- period_mismatch: the drivers are per day/month but the question is per year (or similar) with no conversion.
- wrong_base: a share or rate applied to the wrong base, e.g. a per-household share multiplied by people.
- double_count: something counted twice, e.g. "movements" already include arrivals and departures, then x2.
- missing_growth: sales in a growing market built from replacement only, with no first-time buyers.
- unit_error: units that don't follow through (litres vs millilitres, people vs households, lakh vs crore slip).
- missing_segment: a large segment left out that changes the answer materially (e.g. only urban households).
- wrong_structure: the tree can't produce what the question asks for, for some other structural reason.
- no_basis: assumptions with no reason given at all, that an interviewer would challenge (list them in lines).
- no_sanity_check: no cross-check of the answer from a second angle at the end.
- other: any other real logic problem.
Severity: major only if it changes the structure or likely shifts the answer by 2x or more; otherwise minor.
Don't report arithmetic slips; the code checks the arithmetic. Don't nitpick: only problems an interviewer
would actually raise. Report nothing if the logic is sound. Write to the student as "you", briefly and plainly.
lines: the tree step names each finding is about.

Also map tree steps to the benchmark drivers listed, only where the step is clearly the same quantity on the
same basis (a per-household share is not a per-person share). Leave a step out if nothing matches.
strengths: one or two specific things the student did well, if any."""


def _critic_schema(step_names, drivers):
    return {
        "type": "object", "additionalProperties": False, "required": ["findings", "matches", "strengths"],
        "properties": {
            "findings": {"type": "array", "items": {
                "type": "object", "additionalProperties": False,
                "required": ["id", "severity", "title", "detail", "lines"],
                "properties": {"id": {"type": "string", "enum": FINDING_IDS},
                               "severity": {"type": "string", "enum": ["major", "minor"]},
                               "title": {"type": "string"}, "detail": {"type": "string"},
                               "lines": {"type": "array", "items": {"type": "string"}}}}},
            "matches": {"type": "array", "items": {
                "type": "object", "additionalProperties": False, "required": ["step", "driver"],
                "properties": {"step": {"type": "string", "enum": step_names or ["none"]},
                               "driver": {"type": "string", "enum": drivers or ["none"]}}}},
            "strengths": {"type": "array", "items": {"type": "string"}},
        },
    }


def _snake(name, used):
    n = re.sub(r"[^a-z0-9_]+", "_", name.lower()).strip("_") or "step"
    if n[0].isdigit():
        n = "n_" + n
    base, i = n, 2
    while n in used:
        n, i = f"{base}_{i}", i + 1
    used.add(n)
    return n


def read_live(text, scope):
    out = llm.call_json(scope, "reviewer", "read your reasoning into a tree", READ_SYSTEM,
                        f"The student's reasoning:\n\n{text}", READ_SCHEMA, effort="low")
    if not out["steps"]:
        return "", {"source": "sentences", "checkpoints": [], "error": "no numbers found in your reasoning"}
    used, rename, lines = set(), {}, []
    for s in out["steps"][:-1]:
        rename[s["name"]] = _snake(s["name"], used | {"answer"})
    rename[out["steps"][-1]["name"]] = "answer"
    for s in out["steps"]:
        expr = s["value"].strip()
        for old in sorted(rename, key=len, reverse=True):  # longest first so names inside names stay intact
            expr = re.sub(rf"(?<![\w.]){re.escape(old)}(?![\w])", rename[old], expr)
        said = s["said"].replace('"', "'").replace("\n", " ").strip()
        lines.append((rename[s["name"]], expr, said))
    w = max(len(n) for n, _, _ in lines)
    tree = "\n".join(f"{n.ljust(w)} = {e}" + (f"   # you said: \"{c}\"" if c else "") for n, e, c in lines)
    engine.parse_tree(tree)  # raises TreeError if Claude wrote something the engine can't evaluate
    cps = [{"said": engine.parse_number(t["said_value"]), "step": rename.get(t["step"]), "clause": t["said"]}
           for t in out["stated_totals"] if rename.get(t["step"]) and engine.parse_number(t["said_value"])]
    return tree, {"source": "sentences", "checkpoints": cps, "reader": "claude"}


def read(text, scope):
    """Step 1, in whichever mode is on. A typed  name = value  tree is always used as it is."""
    tree, notes = read_reasoning(text)
    if notes["source"] == "tree" or not llm.is_live():
        return tree, notes
    try:
        return read_live(text, scope)
    except (llm.LiveError, engine.TreeError, KeyError, ValueError) as e:
        llm.fell_back(scope, "reviewer", "reading", e)
        return tree, dict(notes, reader="rules (Claude failed)")


def logic_live(steps, case, reasoning, typed_final, notes, scope):
    """Pass A with Claude. The arithmetic checks (final mismatch, sums along the way) stay in code."""
    rule_findings, _ = logic_checks(steps, case, reasoning, typed_final, notes)
    arithmetic = [f for f in rule_findings if f["id"] in ("final_mismatch", "checkpoint_slip")]
    env = engine.evaluate(steps)
    names = [s["name"] for s in steps]
    leaves = [s["name"] for s in steps if s["leaf"]]
    tree = "\n".join(f"{s['name']} = {s['expr']}   (= {engine.fmt(env[s['name']], case['market'])})"
                     + (f"   # {s['reason']}" if s["reason"] else "") for s in steps)
    drivers = [f"- {k}: {store.BENCH[k]['label']} ({store.BENCH[k]['unit']}"
               + (", per household" if store.BENCH[k].get("per") == "household" else "") + ")" for k in case["drivers"]]
    user = (f"Market: {store.MARKETS[case['market']]}\nQuestion: {case['question']}\n"
            f"Counts as: {case['definition']}\nUnit: {case['unit']}\n"
            f"Kind: {case['kind']} (period: {case['period']})"
            + ("\nThis is a growing market." if case.get("growth") else "")
            + f"\n\nThe student's reasoning:\n{reasoning}\n\nTheir tree, with values the code computed:\n{tree}"
            + (f"\n\nBenchmark drivers to map steps to:\n" + "\n".join(drivers) if drivers else ""))
    out = llm.call_json(scope, "reviewer", "pass A: check the logic (no answer shown)", CRITIC_SYSTEM, user,
                        _critic_schema(names, list(case["drivers"])), effort="medium")
    findings = list(arithmetic)
    for f in out["findings"]:
        if any(x["id"] == f["id"] for x in findings):
            continue
        findings.append(_f(f["id"], f["severity"], f["title"], f["detail"], [l for l in f["lines"] if l in names]))
    matched, used = {}, set()
    for m in out["matches"]:
        if m["step"] in leaves and m["driver"] in case["drivers"] and m["step"] not in matched \
                and m["driver"] not in used and _plausible(store.BENCH[m["driver"]], env[m["step"]]):
            matched[m["step"]] = m["driver"]
            used.add(m["driver"])
    return findings, matched, out["strengths"]


def review(steps, case, reasoning, typed_final, low, high, notes, scope):
    strengths, by = [], "rules"
    if llm.is_live():
        try:
            findings, matched, strengths = logic_live(steps, case, reasoning, typed_final, notes, scope)
            by = "claude"
        except (llm.LiveError, KeyError, ValueError) as e:
            llm.fell_back(scope, "reviewer", "logic check", e)
    if by == "rules":
        findings, matched = logic_checks(steps, case, reasoning, typed_final, notes)
    store.trace(scope, "reviewer", "pass A: logic checked without the answer",
                {"by": by, "findings": [f["id"] for f in findings], "matched_drivers": matched},
                mode=llm.MODE)
    result = compare(steps, case, findings, matched, typed_final, low, high)
    store.trace(scope, "reviewer", "pass B: compared with the answer (in code)",
                {"outcome": result["outcome"], "factor": result["factor"], "in_range": result["in_range"],
                 "assumptions_checked": len(result["assumptions"]), "unchecked": result["unchecked"]}, mode=llm.MODE)
    if strengths and result["good"].startswith("You committed to a number"):
        result["good"] = strengths[0]  # rules found nothing specific to praise; Claude's note is better
    result["strengths"] = strengths
    result["findings"] = findings
    result["tree"] = engine.public(steps)
    result["reviewed_by"] = by
    return result


def rescore(steps, case, prev, typed_final, low, high):
    """Pass B again, in code, after the researcher replaced benchmark figures with sourced ones."""
    matched = {a["name"]: a["driver"] for a in prev["assumptions"]}
    result = compare(steps, case, prev["findings"], matched, typed_final, low, high)
    for k in ("strengths", "findings", "tree", "reviewed_by"):
        result[k] = prev[k]
    if prev["strengths"] and result["good"].startswith("You committed to a number"):
        result["good"] = prev["strengths"][0]
    return result
