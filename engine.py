"""The maths engine. Plain code, no AI: it reads numbers the way people write them in India
and Singapore, evaluates a driver tree, and works out which assumption moved the answer most.

A driver tree is a few lines, one per step:
    households = 310M            # census says about 310 million
    own_share  = 50%             # half own a scooter or bike
    fleet      = households * own_share
    life_years = 10              # people keep them about 10 years
    sales      = fleet / life_years
The last line is the answer. Text after # is the reason for that step.
"""
import ast, math, re

SCALES = {"k": 1e3, "thousand": 1e3, "lakh": 1e5, "lakhs": 1e5, "lac": 1e5, "m": 1e6, "mn": 1e6,
          "million": 1e6, "millions": 1e6, "cr": 1e7, "crore": 1e7, "crores": 1e7,
          "b": 1e9, "bn": 1e9, "billion": 1e9, "billions": 1e9, "t": 1e12, "trillion": 1e12}
WORD_NUMBERS = {"half": 0.5, "a half": 0.5, "a third": 1 / 3, "one third": 1 / 3, "a quarter": 0.25,
                "one quarter": 0.25, "two thirds": 2 / 3, "three quarters": 0.75}
NUM = r"(\d[\d,]*(?:\.\d+)?)"
SCALE_RE = "|".join(sorted(SCALES, key=len, reverse=True))
NUM_TOKEN = re.compile(NUM + r"\s*(%|percent\b|(?:" + SCALE_RE + r")\b)?", re.I)
EXPR_NUM = re.compile(r"(?<![A-Za-z_\d.])" + NUM_TOKEN.pattern, re.I)  # skips digits inside names like q1_sales


class TreeError(Exception):
    pass


def parse_number(text):
    """'19.6M', '2 crore', '1,50,000', '45%', '3.5 lakh' -> float. None if there's no number."""
    if text is None:
        return None
    s = str(text).strip().lower().replace("₹", "").replace("$", "")
    if not s:
        return None
    m = NUM_TOKEN.search(s)
    if not m:
        return None
    v = float(m.group(1).replace(",", ""))
    suf = (m.group(2) or "").lower()
    if suf in ("%", "percent"):
        return v / 100
    return v * SCALES.get(suf, 1)


def fmt(v, market=None):
    """Readable number: 19600000 -> '19.6M' (and '1.96 crore' for India)."""
    if v is None:
        return "?"
    if isinstance(v, float) and math.isnan(v):
        return "?"
    a = abs(v)
    if 0 < a < 1:
        return f"{v * 100:.3g}%"
    for div, s in ((1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "k")):
        if a >= div:
            out = f"{v / div:.3g}{s}"
            break
    else:
        out = f"{v:.3g}"
    if market == "IN" and a >= 1e5:
        out += f" ({v / 1e7:.3g} crore)" if a >= 1e7 else f" ({v / 1e5:.3g} lakh)"
    return out


def factor_off(guess, real):
    """How many times off: 2.0 means double or half. Always >= 1."""
    if not guess or not real or guess <= 0 or real <= 0:
        return None
    return max(guess / real, real / guess)


# ---------- driver tree ----------

def _expr_to_python(expr):
    e = expr.replace("×", "*").replace("÷", "/").replace("−", "-")
    e = re.sub(r"(?<=[\d)\s])[xX](?=[\s\d(])", "*", e)  # 3 x 4, 3x4

    def num(m):
        return repr(parse_number(m.group(0)))
    return EXPR_NUM.sub(num, e)


ALLOWED = (ast.Expression, ast.BinOp, ast.UnaryOp, ast.Constant, ast.Name, ast.Load,
           ast.Add, ast.Sub, ast.Mult, ast.Div, ast.USub, ast.UAdd, ast.Pow)


def _eval(node, env):
    if isinstance(node, ast.Expression):
        return _eval(node.body, env)
    if isinstance(node, ast.Constant):
        return float(node.value)
    if isinstance(node, ast.Name):
        if node.id not in env:
            raise TreeError(f"'{node.id}' is used before it is defined")
        return env[node.id]
    if isinstance(node, ast.UnaryOp):
        v = _eval(node.operand, env)
        return -v if isinstance(node.op, ast.USub) else v
    if isinstance(node, ast.BinOp):
        a, b = _eval(node.left, env), _eval(node.right, env)
        if isinstance(node.op, ast.Add): return a + b
        if isinstance(node.op, ast.Sub): return a - b
        if isinstance(node.op, ast.Mult): return a * b
        if isinstance(node.op, ast.Pow): return a ** b
        if b == 0:
            raise TreeError("division by zero")
        return a / b
    raise TreeError("only numbers, names and + - * / are allowed")


def parse_tree(text):
    """Text -> list of steps {name, expr, reason, refs, leaf}. Raises TreeError with the line number."""
    steps, names = [], set()
    for i, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        body, _, reason = line.partition("#")
        if "=" not in body:
            raise TreeError(f"line {i}: write it as  name = value  or  name = a * b")
        name, _, expr = body.partition("=")
        name = re.sub(r"[^a-z0-9_]", "_", name.strip().lower()).strip("_")
        if not name or name[0].isdigit():
            raise TreeError(f"line {i}: the name needs to start with a letter")
        try:
            node = ast.parse(_expr_to_python(expr.strip()), mode="eval")
        except SyntaxError:
            raise TreeError(f"line {i}: can't read '{expr.strip()}'")
        for n in ast.walk(node):
            if not isinstance(n, ALLOWED):
                raise TreeError(f"line {i}: only numbers, names and + - * / are allowed")
        refs = [n.id for n in ast.walk(node) if isinstance(n, ast.Name)]
        steps.append({"name": name, "expr": expr.strip(), "reason": reason.strip(), "refs": refs,
                      "leaf": not refs, "node": node, "line": i})
        names.add(name)
    if not steps:
        raise TreeError("the tree is empty")
    return steps


def evaluate(steps, overrides=None):
    """Returns {name: value}. overrides swaps a leaf's value (used for the what-if check)."""
    env = {}
    for s in steps:
        env[s["name"]] = (overrides or {}).get(s["name"]) if s["name"] in (overrides or {}) \
            else _eval(s["node"], env)
    return env


def final(steps, overrides=None):
    return evaluate(steps, overrides)[steps[-1]["name"]]


def public(steps):
    env = evaluate(steps)
    return [{"name": s["name"], "expr": s["expr"], "reason": s["reason"], "leaf": s["leaf"],
             "value": env[s["name"]]} for s in steps]


def to_text(steps):
    w = max(len(s["name"]) for s in steps)
    return "\n".join(f"{s['name'].ljust(w)} = {s['expr']}" + (f"   # {s['reason']}" if s["reason"] else "")
                     for s in steps)


def sensitivity(steps, real_values):
    """real_values: {leaf name: real value}. For each, swap in the real value alone and recompute.
    Returns rows sorted by how much closer that single fix gets you."""
    base = final(steps)
    rows = []
    for name, real in real_values.items():
        fixed = final(steps, {name: real})
        rows.append({"name": name, "fixed_answer": fixed, "base_answer": base})
    all_fixed = final(steps, real_values) if real_values else base
    return rows, all_fixed
