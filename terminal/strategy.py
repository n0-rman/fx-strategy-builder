"""What to trade and when: strategies from YAML and Python files, the costs of each instrument, and the test that a Python
strategy cannot see the future.

A YAML file is data. It is read word by word and can only combine what terminal/expression.py knows. A Python strategy is a
program, so it is only ever loaded from the strategies folder and never from anything a page sends.
"""
import itertools, math, re, textwrap, traceback
from copy import copy
from dataclasses import replace
from decimal import Decimal
from numbers import Real
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import yaml

from terminal import manage
from terminal.engine import Costs, Signals
from terminal.expression import (
    KRONOS, RESERVED, Evaluator, ExpressionError, Listener, Node, asks_kronos, drop_kronos, first_bar, parse, suggest, walk,
    written)
from terminal.signals import KronosSettings

MAX_FILE, MAX_SETS, MAX_PROBLEMS = 20_000, 400, 20
RISK = (0.0001, 0.1, "It is the share of the account lost at the stop. For 1% write 0.01.")
COSTS = {"pip": (0.0001, 10), "spread": (0, 1000), "slippage": (0, 100), "commission": (0, 1000), "lot": (1, 10**7),
         "funding_long": (-50, 50), "funding_short": (-50, 50)}         # lowest and highest, in the units of engine.Costs
JUMPS = (.0003, .001, .003, .01, .05) * 2               # first moves after a change in the lookahead check, one per cut
RULES = {"entry_long": "long", "entry_short": "short", "exit_long": "exit_long", "exit_short": "exit_short"}  # key: Signals field
ENTRIES, DISTANCES = ("entry_long", "entry_short"), ("stop", "target")
KEYS = ("name", *RULES, "stop", "target", "target_r", "risk_per_trade", "timeframe", "params", "defaults", "require", "kronos",
        "manage")
STOPS, TARGETS = "stop (price distance)", "target_r (multiple of the stop) or target (price distance)"
NICKNAMES = {"entry": "entry_long or entry_short", "exit": "exit_long or exit_short", "long": "entry_long",
             "short": "entry_short", "risk": "risk_per_trade", "stop_loss": STOPS, "sl": STOPS, "take_profit": TARGETS,
             "tp": TARGETS, **{key: f"{key} below manage, with two spaces in front" for key in manage.KNOWN}}
# What goes wrong inside a Python strategy. Not every Exception: the API cancels a run with one of its own.
MISTAKES = (ArithmeticError, AssertionError, AttributeError, ImportError, LookupError, MemoryError, NameError, OSError,
            RuntimeError, SystemExit, TypeError, ValueError)


class StrategyError(ValueError):
    """Everything that is wrong with a file, so that it can be put right in one go."""

    def __init__(self, file, problems):
        self.problems = problems                        # [{"where": key, "line": number or None, "message": text}]
        spot = lambda p: ", ".join(filter(None, (file, p["line"] and f"line {p['line']}", p["where"])))
        super().__init__("\n".join(f"{spot(p)}: {p['message']}" for p in problems))


# ---------- strategies ----------

class Strategy:
    """A trading idea. A Python file in the strategies folder holds one class that inherits from this one, changes what differs
    from the values below, and writes `decide` and `warmup`. strategies/bollinger_fade.py is an example."""
    name = ""                                           # the name of the file if left out
    params = {}                                         # {parameter: every value to try}
    defaults = {}                                       # {parameter: value for a single run}; the middle one for those left out
    risk = 0.01                                         # share of the account that is lost at the stop
    timeframe = None                                    # seconds per bar; None takes the bars as they are in the price file
    kronos = KronosSettings()

    text, file, path, lines = "", "", None, {}          # filled in when a file is loaded; `lines` is {key: line} of a YAML file

    def decide(self, bars, params, kronos):
        """Signals (see terminal/engine.py), one value per bar. The value at bar i may only use bars 0 to i. With `horizons`,
        kronos.ret(h, where), prob_up(h, where) and width(h, where) answer for the bars `where`, else `kronos` is None."""
        raise NotImplementedError("Write decide(self, bars, params, kronos). It returns the Signals.")

    def warmup(self):
        """Bars before the first signal: enough for the slowest indicator, whichever values of `params` are used."""
        raise NotImplementedError("Write warmup(self). It returns how many bars pass before the first signal.")

    def horizons(self):
        """How many bars ahead `decide` asks Kronos to look, for example [12]."""
        return []

    @property
    def uses_kronos(self):
        return bool(self.horizons())

    def grid(self):
        """Every parameter set to try."""
        return combinations(self.params)

    def settled(self, bars):
        return np.arange(len(bars)) >= self.warmup()

    def signals(self, bars, params, kronos=None):
        """What `decide` returns, checked. There are no signals before the slowest indicator of the whole grid has settled, so
        that every parameter set is judged on the same bars."""
        if self.uses_kronos and kronos is None:
            raise ValueError(f"{self.name} needs Kronos.")
        try:
            given = self.decide(bars, params, kronos)
        except MISTAKES as e:
            if self.path:
                raise python_error(self.path, e) from e
            raise
        if not isinstance(given, Signals):
            raise self.error("", "decide() must end with: return Signals(long=..., short=..., exit_long=..., exit_short=..., "
                                 "stop=..., target=...).")
        if not isinstance(given.plan, manage.Plan | None):
            raise self.error("plan", "This must be a Plan of terminal/manage.py, for example Plan(max_bars=48), or be left out.")
        settled, out = self.settled(bars), {}
        told = {name: getattr(given, name) for name in (*RULES.values(), *DISTANCES)}
        moves = {f"manage {key}": values for key in manage.DISTANCES if (values := getattr(given.plan, key, None)) is not None}
        for name, values in (told | moves).items():
            values, number = np.asarray(values), name not in RULES.values()
            if values.dtype.kind not in ("fiu" if number else "b") or values.shape not in ((), settled.shape):
                raise self.error(name, f"decide() must give one {'number' if number else 'True or False'} per bar here.")
            out[name] = np.where(settled & np.isfinite(values), values.astype(float), np.nan) if number else settled & values
        for name in (*(DISTANCES[:1] if "target_r" in self.lines else DISTANCES), *moves):
            share = (out[name] / bars.close)[~np.isnan(out[name])]
            if len(share) and np.median(share) > .2:
                raise self.error(name, "This must be a distance, not a price. For 1.5 ATR write atr(14) * 1.5. For 20 pips write "
                                       "0.0020 (yen pairs: 0.20).")
        plan = given.plan and replace(given.plan, **{name.removeprefix("manage "): out.pop(name) for name in moves})
        return Signals(**out, plan=plan)

    def error(self, where, message):
        return fault(self.file, message, where, self.lines.get(where))

    def wanted(self, bars, params):
        """{bars ahead: where}: the bars Kronos will be asked about, found without asking it."""
        listener = Listener()
        if self.uses_kronos:
            self.signals(bars, params, listener)
        return listener.asked

    def parts(self, bars, params, kronos=None):
        """How often each rule was true."""
        signals = self.signals(bars, params, kronos)
        return [{"rule": rule, "fired": int(getattr(signals, name).sum()), "parts": []} for rule, name in RULES.items()]

    def without_kronos(self):
        """The same strategy without its Kronos conditions, None if that is not possible."""
        return None

    def fresh(self):
        """A new object that remembers nothing of earlier runs."""
        return load_python(self.path) if self.path else copy(self)


class RuleStrategy(Strategy):
    """The rules of a YAML file. `rules` holds them parsed, by key, and `sets` the parameter sets that `require` allows. What
    stands below manage is there as "manage trail" and so on if it is a number, and in `choices` if it is a word."""

    def __init__(self, **given):
        vars(self).update(given)

    def grid(self):
        return [dict(one) for one in self.sets]

    def warmup(self):
        return max(first_bar(rule, self.params, self.kronos.history) for rule in self.rules.values())

    def horizons(self):
        return horizons(self.rules.values(), self.params)

    def decide(self, bars, params, kronos):
        work, never = Evaluator(bars, params, kronos), np.zeros(len(bars), bool)
        settled, entered, signals = self.settled(bars), never, {}
        for key, name in RULES.items():
            signals[name], maybe = work.holds(self.rules[key], True, settled) if key in self.rules else (never, never)
            if key in ENTRIES:
                entered = entered | maybe
        needed = settled if self.choices.get("add") == "loss" else entered          # such a trade begins without a signal
        distance = lambda key: work.number(self.rules[key], needed) if key in self.rules else np.nan
        stop, target = distance("stop"), distance("target")
        if "target" in self.rules:                      # to the engine an unknown target is none, but this strategy wants one
            signals |= {name: signals[name] & ~np.isnan(target) for name in ("long", "short")}
        if "target_r" in self.rules:
            target = stop * distance("target_r")
        return Signals(**signals, stop=stop, target=target, plan=self.plan(work, settled, target))

    def plan(self, work, settled, target):
        """The lines below manage with the numbers of this parameter set, None if there are none."""
        given, made = dict(self.choices), {"distance": np.asarray, "whole": int, "number": float}
        for name, kind in ((name, one["kind"]) for name, one in manage.KNOWN.items() if f"manage {name}" in self.rules):
            rule = self.rules[f"manage {name}"]
            given[name] = (tuple(int(work.number(part, settled)) for part in rule.args) if kind == "hours" else
                           made[kind](work.number(rule, settled)))
        if "add_step" in given and "target" in self.rules:      # nothing is added where this strategy knows no target
            given["add_step"] = np.where(np.isnan(target), np.nan, given["add_step"])
        return manage.Plan(**given) if given else None

    def parts(self, bars, params, kronos=None):
        """How often each rule was true, and how its parts lead there: behind "and" a part is counted among the bars that passed
        the parts before it, behind "or" among those that did not."""
        work, out = Evaluator(bars, params, kronos), []
        value = lambda word: str(params.get(word[0], word[0]))
        for key in (key for key in RULES if key in self.rules):
            rule, left, parts = self.rules[key], self.settled(bars), []
            for part in rule.args if rule.op in ("and", "or") else (rule,):
                true = work.holds(part, True, left)[0]
                left = left & ~true if rule.op == "or" else true
                parts.append({"text": re.sub(r"\b[a-z_]\w*", value, part.text), "true": int(true.sum())})
            fired = sum(p["true"] for p in parts) if rule.op == "or" else parts[-1]["true"]
            out.append({"rule": key, "fired": fired, "parts": parts})
        return out

    def without_kronos(self):
        if not self.uses_kronos:
            return None
        rules = {key: drop_kronos(rule) if key in RULES else rule for key, rule in self.rules.items()}
        rules = {key: rule for key, rule in rules.items() if rule and not asks_kronos(rule)}
        lost = [key for key in self.rules if key not in rules and key not in ("exit_long", "exit_short")]
        if lost or unfinished(rules, self.choices):
            return None
        params = {word: values for word, values in self.params.items() if word in names(rules.values())}
        keep = lambda one: {word: one[word] for word in params}
        sets = list({tuple(keep(one).values()): keep(one) for one in self.sets}.values())
        return RuleStrategy(**vars(self) | {"name": f"{self.name} without Kronos", "rules": rules, "params": params, "sets": sets,
                                            "defaults": keep(self.defaults)})


def combinations(params):
    return [dict(zip(params, values)) for values in itertools.product(*params.values())]


def names(rules):
    """The parameters these rules use."""
    used = [node.args[node.op == "call":] for rule in rules for node in walk(rule) if node.op in ("param", "call")]
    return {word for args in used for word in args if isinstance(word, str)}


def horizons(rules, params):
    """How many bars ahead these rules ask Kronos to look."""
    asked = {n.args[1] for rule in rules for n in walk(rule) if n.op == "call" and n.args[0] in KRONOS}
    return sorted({h for given in asked for h in params.get(given, [given])})


def unfinished(rules, choices):
    """[(key, message)] for what is missing or does not go together."""
    out, turns = [], choices.get("opposite", "ignore") != "ignore"
    ways_out = {"target", "target_r", *(f"manage {key}" for key in manage.WAYS_OUT if key != "break_even")}
    if not set(ENTRIES) & set(rules):
        out.append(("", 'There is no entry rule. Add, for example, entry_long: "close > highest(20)".'))
    if "stop" not in rules:
        out.append(("", 'stop is missing; it sets the position size. Try stop: "atr(14) * 1.5".'))
    if "target" in rules and "target_r" in rules:
        out.append(("target", "Use target or target_r, not both."))
    if turns and len(set(ENTRIES) & set(rules)) == 1:
        out.append(("manage opposite", "There is only one entry rule, so a signal for the other side never comes. Add the other "
                                       "rule or delete this."))
    for side in ("long", "short"):
        enter, leave = f"entry_{side}", f"exit_{side}"
        if enter in rules and not {leave, *ways_out} & set(rules) and not turns:
            out.append((enter, f"Nothing closes a winning {side} trade. Add target_r: 2 or an {leave} rule."))
        if leave in rules and enter not in rules:
            out.append((leave, f"There is no {enter}, so this closes nothing. Add that rule or delete this one."))
    return out


# ---------- reading YAML ----------

NUMBER = re.compile(r"[-+]?(\d+\.?\d*|\.\d+)(e[-+]?\d+)?", re.ASCII | re.IGNORECASE)
GLUED = re.compile(r"\s*\w+:\S")                        # a line without the space that YAML needs after the colon
NO_SPACE = "A space is missing after the colon."
UNREADABLE = ('I can\'t read this. Write each line like  stop: "atr(14) * 1.5"  with a space after the colon and the rule in '
              "quotes. Only lines that belong to the one above start with spaces.")
RANGE = "A range has three numbers, [from, to, step], for example [10, 30, 5] or [0.5, 2, 0.5]. One value has no brackets."


class PlainLoader(yaml.SafeLoader):
    """Refuses tags, anchors and aliases. No strategy needs them, and hostile files are made of them."""

    def compose_node(self, parent, index):
        event = self.peek_event()
        if event.anchor or event.tag:
            raise yaml.MarkedYAMLError(problem="tag or alias", problem_mark=event.start_mark)
        return super().compose_node(parent, index)


def plain(value):
    """A whole number as int, so that it can count bars, any other as float."""
    return int(value) if value == int(value) else float(value)


class Page:
    """A YAML file the way its author sees it: words and line numbers. YAML itself would read 1e-2 as text, 012 as ten and the
    name `no` as False, and would silently keep the last of two equal keys. Problems are collected and reported together."""

    def __init__(self, name):
        self.name, self.lines, self.problems = name, {}, []

    def wrong(self, where, message, line=None):
        self.problems.append({"where": where[:60], "line": line or self.lines.get(where), "message": message})

    def finish(self):
        if self.problems:
            raise StrategyError(self.name, sorted(self.problems, key=lambda p: p["line"] or math.inf)[:MAX_PROBLEMS])

    def read(self, text):
        """The `key: value` lines of the file as YAML nodes, which are looked at but never turned into Python objects."""
        if not isinstance(text, str) or len(text) > MAX_FILE:
            self.wrong("", f"This must be text with at most {MAX_FILE:,} characters.")
            self.finish()
        text = re.sub(r"(?<=\S)[ \t]*\t|[\xa0\x85\u2028\u2029]", " ", text)   # web pages and tables have these instead of spaces
        try:
            node = yaml.compose(text, Loader=PlainLoader)
        except (yaml.YAMLError, RecursionError, ValueError) as e:             # ValueError: an impossible character code in quotes
            self.wrong("", *diagnose(text, e))
        else:
            if node is None or node.value == "":
                self.wrong("", "This file is empty.")
            elif not isinstance(node, yaml.MappingNode):
                glued = isinstance(node, yaml.ScalarNode) and GLUED.match(node.value)
                self.wrong("", NO_SPACE if glued else UNREADABLE, node.start_mark.line + 1)
        self.finish()
        return node

    def section(self, where, node, known=None):
        """{key: node} of the lines that belong to a key. `known` lists the keys it may have, None allows any."""
        if node is None or not node.value:
            return {}
        if isinstance(node, yaml.ScalarNode) and GLUED.match(node.value):
            return self.wrong(where, NO_SPACE, node.start_mark.line + 1) or {}
        if not isinstance(node, yaml.MappingNode):
            return self.wrong(where, "The values belong on lines of their own below this one, with two spaces in front.") or {}
        found = {}
        for key, value in node.value:
            word = " ".join(key.value.lower().split()) if isinstance(key, yaml.ScalarNode) else "?"
            spot, line = f"{where} {word}".strip(), key.start_mark.line + 1
            if spot in self.lines:
                self.wrong(spot, f"This is on line {self.lines[spot]} already. Keep one of the two.", line)
            elif known is None or word in known:
                self.lines[spot], found[word] = line, value
            elif isinstance(value, yaml.SequenceNode) and not where and word not in NICKNAMES:
                self.wrong(spot, "If this is a parameter, it belongs below params, with two spaces in front.", line)
            else:
                self.wrong(spot, f'I don\'t know "{word[:30]}". {suggest(word[:30], known, {} if where else NICKNAMES)}', line)
        return found

    def word(self, where, node):
        """The text behind a key as it was written, None if there is none or a list."""
        if isinstance(node, yaml.ScalarNode):
            return node.value.strip() or self.wrong(where, "This is empty.")
        return self.wrong(where, 'One value belongs here, not several. Conditions are joined with "and".')

    def within(self, where, value, low, high, hint="", whole=False, shown=None):
        """The value if it is a number within the limits, otherwise None."""
        if isinstance(value, Real) and low <= value <= high and (not whole or value == int(value)):
            return plain(value)
        kind = "whole number" if whole else "number"
        return self.wrong(where, f"This must be a {kind} from {low} to {high}, not {shown or repr(value)}. {hint}".strip())

    def number(self, where, node, low=-10**9, high=10**9, hint="", whole=False):
        """The number behind a key, None if there is none or it is not within the limits."""
        text = self.word(where, node)
        if text is None:
            return None
        if not NUMBER.fullmatch(text):
            share = text.removesuffix("%").strip()
            if "," in text:
                hint = "Use a point for decimals and nothing for thousands: 0.01 or 100000."
            elif NUMBER.fullmatch(share):
                hint = f"Write {text[:20]} as {float(share) / 100:g}."
            return self.wrong(where, f'"{text[:20]}" is not a number. {hint}'.strip())
        return self.within(where, float(text), low, high, hint, whole, text[:20])

    def values(self, where, node):
        """Every value of a parameter: [10, 30, 5] is 10, 15, 20, 25 and 30, and a number alone is that one value."""
        if isinstance(node, yaml.ScalarNode) and node.value.count(",") < 2:   # with more it is a range without brackets
            value = self.number(where, node)
            return None if value is None else [value]
        if not isinstance(node, yaml.SequenceNode) or len(node.value) != 3:
            return self.wrong(where, RANGE)
        given = [self.number(where, one) for one in node.value]
        if None in given:
            return None
        low, high, step = (Decimal(str(value)) for value in given)            # decimals count 0.1, 0.2, 0.3 without rounding
        if step <= 0 or low > high:
            return self.wrong(where, "A range goes up: [from, to, step], for example [10, 30, 5].")
        if step > high - low:
            return self.wrong(where, f"[{low}, {high}, {step}] means from {low} to {high}, step {step}: that is only one value. "
                                     "[10, 30, 10] would test 10, 20 and 30.")
        count = int((high - low) / step) + 1
        if count > MAX_SETS:
            return self.wrong(where, f"This range has more than {MAX_SETS} values. Use a larger step.")
        return [plain(low + i * step) for i in range(count)]

    def rule(self, where, node, kind, params, fixed=False):
        text = self.word(where, node)
        try:
            return None if text is None else parse(text, kind, params, fixed)
        except ExpressionError as e:
            return self.wrong(where, str(e))

    def step(self, where, node, params):
        """A number below manage as a rule. The two of exit_hours are the parts of one."""
        kind = manage.KNOWN[where.removeprefix("manage ")]["kind"]
        if kind != "hours":
            return self.rule(where, node, "number", params, fixed=kind != "distance")
        if not isinstance(node, yaml.SequenceNode) or len(node.value) != 2:
            return self.wrong(where, "Two hours belong here, [from, to], for example [21, 23].")
        parts = [self.rule(where, one, "number", params, fixed=True) for one in node.value]
        return None if None in parts else Node("number", "hours", tuple(parts), "")

    def defaults(self, given, params):
        """The value of every parameter for a single run: the one given, otherwise the middle one."""
        for word, value in given.items():
            if word not in params:
                self.wrong(f"defaults {word}", f'There is no "{word}" below params.')
            elif value is not None and params[word] and value not in params[word]:
                some = textwrap.shorten(", ".join(map(str, params[word])), 60, placeholder=" ...")
                self.wrong(f"defaults {word}", f"{value} is not among the values below params ({some}).")
        return {word: given.get(word, values[len(values) // 2]) for word, values in params.items() if values}

    def few_enough(self, params):
        count = math.prod(len(values) for values in params.values())
        if count > MAX_SETS:
            many = f"{min(count, 10**9):,}"
            self.wrong("params", f"These ranges make {many} combinations; the most is {MAX_SETS}. Use larger steps.")
        return count <= MAX_SETS


def diagnose(text, error):
    """(message, line) for a text that YAML cannot read. What it says itself is meant for programmers."""
    if isinstance(error, yaml.reader.ReaderError):
        line = text.count("\n", 0, error.position) + 1
        return "There is an invisible character on this line. Delete the line and type it again.", line
    if not isinstance(error, yaml.MarkedYAMLError):
        return UNREADABLE, None
    lines = [re.sub(r"(^|\s)#.*", "", line) for line in text.splitlines()]
    began = error.context_mark and not re.search("block|document", error.context)
    at = min((error.context_mark if began else error.problem_mark).line, len(lines) - 1)
    if re.search("alias|anchor|tag", f"{error.context} {error.problem}"):
        return "A value cannot begin with *, & or !. Write rules in quotes.", at + 1
    if lines[at].lstrip(" ").startswith("\t"):
        return "This line starts with a tab. Use two spaces instead.", at + 1
    if glued := [i for i in range(at + 1) if GLUED.match(lines[i])]:          # YAML only stumbles over it further down
        return NO_SPACE, glued[-1] + 1
    odd = [i for i in range(at + 1) if lines[i].count('"') % 2]
    if len(odd) % 2:
        return 'A quote " is missing on this line.', odd[-1] + 1
    if any(lines[at].count(a) != lines[at].count(b) for a, b in ("[]", "{}")):
        return "A bracket is missing on this line.", at + 1
    return UNREADABLE, at + 1


def load_yaml(text, name="Your strategy"):
    """The strategy in a YAML text. Raises StrategyError with everything that is wrong with it."""
    page = Page(str(name)[:80])
    keys = page.section("", page.read(text), KEYS)
    steps = page.section("manage", keys.pop("manage", None), manage.KNOWN)
    words = [key for key in steps if manage.KNOWN[key]["kind"] == "choice"]
    choices = {key: (page.word(f"manage {key}", steps.pop(key)) or "").lower() for key in words}
    keys |= {f"manage {key}": node for key, node in steps.items()}
    for key, message in [] if page.problems else unfinished(keys, choices):     # what seems to be missing may just be misspelled
        page.wrong(key, message)
    params, usable = {}, {}
    for word, node in page.section("params", keys.get("params")).items():
        params[word] = page.values(f"params {word}", node)
        if not re.fullmatch(r"[a-z_]\w{0,30}", word, re.ASCII):
            page.wrong(f"params {word}", "A name has letters, digits and _ only, for example ema_fast.")
        elif word in RESERVED:
            page.wrong(f"params {word}", f"{word} already has a meaning in rules. Use another name, for example my_{word}.")
        else:
            usable[word] = params[word] or [2]          # a stand-in, so that the rules can still be checked
    rules = {key: page.rule(key, keys[key], "condition" if key in RULES else "number", usable, fixed=key == "target_r")
             for key in (*RULES, "stop", "target", "target_r") if key in keys}
    rules |= {f"manage {key}": page.step(f"manage {key}", node, usable) for key, node in steps.items()}
    require = page.rule("require", keys["require"], "condition", usable, fixed=True) if "require" in keys else None
    kronos = kronos_settings(page, keys.get("kronos"), rules, usable)
    if None not in rules.values():
        unused(page, usable, rules)
    given = page.section("defaults", keys.get("defaults"))
    defaults = page.defaults({word: page.number(f"defaults {word}", node) for word, node in given.items()}, params)
    title, risk, timeframe, sets = Path(page.name).stem, Strategy.risk, None, []
    if "name" in keys:
        title = " ".join((page.word("name", keys["name"]) or "").split())[:80]
    if "risk_per_trade" in keys:
        risk = page.number("risk_per_trade", keys["risk_per_trade"], *RISK)
    if "timeframe" in keys:
        hint = "It is the minutes per bar, for example 30 or 240."
        timeframe = 60 * (page.number("timeframe", keys["timeframe"], 1, 1440, hint, whole=True) or 0)
    if all(params.values()) and page.few_enough(params):
        sets = allowed(page, params, defaults, require, rules.get("target_r"))
        if sets and None not in rules.values() and "" not in choices.values():
            check_plan(page, rules, choices, sets)
    page.finish()
    return RuleStrategy(name=title, file=page.name, text=text, lines=page.lines, rules=rules, choices=choices, params=params,
                        defaults=defaults, sets=sets, risk=risk, timeframe=timeframe, kronos=kronos)


def kronos_settings(page, node, rules, params):
    settings = KronosSettings()
    for word, value in page.section("kronos", node, ("history", "samples", "seed")).items():
        number = page.number(f"kronos {word}", value)
        try:
            settings = settings if number is None else replace(settings, **{word: number})
        except ValueError as e:
            page.wrong(f"kronos {word}", str(e))
    for key, rule in rules.items():
        try:
            for h in horizons([rule] if rule else [], params):
                settings.check(h)
        except ValueError as e:
            page.wrong(key, str(e))
    return settings


def unused(page, params, rules):
    """Notes the parameters no rule uses: the whole grid would test the same strategy again and again."""
    calls = [(n.args, i) for rule in rules.values() for n in walk(rule) if n.op == "call" for i in range(len(n.args) - 1)]
    for word in (word for word in params if word not in names(rules.values())):
        meant = next((f"Write {written(f, [*given[:i], word, *given[i + 1:]])} instead of {written(f, given)}"
                      for (f, *given), i in calls if f in word and not isinstance(given[i], str)
                      and min(params[word]) <= given[i] <= max(params[word])), "Use it in a rule")
        page.wrong(f"params {word}", f"No rule uses this. {meant}, or delete it.")


def allowed(page, params, defaults, require, target_r):
    """The parameter sets that pass `require`."""
    every = sets = combinations(params)
    column = lambda: {word: np.array([one[word] for one in sets], float) for word in params}
    if require:
        passes = Evaluator(None, column()).holds(require, True, np.ones(len(every), bool))[0]
        sets = [one for one, fine in zip(every, passes) if fine]
        if not sets:
            page.wrong("require", "None of the combinations below params passes this.")
        elif defaults in every and defaults not in sets:
            chosen = ", ".join(f"{word} {value}" for word, value in defaults.items())
            page.wrong("require", f"The defaults do not pass this: {chosen}. Choose others below defaults.")
    if target_r and not np.all(Evaluator(None, column()).number(target_r, None) > 0):
        page.wrong("target_r", "The target must be more than 0 times the stop, for example 2.")
    return sets


def check_plan(page, rules, choices, sets):
    """Notes what is wrong below manage with any of the parameter sets."""
    work = Evaluator(None, {word: np.array([one[word] for one in sets], float) for word in sets[0]})
    values = lambda rule: np.broadcast_to(work.number(rule, None), len(sets)).tolist()
    given = {key: [word] for key, word in choices.items()}
    for key, rule in rules.items():
        name = key.removeprefix("manage ")
        if name in manage.DISTANCES:
            given[name] = []
        elif name != key:
            given[name] = [*zip(*map(values, rule.args))] if rule.op == "hours" else values(rule)
    for name, message in manage.problems(given):
        page.wrong(f"manage {name}", message)


# ---------- files ----------

def fault(file, message, where="", line=None):
    return StrategyError(file, [{"where": where, "line": line, "message": message}])


def contents(path):
    try:
        return path.read_text("utf-8-sig")
    except (OSError, UnicodeDecodeError):
        raise fault(path.name, "This cannot be read. It must be a text file, saved as UTF-8.") from None


def python_error(path, error):
    """An error in a Python strategy, with the line of the strategy's own file that led to it."""
    lines = [frame.lineno for frame in traceback.extract_tb(error.__traceback__) if frame.filename == str(path)]
    line, says = lines[-1] if lines else None, error
    if isinstance(error, SyntaxError) and error.filename == str(path):
        line, says = error.lineno, error.msg
    return fault(path.name, f"{type(error).__name__}: {says}", line=line)


def load_python(path):
    """The strategy in a Python file. The file is run, so it must be one from the strategies folder."""
    page, text, space = Page(path.name), contents(path), {"__name__": path.stem, "__file__": str(path)}
    try:
        exec(compile(text, str(path), "exec"), space)   # an import may take an older compiled copy, and leaves one in the folder
        own = [c for c in space.values() if isinstance(c, type) and issubclass(c, Strategy) and c.__module__ == path.stem]
        if len(own) != 1:
            raise fault(path.name, "A strategy file has one class that begins with  class MyIdea(Strategy):  and this one has "
                                   f"{len(own)}.")
        if own[0].decide is Strategy.decide or own[0].signals is not Strategy.signals:
            raise fault(path.name, "Write decide(self, bars, params, kronos). It returns the Signals.")
        strategy = own[0]()
        strategy.path, strategy.file, strategy.text = path, path.name, text
        strategy.name = strategy.name or path.stem
        for word, values in strategy.params.items():
            if not np.iterable(values) or isinstance(values, str) or not len(values):
                raise fault(path.name, "This must be a list of values, for example [10, 20, 30].", f"params {word}")
        strategy.params = {word: sorted(set(values)) for word, values in strategy.params.items()}
        strategy.defaults = page.defaults(strategy.defaults, strategy.params)
        page.few_enough(strategy.params)
        page.within("risk", strategy.risk, *RISK)
        if strategy.timeframe is not None:
            page.within("timeframe", strategy.timeframe, 60, 86400, "It is the seconds per bar, for example 1800.", whole=True)
        for h in strategy.horizons():
            strategy.kronos.check(h)
        least = strategy.kronos.history - 1 if strategy.uses_kronos else 0
        page.within("warmup", strategy.warmup(), least, 10**6, "It is the number of bars before the first signal.", whole=True)
    except StrategyError:
        raise
    except (Exception, SystemExit) as e:
        raise python_error(path, e) from e
    page.finish()
    return strategy


def load_folder(path):
    """[{"file", "strategy" or "error"}] for every strategy file in the folder, by name, except those that begin with _ or ."""
    out = []
    for file in sorted(Path(path).glob("[!_.]*")):
        kind = file.suffix.lower()
        if kind in (".py", ".yaml", ".yml"):
            try:
                strategy = load_python(file) if kind == ".py" else load_yaml(contents(file), file.name)
                out.append({"file": file.name, "strategy": strategy})
            except StrategyError as e:
                out.append({"file": file.name, "error": str(e)})
    return out


def load_instruments(path):
    """{name: Costs}. Every cost has to be there, because one that was forgotten would silently be zero."""
    names = {"pip": "pip", "spread_pips": "spread", "slippage_pips": "slippage", "commission_per_lot": "commission", "lot": "lot",
             "funding_long_percent": "funding_long", "funding_short_percent": "funding_short"}
    page, out = Page(Path(path).name), {}
    for name, node in page.section("", page.read(contents(Path(path)))).items():
        before, given = len(page.problems), page.section(name, node, names)
        missing = [key for key in names if key not in given]
        if missing and len(page.problems) == before:    # otherwise it may just be misspelled
            page.wrong(name, f"Missing here: {', '.join(missing)}.")
        out[name.upper()] = {names[key]: page.number(f"{name} {key}", value, *COSTS[names[key]]) for key, value in given.items()}
    page.finish()
    return {name: Costs(**costs) for name, costs in out.items()}


# ---------- can it see the future? ----------

def check_lookahead(strategy, bars, params, kronos=None):
    """Raises if anything a strategy said about the past changes when only the future does. A peek at the next bar gives itself
    away at the last bar before the change alone, so the changes begin right after bars that signalled."""
    said = strategy.fresh().signals(bars, params, kronos)
    if spot := first_difference(said, strategy.fresh().signals(bars, params, kronos), len(bars)):
        raise strategy.error(spot[0], "This is different each time although the prices are the same. If it uses random numbers, "
                                      "start them from a fixed seed.")
    for end, jump in cuts(said):
        for change, other, answers in futures(bars, end, jump):
            then = strategy.fresh().signals(other, params, kronos and replay(kronos, len(bars), end, answers))
            if spot := first_difference(said, then, end):
                when = str(np.datetime64(int(bars.time[spot[1]]), "s"))[:16].replace("T", " ")
                given = ", ".join(f"{name} {value}" for name, value in params.items())
                raise strategy.error(spot[0], (
                    f"This looks into the future{given and f' with {given}'}. Its value at bar {spot[1]:,} ({when}) changes when "
                    f"{change} after bar {end - 1:,}. At the close of a bar only that bar and earlier ones are known. Look for "
                    "shift(-1), [i + 1], or a highest, average or rank of the whole file."))


def first_difference(a, b, end):
    """(name, bar) of the first of `end` bars where two runs disagree by more than rounding, None if they do not. What a plan says
    for all bars alike counts as said at the last of them."""
    plan = lambda signals: vars(signals.plan or manage.Plan()).items()
    a, b = (vars(signals) | {f"manage {name}": value for name, value in plan(signals)} for signals in (a, b))
    for name in (name for name in a if name != "plan"):
        if isinstance(a[name], np.ndarray) and isinstance(b[name], np.ndarray):
            same = np.isclose(a[name][:end], b[name][:end], rtol=1e-9, atol=0, equal_nan=True)
            if not same.all():
                return name, int(np.argmin(same))
        elif not np.array_equal(a[name], b[name]):
            return name, end - 1
    return None


def cuts(signals):
    """[(bars to keep, size of the first move after them)], up to the close of some bars that signalled. A peek may react to large
    moves only, or to small ones only, so each kind of signal is tried with every size."""
    rng, fired = np.random.default_rng(0), [np.flatnonzero(getattr(signals, name)[:-1]) for name in RULES.values()]
    return [(int(i) + 1, jump) for bars in fired for i, jump in zip(itertools.cycle(rng.permutation(bars)), JUMPS)]


def futures(bars, end, jump):
    """(what changes, bars with another future, what Kronos says in it) after the first `end` bars."""
    yield "the bars are taken away", bars.cut(end), {}
    later = 3 * 86400 + bars.step * np.arange(len(bars) - end)            # closed for three days, then open day and night
    clock = {name: np.append(values[:end], values[end - 1] + later) for name, values in (("time", bars.time), ("utc", bars.utc))}
    for word, side in (("up", 1), ("down", -1)):
        prices, busy = np.ones(len(bars)), np.ones(len(bars))
        prices[end:] += side * np.linspace(jump, .5, len(bars) - end)
        busy[end:] = 5. ** side
        moved = {name: getattr(bars, name) * prices for name in ("open", "high", "low", "close")}
        other = replace(bars, **moved, volume=bars.volume * busy, spread=bars.spread * busy)
        answers = {"ret": .01 * side, "prob_up": (side + 1) / 2, "width": .025 + .025 * side}
        yield f"prices go {word}", other, answers
        yield f"the market trades at other hours and prices go {word}", replace(other, **clock), answers


def replay(kronos, n, end, answers):
    """Kronos for a changed future: true answers about the first `end` of the `n` bars it knows, invented ones after that."""
    def reader(name):
        def answer(h, where):
            known = np.zeros(n, bool)
            known[:end] = where[:end]
            out = np.where(where, answers.get(name, np.nan), np.nan)
            out[:end] = getattr(kronos, name)(h, known)[:end]
            return out
        return answer
    return SimpleNamespace(**{name: reader(name) for name in KRONOS.values()})
