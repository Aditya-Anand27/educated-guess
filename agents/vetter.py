"""Agent 4: the case vetter. You suggest a topic; it answers two questions in order.

1. Can the answer be determined? Is there a published figure with an exact definition
   and a source, so you can be scored at all?
2. Can you reason your way to a good guess? Does it break into everyday drivers
   (people x share x frequency), or is it really a recall question you can only bound?

Mock: question 1 is answered from a small stand-in bank (data/known_answers.json), and
question 2 by rules about what kind of question it is.
Live (to be wired): Claude does both, searching the web for the answer and its definition.
"""
import json, os, re, time

import store

KNOWN = [k for k in json.load(open(os.path.join(store.DATA, "known_answers.json"))) if "id" in k]

NUMERIC = re.compile(r"^\s*(how many|how much|what is the (number|size|total|count|value|volume|revenue)|"
                     r"what('s| is) the (number|size|total|count|value|volume|revenue)|estimate|number of|size of|total)\b", re.I)
# a count of a natural or official category: no chain of everyday drivers leads to it
RECALL = re.compile(r"\b(species|languages?|dialects?|islands?|rivers?|lakes?|mountains?|peaks?|elements?|bones?|"
                    r"states|districts|tribes|words|letters|festivals|national parks|constituencies|planets|stars)\b", re.I)
# behaviour you can build from people x share x frequency
FLOW = re.compile(r"\b(sold|sell|sales|buy|bought|users?|customers?|subscribers?|consum\w*|eat|eaten|drink|drunk|"
                  r"trips?|rides?|passengers?|journeys?|ridership|revenue|spend\w*|market size|orders?|deliver\w*|"
                  r"visits?|visitors?|tickets?|cups?|litres?|liters?|kg|tonnes?|bookings?|downloads?|transactions?)\b", re.I)
# things that exist to serve people: population / people served by each
INFRA = re.compile(r"\b(stores?|outlets?|shops?|restaurants?|cafes?|stations?|pumps?|schools?|hospitals?|clinics?|"
                   r"atms?|branches|screens?|centres?|centers?|gyms?|salons?|pharmacies|hotels?|rooms?|taxis?|buses|"
                   r"cars?|flats?|homes?|houses?|apartments?|dentists?|doctors?|teachers?|vending machines?|toilets?)\b", re.I)
YEAR = re.compile(r"\b(19|20)\d\d\b|\b(today|currently|now|this year|last year)\b", re.I)
PERIOD = [("day", re.compile(r"\b(per day|a day|daily|each day|every day|on an? (average|typical) (week)?day)\b", re.I)),
          ("month", re.compile(r"\b(per month|a month|monthly|each month|in a month)\b", re.I)),
          ("year", re.compile(r"\b(per year|a year|annually|yearly|each year|every year|in a year|in (19|20)\d\d)\b", re.I))]

BASE_DRIVERS = {"IN": ["in_population", "in_households"], "SG": ["sg_total_pop", "sg_resident_pop", "sg_households"]}
SKELETONS = {
    "durable": ["households", "share that own one", "years before it's replaced", "+ first-time buyers"],
    "consumption": ["people (or households)", "share who use it", "how often each uses it", "how much each time"],
    "infra": ["population", "people served by each one", "(check: how busy is one on a typical day?)"],
}


def _known(question, market):
    q = question.lower()
    for k in KNOWN:
        if k["market"] == market and all(any(w in q for w in group) for group in k["match"]):
            return k
    return None


def _unit(question):
    m = re.search(r"how (many|much)\s+(.+?)(\s+(are|were|is|was|does|do|did|have|has|will|would|get|in|on|per|sold|eaten|used)\b|\?|$)",
                  question, re.I)
    return m.group(2).strip() if m else "units"


def _shape(question):
    for p, rx in PERIOD:
        if rx.search(question):
            return "flow", p
    if FLOW.search(question):
        return "flow", "year"
    return "stock", "none"


def vet(question, market):
    question = re.sub(r"\s+", " ", (question or "").strip())
    if len(question) < 8:
        raise ValueError("type a question, e.g. How many bird species are there in India?")
    if not question.endswith("?"):
        question += "?"
    scope = f"vet:{int(time.time() * 1000)}"
    mname = store.MARKETS[market]
    notes, rewrites = [], []
    store.trace(scope, "vetter", "checking your topic", {"question": question, "market": market})

    # ---- 1. can the answer be determined? ----
    known = _known(question, market)
    if not NUMERIC.search(question):
        ans = {"status": "no", "headline": "Not a number question",
               "detail": "A guesstimate needs a single number as the answer. Start with 'How many...' or 'How much...'."}
    elif known and known.get("ambiguity") and known["question"].lower().rstrip("?") != question.lower().rstrip("?") \
            and "definition" in known["ambiguity"].lower():
        ans = {"status": "needs_definition", "headline": "Answerable, but only once you pin down the definition",
               "detail": known["ambiguity"], "suggested_question": known["question"]}
    elif known:
        ans = {"status": "yes", "headline": "Yes: there's a published figure to score against",
               "detail": f"Source: {known['source']}. Counts as: {known['definition']}"
                         + (f" Caveat: {known['ambiguity']}" if known.get("ambiguity") else "")}
    else:
        ans = {"status": "unknown", "headline": "Can't tell in mock mode",
               "detail": f"Mock mode only knows {len(KNOWN)} stand-in topics. Live mode would search for a published "
                         "figure and its exact definition, and reject the topic if sources disagree."}
    if known:
        ans.update(source=known["source"], definition=known["definition"])
    if ans["status"] != "no" and not YEAR.search(question) and not known:
        notes.append("No year given. Figures change over time, so the latest available figure would be used.")
    store.trace(scope, "vetter", "check 1: can the answer be determined?",
                {"status": ans["status"], "matched": known["id"] if known else None,
                 "note": "mock: stand-in bank instead of web search"})

    # ---- 2. can you reason to a good guess? ----
    unit = known["unit"] if known else _unit(question)
    if RECALL.search(question):
        res = {"status": "bound_only", "headline": "Only roughly: you can bound it, not build it",
               "detail": f"This counts a natural or official category ({RECALL.search(question).group(0)}). "
                         "No chain of everyday drivers (people × share × frequency) leads to it, so you'd mostly be recalling. "
                         "The best you can do is bound it: a known total for a larger area, scaled by size or "
                         "by how diverse the place is. Interviewers rarely ask these for that reason.",
               "skeleton": ["a total you know for a bigger area (e.g. the world)", "the share this place represents",
                            "an adjustment for how unusual it is"]}
        rewrites = [f"How many people in {mname} visit bird sanctuaries or nature reserves each year?",
                    f"How much do people in {mname} spend on wildlife tourism each year?"] \
            if re.search(r"bird|species|wildlife|animal", question, re.I) else \
            [f"Ask about behaviour around the topic in {mname}: who buys it, uses it, visits it, or spends on it."]
    elif FLOW.search(question):
        durable = re.search(r"\b(sold|sales|buy|bought)\b", question, re.I) and \
            re.search(r"\b(car|bike|scooter|phone|tv|fridge|refrigerator|laptop|ac|air conditioner|washing machine|"
                      r"two-wheeler|vehicle|watch|mattress)s?\b", question, re.I)
        sk = SKELETONS["durable" if durable else "consumption"]
        res = {"status": "good", "headline": "Yes: it breaks into everyday drivers",
               "detail": "This is about behaviour, so you can build it from who does it, how often, and how much.",
               "skeleton": sk}
    elif INFRA.search(question):
        res = {"status": "good", "headline": "Yes: size it from the people it serves",
               "detail": "Things that exist to serve people can be sized as population ÷ people served by each, "
                         "then sense-checked by how busy one is.", "skeleton": SKELETONS["infra"]}
    else:
        res = {"status": "unclear", "headline": "Unclear: I can't see an obvious driver tree",
               "detail": "It isn't clearly about behaviour or about things that serve people. It may still work; "
                         "try writing the first two drivers before committing to it.", "skeleton": []}
    res["benchmarks"] = [store.BENCH[k]["label"] for k in BASE_DRIVERS[market]]
    store.trace(scope, "vetter", "check 2: can you reason to a good guess?",
                {"status": res["status"], "note": "mock: rules about question type; live mode would ask Claude"})

    # ---- verdict ----
    a, r = ans["status"], res["status"]
    if a == "no" or (a == "unknown" and r == "bound_only"):
        verdict = {"status": "rejected", "can_add": False, "scored": False,
                   "label": "Not a good case" + (": nothing to score and nothing to reason through." if a != "no" else ".")}
    elif a == "unknown":
        verdict = {"status": "unscored", "can_add": True, "scored": False,
                   "label": "You can practise the reasoning, but without a score: no answer to check against."}
    elif r == "bound_only":
        verdict = {"status": "recall", "can_add": True, "scored": True,
                   "label": "Answerable, but mostly recall. Fine as a bounding exercise; weak as interview practice."}
    else:
        verdict = {"status": "ready", "can_add": True, "scored": True,
                   "label": "Good case: a checkable answer you can reason towards."
                            + (" Use the narrower question below." if a == "needs_definition" else "")}

    proposal = None
    if verdict["can_add"]:
        kind, period = (known["kind"], known["period"]) if known else _shape(question)
        proposal = {
            "id": None, "market": market, "industry": "Your topic", "difficulty": 3 if r == "good" else 4,
            "question": known["question"] if a == "needs_definition" else question,
            "definition": known["definition"] if known else "As you worded it. (Mock mode found no published definition.)",
            "unit": unit, "kind": kind, "period": period,
            "growth": bool(re.search(r"\b(sold|sales)\b", question, re.I)),
            "answer": known["answer"] if known else None, "source": known["source"] if known else None,
            "drivers": BASE_DRIVERS[market], "custom": True, "vet_status": verdict["status"]}
    store.trace(scope, "vetter", "verdict", {"verdict": verdict["status"], "scored": verdict["scored"]})
    return {"question": question, "market": market, "market_name": mname, "answerable": ans, "reasonable": res,
            "verdict": verdict, "notes": notes, "rewrites": rewrites, "proposal": proposal, "scope": scope}
