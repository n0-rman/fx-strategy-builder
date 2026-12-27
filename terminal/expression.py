"""The rule language of YAML strategies, for example  ema(20) crosses_above ema(50) and kronos_return(12) > 0.002

Hand-written tokeniser and recursive descent: a rule can only combine what is listed here, it can never run code.

    rule:    part ("and" part)*  |  part ("or" part)*         mixing the two needs brackets
    part:    "not" part  |  sum [compare sum]                 compare: < <= > >= == != crosses_above crosses_below
    sum:     product (("+" | "-") product)*
    product: signed (("*" | "/") signed)*
    signed:  "-" signed  |  number  |  name  |  function(bars)  |  "(" rule ")"

Two things are settled here for every strategy:
  - a value that does not exist (warm-up, division by zero) is unknown, and a comparison with it is neither true nor false
  - Kronos is slow, so it is asked last, and only about bars where the rest of the rule leaves the answer open
"""
import difflib, re
from dataclasses import dataclass, replace
from functools import wraps
from typing import NamedTuple

import numpy as np
import pandas as pd

MAX_TEXT, MAX_DEPTH, MAX_BARS = 500, 20, 5000
KEEP = 100                                              # indicators remembered per file; 62,000 bars of one take 0.5 MB


class ExpressionError(ValueError):
    """A rule that cannot be used. The message says what is wrong and what to write instead."""


# ---------- indicators ----------

def settles(first):
    """Marks an indicator: its values before bar `first(n)` are hidden, and `indicator.first(n)` tells the warm-up.
    Results are kept with the bars, so parameter sets share them and they are freed together."""
    def mark(work_out):
        @wraps(work_out)
        def indicator(bars, n):
            known = vars(bars).setdefault("indicators", {})
            values = known.get((work_out, n))
            if values is None:
                with np.errstate(all="ignore"):
                    values = np.array(work_out(bars, n), float)
                values[:first(n)] = np.nan
                values[np.isinf(values)] = np.nan
                values.flags.writeable = False          # shared, so nobody may change it
                if len(known) >= KEEP:
                    known.clear()
                known[work_out, n] = values
            return values
        indicator.first = first
        return indicator
    return mark


# ema, rsi and atr never quite forget the first price of the file. They count as settled once it weighs less than 0.3%.
@settles(lambda n: 3 * n)
def ema(bars, n):
    """Exponential average of the close, the same line the chart draws."""
    return pd.Series(bars.close).ewm(span=n, adjust=False).mean()


@settles(lambda n: n - 1)
def sma(bars, n):
    """Average of the last n closes."""
    return pd.Series(bars.close).rolling(n).mean()


@settles(lambda n: n - 1)
def stdev(bars, n):
    """Standard deviation of the last n closes, as in Bollinger bands."""
    return pd.Series(bars.close).rolling(n).std(ddof=0)


@settles(lambda n: 6 * n)
def rsi(bars, n):
    """Relative strength index, 0 to 100, with Wilder's smoothing."""
    move = np.diff(bars.close, prepend=bars.close[:1])
    up, down = wilder(np.maximum(move, 0), n), wilder(np.maximum(-move, 0), n)
    return 100 * up / (up + down)


@settles(lambda n: 6 * n)
def atr(bars, n):
    """Average true range in price units, with Wilder's smoothing."""
    before = np.append(bars.close[:1], bars.close[:-1])
    return wilder(np.maximum(bars.high, before) - np.minimum(bars.low, before), n)


@settles(lambda n: n)
def highest(bars, n):
    """Highest high of the n bars before this one, so `close > highest(20)` is a breakout."""
    return pd.Series(bars.high).rolling(n).max().shift()


@settles(lambda n: n)
def lowest(bars, n):
    """Lowest low of the n bars before this one."""
    return pd.Series(bars.low).rolling(n).min().shift()


@settles(lambda n: n)
def change(bars, n):
    """Move of the close over n bars as a share: 0.002 is +0.2%, like kronos_return."""
    return bars.close / pd.Series(bars.close).shift(n) - 1


def wilder(values, n):
    return pd.Series(values).ewm(alpha=1 / n, adjust=False).mean().to_numpy()


# ---------- words ----------

INDICATORS = {f.__name__: f for f in (ema, sma, rsi, atr, stdev, highest, lowest, change)}
KRONOS = {"kronos_return": "ret", "kronos_prob_up": "prob_up", "kronos_width": "width"}
FUNCTIONS = (*INDICATORS, *KRONOS)
PRICES = ("open", "high", "low", "close", "volume")
CLOCK = {"hour": lambda t: t // 3600 % 24, "weekday": lambda t: (t // 86400 + 3) % 7 + 1}       # Monday = 1; day 0 was a Thursday
ARITHMETIC = {"+": np.add, "-": np.subtract, "*": np.multiply, "/": np.divide, "minus": np.negative}
COMPARE = {"<": np.less, "<=": np.less_equal, ">": np.greater, ">=": np.greater_equal, "==": np.equal, "!=": np.not_equal}
CROSS = ("crosses_above", "crosses_below")
WORDS = ("and", "or", "not", *CROSS)
RESERVED = {*FUNCTIONS, *PRICES, *CLOCK, *WORDS}
NICKNAMES = {"crossover": "crosses_above", "crossunder": "crosses_below", "crosses": "crosses_above or crosses_below",
             "cross": "crosses_above or crosses_below", "std": "stdev", "max": "highest", "min": "lowest", "ma": "sma or ema",
             "avg": "sma", "mean": "sma", "price": "close", "day": "weekday", "time": "hour", "kronos": "kronos_return",
             "pips": "a price distance: 0.0020 is 20 pips (yen pairs: 0.20)"}
# A sensible comparison for what is not measured in prices; everything else is compared with the close.
TYPICAL = {"close": "> open", "volume": "> 1000", "hour": ">= 8", "weekday": "< 5", "rsi": "< 30", "change": "> 0",
           "atr": "> 0.001", "stdev": "> 0.001", "kronos_return": "> 0", "kronos_prob_up": "> 0.5", "kronos_width": "> 0.005"}


def suggest(word, known, nicknames):
    """What to write instead of a word nobody knows."""
    if word in nicknames:
        return f"Use {nicknames[word]}."
    close = " or ".join(difflib.get_close_matches(word, known, 2, .7))
    return f"Did you mean {close}?" if close else f"You can use: {', '.join(known)}."


# ---------- reading ----------

@dataclass(frozen=True)
class Node:
    """A piece of a rule. `args` holds the pieces it works on, or for value, name, param and call the plain number or words."""
    kind: str                                           # "number" or "condition"
    op: str                                             # value, name, param, call, minus, not, or the sign or word itself
    args: tuple
    text: str                                           # as written


class Token(NamedTuple):
    text: str
    kind: str                                           # number, word, sign or end
    start: int
    end: int


TOKEN = re.compile(r"\s*(?:(?P<number>(?:\d+\.?\d*|\.\d+)(?:e[-+]?\d+)?(?![\w.]))|(?P<word>[a-z_]\w*)"
                   r"|(?P<sign><=|>=|==|!=|[-+*/()<>,]))", re.ASCII)
# Text editors and web pages like to replace plain signs with prettier ones.
PLAIN = str.maketrans({"−": "-", "–": "-", "×": "*", "≤": "<=", "≥": ">=", "≠": "!=", "“": " ", "”": " ", "„": " "})
STRANGE = {"=": "To compare, write == or >=.", "&": 'Write "and".', "|": 'Write "or".', "!": 'Write "not".',
           "%": "Write 0.2% as 0.002.", "#": "A note after # belongs behind the closing quote.",
           ":": "hour is a whole number: hour >= 8.",
           "[": "Looking back with [ ] does not exist here. highest(1) and lowest(1) are the previous bar's high and low, "
                "change(1) is the move since the last close."}


def tokenise(text):
    tokens, at = [], 0
    while at < len(text):
        found = TOKEN.match(text, at)
        if not found:
            rest = text[at:].split()[0]
            raise ExpressionError(f'I can\'t read "{rest[:20]}". {STRANGE.get(rest[0], "")}'.strip())
        tokens.append(Token(found[found.lastgroup], found.lastgroup, *found.span(found.lastgroup)))
        at = found.end()
    return [*tokens, Token("", "end", at, at)]


def parse(text, kind, params=None, fixed=False):
    """Reads a rule. kind: "condition" (entries and exits) or "number" (stop and target). params: {name: values it can take}.
    fixed: only numbers and parameters may be used, no prices (target_r and require)."""
    text = " ".join(text.translate(PLAIN).lower().split())
    if not text:
        raise ExpressionError("This is empty.")
    if len(text) > MAX_TEXT:
        raise ExpressionError(f"This rule has {len(text):,} characters; the most is {MAX_TEXT}.")
    return Reader(text, params or {}, fixed).whole(kind)


class Reader:
    def __init__(self, text, params, fixed):
        self.text, self.params, self.fixed = text, params, fixed
        self.tokens, self.at, self.depth = tokenise(text), 0, 0

    def whole(self, kind):
        node = self.rule()
        if self.next.kind != "end":
            self.unexpected()
        if kind == "condition":
            return self.condition(node)
        if node.kind != "number":
            raise ExpressionError(f'"{node.text}" is a condition, but a number is needed here, for example '
                                  f'{"2" if self.fixed else "atr(14) * 1.5"}.')
        return node

    # ----- tokens -----

    @property
    def next(self):
        return self.tokens[self.at]

    def take(self, *wanted):
        if self.next.text in wanted:
            self.at += 1
            return self.tokens[self.at - 1].text

    def since(self, start):
        """The text from token `start` up to where the reader is now."""
        return self.text[self.tokens[start].start:self.tokens[self.at - 1].end]

    def unexpected(self):
        word, kind, *_ = self.next
        if kind == "word" and word not in RESERVED and word not in self.params:
            raise ExpressionError(f'I don\'t know "{word}". {suggest(word, WORDS, NICKNAMES)}')
        hint = {",": "Decimals need a point: 1.5, not 1,5.", ")": 'It has no opening "(".'}.get(
            word, "Something is missing between them, such as * or >." if kind != "sign" else "")
        raise ExpressionError(f'I did not expect "{word}" after "{self.since(0)}". {hint}'.strip())

    def deeper(self, read):
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise ExpressionError(f"More than {MAX_DEPTH} brackets, minus signs or nots inside each other.")
        node = read()
        self.depth -= 1
        return node

    # ----- numbers and conditions -----

    def number(self, node, sign):
        if node.kind == "condition":
            raise ExpressionError(f'"{node.text}" is a condition, but {sign} works on numbers. '
                                  "Join conditions with and, or, not.")
        return node

    def condition(self, node):
        if node.kind == "number":
            word = node.args[0] if node.op in ("call", "name") else ""
            example = f"{node.text} {TYPICAL[word]}" if word in TYPICAL else f"close > {node.text}"
            raise ExpressionError(f'"{node.text}" is a number, not a condition. Write, for example, {example}.')
        return node

    # ----- grammar, loosest first -----

    def rule(self):
        start, parts, joins = self.at, [self.part()], set()
        while join := self.take("and", "or"):
            joins.add(join)
            parts.append(self.part())
        if not joins:
            return parts[0]
        for part in parts:
            self.condition(part)
        if len(joins) == 2:
            raise ExpressionError('This mixes "and" with "or". Add brackets: (A or B) and C.')
        return Node("condition", joins.pop(), tuple(sorted(parts, key=asks_kronos)), self.since(start))

    def part(self):
        start = self.at
        if self.take("not"):
            return Node("condition", "not", (self.condition(self.deeper(self.part)),), self.since(start))
        left, sign = self.sum(), self.take(*COMPARE, *CROSS)
        if not sign:
            return left
        if self.fixed and sign in CROSS:
            raise ExpressionError(f'Only numbers and parameters can be used here, not "{sign}".')
        right = self.sum()
        if again := self.take(*COMPARE, *CROSS):
            raise ExpressionError(f"Compare two things at a time: {left.text} {sign} {right.text} and "
                                  f"{right.text} {again} {self.sum().text}.")
        node = Node("condition", sign, (self.number(left, sign), self.number(right, sign)), self.since(start))
        if sign in ("==", "!=") and any(n.op in ("call", "/") or (n.op == "name" and n.args[0] in PRICES) for n in walk(node)):
            raise ExpressionError(f"Prices and averages are almost never exactly equal, so {sign} only works with hour and "
                                  "weekday. Use >=, <= or crosses_above.")
        return node

    def sum(self):
        return self.chain(("+", "-"), self.product)

    def product(self):
        return self.chain(("*", "/"), self.signed)

    def chain(self, signs, read):
        start, left = self.at, read()
        while sign := self.take(*signs):
            right = read()
            left = Node("number", sign, (self.number(left, sign), self.number(right, sign)), self.since(start))
        return left

    def signed(self):
        start = self.at
        if self.take("-"):
            return Node("number", "minus", (self.number(self.deeper(self.signed), "-"),), self.since(start))
        if self.take("("):
            inner = self.deeper(self.rule)
            if not self.take(")"):
                if self.next.kind == "end":
                    raise ExpressionError('A bracket "(" is never closed.')
                self.unexpected()
            return inner
        return self.word()

    def word(self):
        word, kind, *_ = self.next
        if kind == "end":
            raise ExpressionError(f'Something is missing after "{self.tokens[self.at - 1].text}".')
        if kind == "sign" or word in WORDS:
            raise ExpressionError(f'A number, price or indicator is missing before "{word}".')
        start, self.at = self.at, self.at + 1
        if kind == "number":
            if not np.isfinite(float(word)):
                raise ExpressionError(f"{word[:20]} is too large.")
            return Node("number", "value", (float(word),), word)
        if word in self.params:
            return Node("number", "param", (word,), word)
        if self.fixed and (word in RESERVED or not self.params):
            raise ExpressionError(f'Only numbers and parameters can be used here, not "{word}".')
        if word not in RESERVED:
            known = self.params if self.fixed else (*FUNCTIONS, *PRICES, *CLOCK, *WORDS, *self.params)
            raise ExpressionError(f'I don\'t know "{word}". {suggest(word, known, {} if self.fixed else NICKNAMES)}')
        if word in FUNCTIONS:
            return Node("number", "call", (word, self.bars(word)), self.since(start))
        return Node("number", "name", (word,), word)

    def bars(self, function):
        """The brackets after a function: a whole number of bars, or a parameter that only takes whole numbers."""
        opened, (given, kind, *_) = self.take("("), self.next
        if not opened or not (kind == "number" or given in self.params):
            raise ExpressionError(f"{function} needs a number of bars or a parameter in brackets, for example {function}(20).")
        self.at += 1
        if not self.take(")"):
            raise ExpressionError(f"Only the number of bars belongs in the brackets, for example {function}(20).")
        least, values = 2 if function == "stdev" else 1, self.params[given] if given in self.params else [float(given)]
        for value in values:
            if not least <= value <= MAX_BARS or value != int(value):
                raise ExpressionError(f"{function} counts bars, so it needs whole numbers from {least} to {MAX_BARS}, "
                                      f"not {value:g}.")
        return given if given in self.params else int(values[0])


# ---------- what a rule needs ----------

def walk(node):
    """The node and everything inside it."""
    yield node
    for arg in node.args:
        if isinstance(arg, Node):
            yield from walk(arg)


def asks_kronos(node):
    return any(n.op == "call" and n.args[0] in KRONOS for n in walk(node))


def drop_kronos(node):
    """The rule without its Kronos conditions, or None if nothing is left of it."""
    if not asks_kronos(node):
        return node
    left = [n for n in map(drop_kronos, node.args) if n] if node.op in ("and", "or", "not") else []
    if not left or (len(left) == 1 and node.op != "not"):
        return left[0] if left else None
    texts = [f"({n.text})" if n.op in ("and", "or") else n.text for n in left]
    return replace(node, args=tuple(left), text=f"not {texts[0]}" if node.op == "not" else f" {node.op} ".join(texts))


def first_bar(node, params, history):
    """The first bar where everything in the rule has a value, whichever values the parameters take."""
    if node.op == "call":
        function, n = node.args
        return history - 1 if function in KRONOS else max(INDICATORS[function].first(v) for v in params.get(n, [n]))
    inside = max((first_bar(arg, params, history) for arg in node.args if isinstance(arg, Node)), default=0)
    return inside + (node.op in CROSS)


# ---------- working out ----------

class Listener:
    """Takes the place of Kronos to hear which bars a strategy asks about. It never answers."""

    def __init__(self):
        self.asked = {}                                 # {bars ahead: where}

    def ret(self, h, where):
        self.asked[h] = self.asked.get(h, False) | where
        return np.full(len(where), np.nan)

    prob_up = width = ret


class Evaluator:
    """Works out rules for these bars and parameter values."""

    def __init__(self, bars, params, kronos=None):
        self.bars, self.params, self.kronos = bars, params, kronos

    def number(self, node, where):
        """The value at each bar, NaN where it is unknown. Kronos is only asked about the bars `where`."""
        op, args = node.op, node.args
        if op == "value":
            return args[0]
        if op == "param":
            return self.params[args[0]]
        if op == "name":
            return CLOCK[args[0]](self.bars.time) if args[0] in CLOCK else getattr(self.bars, args[0])
        if op == "call":
            function, n = args[0], self.params.get(args[1], args[1])
            return getattr(self.kronos, KRONOS[function])(n, where) if function in KRONOS else INDICATORS[function](self.bars, n)
        with np.errstate(all="ignore"):
            out = ARITHMETIC[op](*(self.number(arg, where) for arg in args))
        return np.where(np.isfinite(out), out, np.nan)

    def holds(self, node, answer, where):
        """Among the bars `where`: those at which the condition is known to be `answer`, and those at which it may be.
        The two only differ while a Listener takes the place of Kronos, because its answers could still go either way."""
        op, args = node.op, node.args
        if op == "not":
            return self.holds(args[0], not answer, where)
        if op in ("and", "or"):
            every = (op == "and") == answer             # every part has to hold, otherwise one is enough
            sure = maybe = where if every else np.zeros(len(where), bool)
            for part in args:                           # those that ask Kronos come last
                yes, perhaps = self.holds(part, answer, maybe if every else where & ~sure)
                sure, maybe = (sure & yes, perhaps) if every else (sure | yes, maybe | perhaps)
            return sure, maybe
        if op in CROSS:
            both = where | np.append(where[1:], False)  # a cross needs the bar before as well
            a, b = (self.number(side, both) for side in args)
            gap = np.broadcast_to(a - b if op == "crosses_above" else b - a, len(where))
            before = np.append(np.nan, gap[:-1])
            known, true = ~np.isnan(gap + before), (gap > 0) & (before <= 0)
        else:
            a, b = (self.number(side, where) for side in args)
            known, true = ~np.isnan(a + b), COMPARE[op](a, b)
        sure = where & known & (true == answer)
        return sure, where if isinstance(self.kronos, Listener) and asks_kronos(node) else sure
