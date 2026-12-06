"""Safe maths for EVE Phase 4 recipe checks (plans/eve-visual-engine).

Recipes for equation-reveal, plot and number-line come from a model; this
checks their maths before a learner sees them. No eval and no third-party
parser: a small recursive-descent parser over a fixed grammar, evaluated with
floats. Equivalence is checked numerically at sample points, which is how a
symbolic check would be verified anyway, and is robust to rearrangement.

Grammar (ASCII, what the recipe prompt asks for):
    numbers, single-letter variables, pi, e,
    + - * / ^, parentheses, implicit multiplication (2x, 3(x+1), (a)(b)),
    sqrt sin cos tan log (base 10) ln exp abs,
    relations = < > <= >= (equations and inequalities only).
"""
import math
import random
import re
from dataclasses import dataclass

MAX_LEN = 160
FUNCTIONS = {
    "sqrt": math.sqrt, "sin": math.sin, "cos": math.cos, "tan": math.tan,
    "log": math.log10, "ln": math.log, "exp": math.exp, "abs": abs,
}
CONSTANTS = {"pi": math.pi, "e": math.e}
_TOKEN = re.compile(r"\s*(?:(\d+\.?\d*|\.\d+)|([a-zA-Z]+)|(<=|>=|[-+*/^()=<>]))")


class MathError(ValueError):
    pass


def _tokenize(text: str) -> list[tuple[str, str]]:
    if len(text) > MAX_LEN:
        raise MathError("expression too long")
    text = text.replace("×", "*").replace("·", "*").replace("−", "-").replace("÷", "/").replace("²", "^2")
    tokens, pos = [], 0
    while pos < len(text):
        if text[pos:].strip() == "":
            break
        m = _TOKEN.match(text, pos)
        if not m:
            raise MathError(f"unexpected character {text[pos:pos + 1]!r}")
        num, word, op = m.groups()
        if num:
            tokens.append(("num", num))
        elif word:
            # Split a run of letters into known names or single variables: "2xy" -> x*y, "sinx" -> sin x.
            i = 0
            while i < len(word):
                for name in sorted(list(FUNCTIONS) + list(CONSTANTS), key=len, reverse=True):
                    if word.startswith(name, i):
                        tokens.append(("func" if name in FUNCTIONS else "const", name))
                        i += len(name)
                        break
                else:
                    tokens.append(("var", word[i]))
                    i += 1
        else:
            tokens.append(("op", op))
        pos = m.end()
    return tokens


# AST nodes are tuples: ("num", v) ("var", n) ("neg", a) ("bin", op, a, b) ("call", f, a)

class _Parser:
    def __init__(self, tokens):
        self.t, self.i = tokens, 0

    def peek(self):
        return self.t[self.i] if self.i < len(self.t) else (None, None)

    def take(self):
        tok = self.peek()
        self.i += 1
        return tok

    def expr(self):
        node = self.term()
        while self.peek() in (("op", "+"), ("op", "-")):
            op = self.take()[1]
            node = ("bin", op, node, self.term())
        return node

    def term(self):
        node = self.unary()
        while True:
            kind, val = self.peek()
            if (kind, val) in (("op", "*"), ("op", "/")):
                self.take()
                node = ("bin", val, node, self.unary())
            elif kind in ("num", "var", "const", "func") or (kind, val) == ("op", "("):
                node = ("bin", "*", node, self.power())  # implicit multiplication
            else:
                return node

    def unary(self):
        if self.peek() == ("op", "-"):
            self.take()
            return ("neg", self.unary())
        if self.peek() == ("op", "+"):
            self.take()
            return self.unary()
        return self.power()

    def power(self):
        base = self.atom()
        if self.peek() == ("op", "^"):
            self.take()
            return ("bin", "^", base, self.unary())  # right-associative
        return base

    def atom(self):
        kind, val = self.take()
        if kind == "num":
            return ("num", float(val))
        if kind == "const":
            return ("num", CONSTANTS[val])
        if kind == "var":
            return ("var", val)
        if kind == "func":
            if self.peek() == ("op", "("):
                self.take()
                arg = self.expr()
                self._close()
            else:
                arg = self.power()
            return ("call", val, arg)
        if (kind, val) == ("op", "("):
            node = self.expr()
            self._close()
            return node
        raise MathError(f"unexpected {val!r}")

    def _close(self):
        if self.take() != ("op", ")"):
            raise MathError("missing )")


def parse_expression(text: str):
    p = _Parser(_tokenize(text))
    node = p.expr()
    if p.i != len(p.t):
        raise MathError(f"unexpected {p.peek()[1]!r}")
    return node


@dataclass
class Relation:
    """`left op right [op2 right2]`; a chained inequality has op2."""
    parts: list
    ops: list


def parse_relation(text: str) -> Relation:
    tokens = _tokenize(text)
    parts, ops, current = [], [], []
    depth = 0
    for tok in tokens:
        if tok == ("op", "("):
            depth += 1
        elif tok == ("op", ")"):
            depth -= 1
        if depth == 0 and tok[0] == "op" and tok[1] in ("=", "<", ">", "<=", ">="):
            parts.append(current)
            ops.append(tok[1])
            current = []
        else:
            current.append(tok)
    parts.append(current)
    if not ops or len(ops) > 2 or any(not p for p in parts):
        raise MathError("expected one relation (or a chained inequality)")
    if "=" in ops and len(ops) > 1:
        raise MathError("an equation has exactly one =")
    nodes = []
    for p in parts:
        parser = _Parser(p)
        node = parser.expr()
        if parser.i != len(p):
            raise MathError("bad expression in relation")
        nodes.append(node)
    return Relation(nodes, ops)


def evaluate(node, env: dict) -> float:
    kind = node[0]
    if kind == "num":
        return node[1]
    if kind == "var":
        if node[1] not in env:
            raise MathError(f"unknown variable {node[1]}")
        return env[node[1]]
    if kind == "neg":
        return -evaluate(node[1], env)
    if kind == "call":
        return float(FUNCTIONS[node[1]](evaluate(node[2], env)))
    _, op, a, b = node
    x, y = evaluate(a, env), evaluate(b, env)
    if op == "+":
        return x + y
    if op == "-":
        return x - y
    if op == "*":
        return x * y
    if op == "/":
        return x / y
    if abs(y) > 50 or (abs(x) > 1e6 and y > 1):
        raise OverflowError
    result = x ** y
    if isinstance(result, complex):
        raise ValueError("complex")
    return result


def variables(node) -> set[str]:
    kind = node[0]
    if kind == "var":
        return {node[1]}
    if kind == "num":
        return set()
    if kind in ("neg",):
        return variables(node[1])
    if kind == "call":
        return variables(node[2])
    return variables(node[2]) | variables(node[3])


def safe_eval(node, env) -> float | None:
    try:
        v = evaluate(node, env)
    except (ValueError, ZeroDivisionError, OverflowError, MathError):
        return None
    return v if math.isfinite(v) else None


def _close(a: float, b: float, tol: float = 1e-6) -> bool:
    return abs(a - b) <= tol * max(1.0, abs(a), abs(b))


def _rng(seed_text: str) -> random.Random:
    return random.Random(seed_text)  # deterministic per recipe


# ── Checks ───────────────────────────────────────────────────────────────────

def expressions_equivalent(a: str, b: str, samples: int = 24) -> bool:
    na, nb = parse_expression(a), parse_expression(b)
    names = sorted(variables(na) | variables(nb))
    rng, agreed = _rng(a + "|" + b), 0
    for _ in range(samples * 3):
        env = {n: rng.uniform(-5, 5) for n in names}
        va, vb = safe_eval(na, env), safe_eval(nb, env)
        if va is None and vb is None:
            continue
        if va is None or vb is None or not _close(va, vb):
            return False
        agreed += 1
        if agreed >= samples:
            break
    return agreed >= 3


def _residual(rel: Relation):
    left, right = rel.parts
    return ("bin", "-", left, right)


def _roots(fn, lo=-200.0, hi=200.0, steps=4000) -> list[float]:
    roots, prev_x, prev_v = [], None, None
    for i in range(steps + 1):
        x = lo + (hi - lo) * i / steps
        v = fn(x)
        if v is None:
            prev_x = prev_v = None
            continue
        if abs(v) < 1e-12:
            roots.append(x)
        elif prev_v is not None and (prev_v < 0) != (v < 0):
            a, b, fa = prev_x, x, prev_v
            for _ in range(80):
                m = (a + b) / 2
                fm = fn(m)
                if fm is None:
                    break
                if (fa < 0) == (fm < 0):
                    a, fa = m, fm
                else:
                    b = m
            mid = (a + b) / 2
            fm = fn(mid)
            if fm is not None and abs(fm) < 1e-6 * max(1.0, abs(prev_v), abs(v)):
                roots.append(mid)  # a real root, not a pole
        prev_x, prev_v = x, v
    merged: list[float] = []
    for r in roots:
        if not merged or abs(r - merged[-1]) > 1e-6:
            merged.append(r)
    return merged


def _points_on(rel: Relation, unknown: str, names: list[str], rng, count: int = 6) -> list[dict]:
    res = _residual(rel)
    points = []
    for _ in range(count * 4):
        env = {n: rng.uniform(1, 5) for n in names if n != unknown}
        for root in _roots(lambda x: safe_eval(res, {**env, unknown: x})):
            points.append({**env, unknown: root})
        if len(points) >= count:
            break
        if len(names) == 1:
            break
    return points


def equations_equivalent(a: str, b: str) -> bool:
    """Same solution set: every sampled solution of one satisfies the other."""
    ra, rb = parse_relation(a), parse_relation(b)
    if ra.ops != ["="] or rb.ops != ["="]:
        raise MathError("not an equation")
    names = sorted(set().union(*(variables(n) for n in ra.parts + rb.parts)))
    if not names:
        va, vb = safe_eval(_residual(ra), {}), safe_eval(_residual(rb), {})
        return va is not None and vb is not None and _close(va, 0, 1e-9) == _close(vb, 0, 1e-9)
    rng = _rng(a + "|" + b)
    for this, other in ((ra, rb), (rb, ra)):
        res_other = _residual(other)
        for unknown in names:
            pts = _points_on(this, unknown, names, rng)
            for env in pts:
                v = safe_eval(res_other, env)
                if v is None or abs(v) > 1e-5 * max(1.0, *(abs(x) for x in env.values())):
                    return False
            if pts:
                break
    a_has = any(_points_on(ra, n, names, _rng(a)) for n in names)
    b_has = any(_points_on(rb, n, names, _rng(b)) for n in names)
    return a_has == b_has


def steps_equivalent(steps: list[str]) -> int | None:
    """Index of the first step not equivalent to the one before, else None.
    Steps are all equations or all expressions."""
    for i in range(1, len(steps)):
        a, b = steps[i - 1], steps[i]
        try:
            ok = equations_equivalent(a, b) if "=" in a else expressions_equivalent(a, b)
        except MathError:
            return i
        if not ok:
            return i
    return None


def relation_holds(rel: Relation, x: float, var: str) -> bool | None:
    values = [safe_eval(p, {var: x}) for p in rel.parts]
    if any(v is None for v in values):
        return None
    ok = True
    for (left, right), op in zip(zip(values, values[1:]), rel.ops):
        if op == "<":
            ok &= left < right - 1e-9
        elif op == ">":
            ok &= left > right + 1e-9
        elif op == "<=":
            ok &= left <= right + 1e-9
        elif op == ">=":
            ok &= left >= right - 1e-9
        else:
            ok &= abs(left - right) <= 1e-9
    return ok


def single_variable(text: str) -> str:
    rel = parse_relation(text)
    names = set().union(*(variables(p) for p in rel.parts))
    if len(names) != 1:
        raise MathError("needs exactly one variable")
    return names.pop()


def function_of_x(text: str):
    """Parsed y = f(x) for plots; only x may appear."""
    node = parse_expression(text)
    extra = variables(node) - {"x"}
    if extra:
        raise MathError(f"plot functions may only use x, found {sorted(extra)}")
    return node
