"""The building blocks of the generator: pairs of rules, how a candidate is put together from them, and what is built in.

A block is a rule for buying and its mirror image for selling, with ranges for its numbers. A candidate is one entry, some
filters, a stop and a target, written as the YAML text of a strategy. So whatever is found can be read, changed and tested like
any other.
"""
import json, re
from typing import NamedTuple

import numpy as np

from terminal.strategy import load_yaml

ROLES, SIDES, MOST_FILTERS = ("entry", "filter"), ("both", "long", "short"), 3
MULTIPLES = {"stops": (0.25, 20), "targets": (0.25, 20)}        # allowed ranges: the stop in ATRs, the target in stops
STEP = 0.25                                             # between two stops or targets that are tried
KEYS = "entry", "filters", "max_filters", "stops", "targets", "sides", "manage"


class Block(NamedTuple):
    name: str
    group: str
    role: str
    says: str
    long: str
    short: str
    numbers: dict                                       # {name: (lowest, highest, step)}; every name belongs to one block only


def pair(name, group, role, says, long, short=None, **numbers):
    """A block; without `short` the same rule holds for both sides."""
    return Block(name, group, role, says, long, short or long, numbers)


BLOCKS = [
    pair("Averages cross", "trend", "entry", "A fast average of the close crosses a slow one.",
         "ema(fast) crosses_above ema(slow)", "ema(fast) crosses_below ema(slow)", fast=(5, 25, 5), slow=(30, 120, 10)),
    pair("Price crosses average", "trend", "entry", "The close crosses its average.",
         "close crosses_above sma(average)", "close crosses_below sma(average)", average=(20, 200, 20)),
    pair("Pullback", "trend", "entry", "In a trend the close comes back across a short average.",
         "close crosses_above ema(short_line) and ema(short_line) > ema(long_line)",
         "close crosses_below ema(short_line) and ema(short_line) < ema(long_line)",
         short_line=(5, 25, 5), long_line=(50, 200, 25)),
    pair("MACD crosses signal", "trend", "entry", "MACD crosses its signal line.",
         "macd(macd_fast, macd_slow) crosses_above macd_signal(macd_fast, macd_slow, 9)",
         "macd(macd_fast, macd_slow) crosses_below macd_signal(macd_fast, macd_slow, 9)",
         macd_fast=(8, 16, 4), macd_slow=(20, 40, 5)),
    pair("Direction changes", "trend", "entry", "Movement to one side becomes stronger than to the other (DI lines cross).",
         "plus_di(di_bars) crosses_above minus_di(di_bars)", "plus_di(di_bars) crosses_below minus_di(di_bars)",
         di_bars=(8, 32, 4)),
    pair("TRIX turns", "trend", "entry", "A close smoothed three times starts to move the other way.",
         "trix(trix_bars) crosses_above 0", "trix(trix_bars) crosses_below 0", trix_bars=(6, 30, 4)),
    pair("Alligator wakes", "trend", "entry", "The fastest line of the Alligator crosses the middle one.",
         "alligator_lips crosses_above alligator_teeth", "alligator_lips crosses_below alligator_teeth"),

    pair("RSI crosses the middle", "momentum", "entry", "RSI crosses 50.",
         "rsi(rsi_bars) crosses_above 50", "rsi(rsi_bars) crosses_below 50", rsi_bars=(6, 30, 4)),
    pair("Momentum turns", "momentum", "entry", "The move over some bars changes its sign.",
         "momentum(move_bars) crosses_above 0", "momentum(move_bars) crosses_below 0", move_bars=(5, 50, 5)),
    pair("Stochastic crosses signal", "momentum", "entry", "Stochastic crosses its signal line.",
         "stochastic(stoch_bars, 3) crosses_above stochastic_signal(stoch_bars, 3, 3)",
         "stochastic(stoch_bars, 3) crosses_below stochastic_signal(stoch_bars, 3, 3)", stoch_bars=(8, 32, 4)),
    pair("Awesome turns", "momentum", "entry", "The Awesome Oscillator changes its sign.",
         "awesome crosses_above 0", "awesome crosses_below 0"),
    pair("CCI leaves its range", "momentum", "entry", "CCI moves beyond its usual distance from the average.",
         "cci(cci_bars) crosses_above cci_level", "cci(cci_bars) crosses_below -cci_level",
         cci_bars=(10, 50, 10), cci_level=(50, 200, 50)),

    pair("New high or low", "breakout", "entry", "The close goes beyond every price of the bars before.",
         "close > highest(range_bars)", "close < lowest(range_bars)", range_bars=(10, 100, 10)),
    pair("Bollinger breakout", "breakout", "entry", "The close leaves the Bollinger bands.",
         "close crosses_above sma(bb_bars) + bb_width * stdev(bb_bars)",
         "close crosses_below sma(bb_bars) - bb_width * stdev(bb_bars)", bb_bars=(10, 60, 10), bb_width=(1, 3, 0.5)),
    pair("Keltner breakout", "breakout", "entry", "The close leaves a band of average ranges around its average.",
         "close crosses_above ema(kelt_bars) + kelt_width * atr(kelt_bars)",
         "close crosses_below ema(kelt_bars) - kelt_width * atr(kelt_bars)", kelt_bars=(10, 60, 10), kelt_width=(1, 3, 0.5)),
    pair("Fractal breakout", "breakout", "entry", "The close crosses the last fractal.",
         "close crosses_above fractal_high", "close crosses_below fractal_low"),

    pair("RSI returns", "reversal", "entry", "RSI comes back from an extreme.",
         "rsi(rsi_back) crosses_above rsi_edge", "rsi(rsi_back) crosses_below 100 - rsi_edge",
         rsi_back=(4, 20, 4), rsi_edge=(15, 35, 5)),
    pair("Stochastic returns", "reversal", "entry", "Stochastic comes back from an extreme.",
         "stochastic(stoch_back, 3) crosses_above stoch_edge", "stochastic(stoch_back, 3) crosses_below 100 - stoch_edge",
         stoch_back=(8, 32, 4), stoch_edge=(10, 30, 5)),
    pair("Bollinger return", "reversal", "entry", "The close comes back into the Bollinger bands.",
         "close crosses_above sma(back_bars) - back_width * stdev(back_bars)",
         "close crosses_below sma(back_bars) + back_width * stdev(back_bars)", back_bars=(10, 60, 10), back_width=(1.5, 3, 0.5)),
    pair("DeMarker returns", "reversal", "entry", "DeMarker comes back from an extreme.",
         "demarker(dem_bars) crosses_above dem_edge", "demarker(dem_bars) crosses_below 1 - dem_edge",
         dem_bars=(8, 32, 4), dem_edge=(0.1, 0.35, 0.05)),

    pair("Large bar", "volatility", "entry", "One bar moves much further than usual, and the trade follows it.",
         "close - open > bar_size * atr(14)", "open - close > bar_size * atr(14)", bar_size=(1, 3, 0.5)),
    pair("Narrow bar", "volatility", "entry", "The narrowest of the last bars, taken in its direction.",
         "narrow_range(narrow_bars) and close > open", "narrow_range(narrow_bars) and close < open", narrow_bars=(4, 20, 4)),
    pair("Force turns", "volume", "entry", "Elder's force index changes its sign.",
         "force(force_bars) crosses_above 0", "force(force_bars) crosses_below 0", force_bars=(5, 50, 5)),
    pair("Volume turns", "volume", "entry", "The volume of rising closes overtakes that of falling ones, or the other way round.",
         "obv(obv_bars) crosses_above 0", "obv(obv_bars) crosses_below 0", obv_bars=(10, 100, 10)),
    pair("Fixed hour", "time", "entry", "At one hour of the day, to the side of an average on which the price is.",
         "hour == at_hour and close > sma(hour_line)", "hour == at_hour and close < sma(hour_line)",
         at_hour=(0, 23, 1), hour_line=(20, 200, 20)),
    pair("Pin bar", "shapes", "entry", "The price went far to one side and came back within the bar.",
         "pin_bar_up", "pin_bar_down"),
    pair("Inside bar", "shapes", "entry", "A bar inside the one before, taken in its direction.",
         "inside_bar and close > open", "inside_bar and close < open"),
    pair("Outside bar", "shapes", "entry", "A bar beyond both ends of the one before, taken in its direction.",
         "high > prev_high and low < prev_low and close > prev_high",
         "high > prev_high and low < prev_low and close < prev_low"),

    pair("Side of a long average", "trend", "filter", "Only on the side of a long average on which the price is.",
         "close > sma(trend_line)", "close < sma(trend_line)", trend_line=(50, 400, 50)),
    pair("Strong trend", "trend", "filter", "Only while ADX shows a trend.", "adx(14) > adx_least", adx_least=(15, 35, 5)),
    pair("No trend", "trend", "filter", "Only while ADX shows none.", "adx(14) < adx_most", adx_most=(15, 30, 5)),
    pair("RSI agrees", "momentum", "filter", "Only while RSI is on the side of the trade.",
         "rsi(rsi_side) > 50", "rsi(rsi_side) < 50", rsi_side=(10, 50, 10)),
    pair("Not stretched", "momentum", "filter", "Not when RSI is already far on the side of the trade.",
         "rsi(14) < rsi_most", "rsi(14) > 100 - rsi_most", rsi_most=(55, 75, 5)),
    pair("Awesome agrees", "momentum", "filter", "Only while the Awesome Oscillator is on the side of the trade.",
         "awesome > 0", "awesome < 0"),
    pair("Half of the range", "breakout", "filter", "Only in the half of the last range that lies towards the trade.",
         "close > (highest(half_bars) + lowest(half_bars)) / 2", "close < (highest(half_bars) + lowest(half_bars)) / 2",
         half_bars=(20, 200, 20)),
    pair("Away from the average", "reversal", "filter", "Only while the price is on the far side of an average.",
         "close < sma(far_line)", "close > sma(far_line)", far_line=(20, 200, 20)),
    pair("Lively", "volatility", "filter", "Only while bars are larger than usual.",
         "atr(14) > lively * atr(100)", lively=(0.8, 1.4, 0.1)),
    pair("Quiet", "volatility", "filter", "Only while bars are smaller than usual.",
         "atr(14) < quiet * atr(100)", quiet=(0.7, 1.2, 0.1)),
    pair("Busy bar", "volume", "filter", "Only on a bar with more volume than usual.",
         "volume > busy * average_volume(50)", busy=(0.8, 2, 0.2)),
    pair("Volume agrees", "volume", "filter", "Only while volume went to closes near the end of the bars towards the trade.",
         "accumulation(flow_bars) > 0", "accumulation(flow_bars) < 0", flow_bars=(10, 100, 10)),
    pair("Part of the day", "time", "filter", "Only between two hours of the file's clock.",
         "hour >= from_hour and hour < to_hour", from_hour=(0, 12, 1), to_hour=(14, 24, 1)),
    pair("Not on Friday", "time", "filter", "No entry on a Friday or at the weekend.", "weekday < 5"),
    pair("Bar agrees", "shapes", "filter", "Only on a bar that closed towards the trade.", "close > open", "close < open"),
]
KNOWN = {role: {b.name: b for b in BLOCKS if b.role == role} for role in ROLES}


def _names(role, *groups):
    return [b.name for b in BLOCKS if b.role == role and (not groups or b.group in groups)]


def _built_in(name, says, entry, filters, max_filters, stops, targets, manage=None):
    span = lambda low, high: {"low": low, "high": high}
    return {"name": name, "says": says, "template": {
        "entry": entry, "filters": filters, "max_filters": max_filters, "stops": span(*stops), "targets": span(*targets),
        "sides": "both", "manage": manage or {}}}


TEMPLATES = [
    _built_in("Simple", "Any entry with at most one filter.", _names("entry"), _names("filter"), 1, (1, 3), (1, 3)),
    _built_in("Careful", "Any entry with up to two filters. The stop goes to the entry once a trade is 1 R ahead, and no trade "
              "stays open for more than 96 bars.", _names("entry"), _names("filter"), 2, (1.5, 3), (1.5, 3),
              {"break_even": 1, "max_bars": 96}),
    _built_in("Trend", "Goes with a move, lets it run and moves the stop behind it.",
              _names("entry", "trend", "momentum", "breakout"), _names("filter", "trend", "volatility", "volume", "time"),
              2, (1.5, 4), (3, 8), {"trail": "atr(14) * 4"}),
    _built_in("Reversal", "Goes against a move that went far, with a near target.", _names("entry", "reversal", "shapes"),
              ["No trend", "Not stretched", "Away from the average", "Quiet", "Part of the day", "Not on Friday"], 2,
              (1, 3), (0.5, 1.5)),
]
SENSIBLE = {"trades": {"least": 100}, "profit_factor": {"least": 1.05}, "max_drawdown": {"most": 0.3}}
EARNS = {"check": {"total_r": {"least": 0}}}


def _design(name, says, given, stages, template=None):
    search = template and {"search": {"template": next(t["template"] for t in TEMPLATES if t["name"] == template), "minutes": 5,
                                      "tries": 5000, "keep": 50, "seed": 0, "criteria": {"train": SENSIBLE, "check": {}}}}
    return {"name": name, "says": says, "input": given, **(search or {}), "stages": stages, "keep": 10, "rank": "sharpe"}


DESIGNS = [
    _design("First look", "Searches, and keeps what also made money on the newer prices.", "search",
            [{"kind": "validate", "criteria": EARNS}], "Simple"),
    _design("Thorough", "Searches, then asks for unseen windows and for small changes of the market.", "search",
            [{"kind": "validate", "criteria": EARNS}, {"kind": "walk", "least": 0},
             {"kind": "noise", "changes": {"prices": True, "spread": True, "params": True}, "times": 50, "least": 0.8}],
            "Careful"),
    _design("Go over the collection", "Tunes what is already collected and tests it again.", "collection",
            [{"kind": "tune"}, {"kind": "walk", "least": 0},
             {"kind": "noise", "changes": {"spread": True, "slippage": True, "skip_entries": True}, "times": 50, "least": 0.8}]),
]


def listed():
    """The blocks as the page shows them."""
    return [{name: getattr(b, name) for name in ("name", "group", "says", "role", "long", "short")} for b in BLOCKS]


# ---------- templates ----------

def checked(given):
    """The template of a request with nothing left out. Raises ValueError if it makes no strategy."""
    if not isinstance(given, dict) or not set(given) <= set(KEYS):
        raise ValueError(f"A template has these parts: {', '.join(KEYS)}.")
    out = {"entry": _chosen(given.get("entry"), "entry"), "filters": _chosen(given.get("filters") or [], "filter"),
           "max_filters": given.get("max_filters", 0), "sides": given.get("sides", "both"), "manage": given.get("manage") or {}}
    if not out["entry"]:
        raise ValueError("Choose at least one entry block.")
    if isinstance(out["max_filters"], bool) or out["max_filters"] not in range(MOST_FILTERS + 1):
        raise ValueError(f"max_filters must be a whole number from 0 to {MOST_FILTERS}.")
    if out["sides"] not in SIDES:
        raise ValueError(f"sides must be one of {', '.join(SIDES)}.")
    if not isinstance(out["manage"], dict):
        raise ValueError("manage must hold names and values.")
    for name, (least, most) in MULTIPLES.items():
        span = given.get(name)
        ends = [span.get(end) for end in ("low", "high")] if isinstance(span, dict) else [None]
        if (any(isinstance(x, bool) or not isinstance(x, int | float) for x in ends) or not least <= ends[0] <= ends[1] <= most):
            raise ValueError(f"{name} needs a low and a high number from {least} to {most}, for example 1 and 3.")
        out[name] = dict(zip(("low", "high"), ends))
    load_yaml(candidate(np.random.default_rng(0), out), "The template")         # what is below manage is checked by reading it
    return out


def _chosen(names, role):
    if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
        raise ValueError(f"The {role} blocks must be a list of names.")
    if unknown := [name for name in names if name not in KNOWN[role]]:
        raise ValueError(f'There is no {role} block "{unknown[0][:40]}".')
    return [name for name in KNOWN[role] if name in names]


# ---------- candidates ----------

def candidate(rng, template):
    """The text of a random strategy from a checked template. The entry's numbers get their neighbours as a range, so a backtest
    can choose among them; all others are single values. The same choices always make the same text."""
    entry, filters = KNOWN["entry"][template["entry"][rng.integers(len(template["entry"]))]], template["filters"]
    count = int(rng.integers(min(template["max_filters"], len(filters)) + 1))
    chosen = [entry, *(KNOWN["filter"][filters[i]] for i in sorted(rng.permutation(len(filters))[:count]))]
    params, defaults = {}, {}
    for block in chosen:
        for name, (low, high, step) in block.numbers.items():
            value = _pick(rng, low, high, step)
            params[name] = defaults[name] = value
            if block is entry:
                params[name] = [_round(max(low, value - step)), _round(min(high, value + step)), step]
    for name, key in (("stop_size", "stops"), ("target_size", "targets")):
        params[name] = _pick(rng, *template[key].values(), STEP)
    label = lambda block: " ".join([block.name, "/".join(str(defaults[name]) for name in block.numbers)]).strip()
    title = label(entry) + (", " + " + ".join(label(block) for block in chosen[1:]) if count else "")
    lines = [f"name: {json.dumps(title[:80])}"]
    for side in ("long", "short"):
        if template["sides"] in ("both", side):
            lines.append(f'entry_{side}: "{" and ".join(getattr(block, side) for block in chosen)}"')
    lines += ['stop: "atr(14) * stop_size"', "target_r: target_size"]
    if template["manage"]:
        lines += ["manage:", *(f"  {json.dumps(key)}: {json.dumps(value)}" for key, value in template["manage"].items())]
    lines += ["params:", *(f"  {name}: {value}" for name, value in params.items())]
    if entry.numbers:
        lines += ["defaults:", *(f"  {name}: {defaults[name]}" for name in entry.numbers)]
    return "\n".join(lines) + "\n"


def _pick(rng, low, high, step):
    return _round(low + step * int(rng.integers(int((high - low) / step + 1e-9) + 1)))


def _round(value):
    """Without the noise of sums of decimals, and whole numbers without a point."""
    value = round(value, 6)
    return int(value) if value == int(value) else value


def with_defaults(text, params):
    """The text of a strategy with these values as its defaults."""
    lines, out, inside = text.splitlines(), [], False
    for line in lines:
        if re.match(r"defaults\s*:", line, re.IGNORECASE):
            inside = True
        elif line.strip() and not line[0].isspace():
            inside = False
        if not inside:
            out.append(line)
    new = "\n".join([*out, "defaults:", *(f"  {name}: {value}" for name, value in params.items())]) + "\n"
    if load_yaml(new).defaults != params:
        raise ValueError("The defaults of this strategy could not be replaced.")
    return new
