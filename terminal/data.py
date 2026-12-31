"""Price bars: the arrays every other module works on, how a price file becomes bars, and the New York trading calendar.

A bar has two clocks. `time` is what the file prints: the chart shows it and Kronos reads it. `utc` is the true moment, which
trading days, sessions and overnight funding need. Files rarely say which clock they are on, so `load` works it out from the hours
at which their weeks end and start, and asks when that is not enough.
"""
import hashlib, math, re, time
from dataclasses import dataclass, replace
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

FIELDS = ("time", "utc", "open", "high", "low", "close", "volume", "spread")
PRICES = ["open", "high", "low", "close"]
HOUR, DAY, WEEK = 3600, 86400, 7 * 86400
NEW_YORK, TRADING = "America/New_York", "New York +7h"      # on the second one a trading day is a calendar day, Monday to Friday
OFFERED = ["UTC", "UTC+1", "UTC+2", "UTC+3", "Europe/London", "Europe/Berlin", "Europe/Helsinki", "New York +6h", TRADING,
           NEW_YORK, "America/Chicago", "Australia/Sydney"]  # clocks price files are often on; every fixed one is tried as well
SESSIONS = ("Rollover", "Asia", "London", "Overlap", "New York")
VOLATILITY, TREND = ("Low", "Normal", "High"), ("Range", "Trend")
WEEKDAYS = "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"
MONTH, YEAR = 20, 260                                       # trading days
HOLIDAYS = [1224, 1225, 1226, 1231, 101, 102]               # month and day; the market is closed, or open for part of the day
MIN_BARS = 64                                               # the least the live forecaster takes


@dataclass(frozen=True)
class Bars:
    """Equal-length arrays, oldest bar first."""
    time: np.ndarray                    # bar open in seconds on the file's own clock: what the chart shows and Kronos reads
    utc: np.ndarray                     # the same moment in true UTC, for sessions and overnight funding
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    volume: np.ndarray
    spread: np.ndarray                  # in price units, NaN where the file has none
    step: int                           # seconds per bar
    symbol: str = ""

    def __post_init__(self):
        for name in FIELDS:                             # read-only: a strategy must not change the prices it is traded on
            values = getattr(self, name).view()
            values.flags.writeable = False
            object.__setattr__(self, name, values)

    def __len__(self):
        return len(self.time)

    def part(self, start, end):
        return replace(self, **{name: getattr(self, name)[start:end] for name in FIELDS})

    def cut(self, end):
        """The first `end` bars: what was known when bar `end - 1` closed."""
        return self.part(0, end)


@dataclass(frozen=True)
class Dataset:
    """A price file that passed the checks."""
    id: str                             # hash of the bars: the same bars have the same id, whatever the file was called
    name: str
    symbol: str
    clock: str
    bars: Bars
    quality: list                       # what the checks found: {check, severity, count, message, examples}


class DataError(ValueError):
    """A file that cannot be used, or one question about it: `field` is what to ask for and `choices` what fits."""

    def __init__(self, message, field=None, choices=None):
        super().__init__(message)
        self.field, self.choices, self.quality = field, choices, []


# ---------- clocks and the trading calendar ----------

def _clock(name):
    """(time zone, seconds ahead of it) of 'UTC', 'UTC+5:30', 'New York +7h' or a zone such as 'Europe/Berlin'."""
    match = re.fullmatch(r"(UTC|New York )([+-])(1[0-4]|[0-9])(?::([0-5][0-9])|h)?", name)
    if not match:
        ZoneInfo(name)                  # raises unless it is a zone: pandas also takes names that mean this computer's own clock
        return name, 0
    zone, sign, hours, minutes = match.groups()
    return "UTC" if zone == "UTC" else NEW_YORK, int(sign + "1") * (int(hours) * HOUR + int(minutes or 0) * 60)


def _printed(utc, clock):
    """What a file on this clock prints at these UTC seconds, in seconds as well."""
    zone, ahead = _clock(clock)
    return pd.DatetimeIndex(np.asarray(utc).astype("datetime64[s]"), tz="UTC").tz_convert(zone).tz_localize(None).asi8 + ahead


def _utc(printed, clock):
    """The other way round. The hour that comes twice in autumn is taken as its first pass; currencies do not trade then."""
    zone, ahead = _clock(clock)
    local = pd.DatetimeIndex((np.asarray(printed) - ahead).astype("datetime64[s]"))
    return local.tz_localize(zone, ambiguous=np.ones(len(local), bool), nonexistent="shift_forward").tz_convert("UTC").asi8


def trading_days(utc):
    """The trading day of each moment, in days since 1970-01-01. It runs from 17:00 to 17:00 New York, dated by its end."""
    return _printed(utc, TRADING) // DAY


def is_open(utc):
    """Whether currencies trade: from Sunday 17:00 to Friday 17:00 New York, which is trading days Monday to Friday."""
    return (trading_days(utc) + 3) % 7 < 5


def sessions(utc):
    """Index into SESSIONS. The borders are worked out for every day, because each city changes its clocks on another date."""
    days = np.unique(trading_days(utc))
    borders = [_utc(days * DAY + hour * HOUR, clock) for clock, hour in
               ((TRADING, 0), ("Asia/Tokyo", 9), ("Europe/London", 8), (NEW_YORK, 8), ("Europe/London", 17))]
    return (np.searchsorted(np.column_stack(borders).ravel(), utc, side="right") - 1) % len(SESSIONS)


def regimes(bars):
    """The kind of market at each bar, from the trading days that were over before it: the last 20 against the year before.
    Volatility is the realised one, ranked in thirds. Trend is the 20-day move as a share of the way the price went to get
    there, above or below its median. -1 as long as there is no full year to compare with."""
    days = trading_days(bars.utc)
    first = np.flatnonzero(np.diff(days, prepend=days[:1] - 1))
    lengths = np.diff(np.r_[first, len(days)])
    returns = np.diff(np.log(bars.close), prepend=np.nan)
    close = pd.Series(bars.close[first + lengths - 1])
    realised = pd.Series(np.add.reduceat(returns ** 2, first)).rolling(MONTH).sum()
    straight = close.diff(MONTH).abs() / close.diff().abs().rolling(MONTH).sum()
    middle = straight.rolling(YEAR).median()
    found = {"volatility": np.ceil(realised.rolling(YEAR).rank(pct=True) * 3) - 1,
             "trend": (straight > middle).astype(float).where(middle.notna())}
    return {name: np.repeat(np.r_[-1, value.fillna(-1).to_numpy(int)[:-1]], lengths) for name, value in found.items()}


def future_times(times, steps, step_s):
    """Next `steps` timestamps (seconds). Weekday and time slots without a bar in the last four weeks (weekends) are skipped.
    Older bars do not count: over a year summer and winter time open the market at different hours."""
    slot = lambda t: t % WEEK // 60
    recent = [t for t in times if t > times[-1] - 4 * WEEK]
    seen = {slot(t) for t in recent}
    skip_closed = recent[-1] - recent[0] >= 8 * DAY       # need over a week of history to know when the market is closed
    out, t = [], int(times[-1])
    for _ in range(steps * 20 + WEEK // step_s):          # at least a week, so a short forecast can cross a weekend
        t += step_s
        if not skip_closed or slot(t) in seen:
            out.append(t)
            if len(out) == steps:
                return out
    raise ValueError("The next bar times cannot be worked out: the last four weeks of the file have too few bars at regular "
                     "times. Load a file without holes.")


def resample(bars, step):
    """Longer bars, lined up with midnight on the file's clock. Only a day is a trading day under its own date, or every week
    would start with a Sunday of an hour or two. `utc` is when the first price in a bar was made. The last bar is dropped as
    long as the market has time left to change it."""
    if step == bars.step:
        return bars
    if step < bars.step or step % bars.step or DAY % step:
        raise ValueError(f"{_length(bars.step)} bars cannot be joined to {_length(step)} bars. Choose a multiple of "
                         f"{_length(bars.step)} that divides a day evenly.")
    label = lambda times, utc: trading_days(utc) * DAY if step == DAY else times // step * step
    table = pd.DataFrame({name: getattr(bars, name) for name in FIELDS}).groupby(label(bars.time, bars.utc)).agg(
        {"utc": "first", "open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum", "spread": "mean"})
    longer = Bars(table.index.to_numpy(), *(table[name].to_numpy() for name in FIELDS[1:]), step, bars.symbol)
    ahead = np.arange(bars.step, step, bars.step)
    times, utc = bars.time[-1:] + ahead, bars.utc[-1:] + ahead
    return longer.cut(-1) if ((label(times, utc) == longer.time[-1:]) & is_open(utc)).any() else longer


# ---------- reading a price file ----------

def load(columns, name, symbol, clock=None, spread_unit=None, written=None):
    """Checked bars from the columns of a price file. Raises DataError when it cannot be used or a question has to be asked.
    `written` is when the file was saved, in UTC seconds (default: now): a bar that had not ended by then is left out."""
    quality = []
    try:
        if not symbol:
            raise DataError("Which instrument is this? Its costs depend on it.", "symbol")
        table, step = _one_timeframe(_read(columns, quality), quality)
        table = _without_fillers(_possible_prices(table, quality), step, quality)
        clock, utc = _on_clock(table["time"].to_numpy(), step, clock, quality)
        table, utc = _ended(table, utc, step, time.time() if written is None else written, quality)
        early = ~is_open(utc) & is_open(utc + step - 1)                 # a long bar has its first price when the market opens
        utc[early] = _utc(trading_days(utc[early] + step - 1) * DAY, TRADING)
        times, (point, pip) = table["time"].to_numpy(), _point_and_pip(table["close"])
        _check_closed(times, utc, step, quality)
        _check_gaps(times, step, clock, quality)
        _check_wicks(table, utc, step, point, quality)
        volume = _volume(table["volume"], times, step, quality)
        spread = _spread(table, point, pip, spread_unit, quality)
    except DataError as e:
        e.quality = quality                                             # what was found so far belongs to the answer
        raise
    bars = Bars(times, utc, *(table[field].to_numpy() for field in PRICES), volume, spread, step, symbol)
    return Dataset(_id(bars), name, symbol, clock, bars, quality)


def _id(bars):
    digest = hashlib.sha256(f"{bars.symbol} {bars.step} ".encode() + b"".join(getattr(bars, f).tobytes() for f in FIELDS))
    return digest.hexdigest()[:16]


def _add(quality, check, severity, count, message, times=()):
    """Notes what a check found. Something that makes the file unusable ends the reading."""
    quality.append({"check": check, "severity": severity, "count": int(count), "message": message,
                    "examples": [int(t) for t in times[:5]]})
    if severity == "reject":
        raise DataError(message)


def _enough(table):
    if len(table) < MIN_BARS:
        raise DataError(f"Only {_bars(len(table))} of this file can be used, and {MIN_BARS} are needed.")


def _many(count, total, share=0.001):
    """More than a file may have wrong. Up to five are always repaired, so one bad row does not cost a short file."""
    return count > max(5, share * total)


def _few(step):
    """Bars in a row that may be missing or stand still: up to four, or two hours of shorter bars."""
    return max(4, 2 * HOUR // step)


def _bars(count, word="bar"):
    return f"{count:,} {word}{'' if count == 1 else 's'}"


def _length(step):
    size, unit = next(pair for pair in ((DAY, "day"), (HOUR, "hour"), (60, "minute"), (1, "second")) if step % pair[0] == 0)
    return f"{step // size}-{unit}"


def _when(t):
    return time.strftime("%Y-%m-%d %H:%M", time.gmtime(int(t)))


def _read(columns, quality):
    """The readable rows, oldest first, every time once."""
    given = columns if isinstance(columns, dict) else {}
    names = ["time", *PRICES, "volume"] + (["spread"] if given.get("spread") is not None else [])
    for name in names:
        if not isinstance(given.get(name), list | np.ndarray):
            raise DataError(f"There is no column for {name}. Choose the one that holds it.", name)
    if len({len(given[name]) for name in names}) > 1:
        raise DataError("The columns are not equally long. Load the file again.")
    try:
        numbers = {name: pd.to_numeric(pd.Series(given[name], dtype=object), errors="coerce") for name in names}
        table = pd.DataFrame(numbers, dtype=float)
    except OverflowError:
        raise DataError("The file has a number with more than 300 digits. Check that every field got the right column.") from None

    dated = table["time"].between(1, 4.1e9)                             # 1970 to 2099
    good = dated & np.isfinite(table[PRICES]).all(axis=1)
    lost, total = int((~good).sum()), len(table)
    if lost:
        near = table["time"].where(dated).ffill()[~good].dropna().to_numpy()               # its own time or the one before
        if _many(lost, total, 0.005):
            _add(quality, "unreadable", "reject", lost, f"{lost:,} of {total:,} rows have no readable time or price. "
                 "Check that every field got the right column.", near)
        _add(quality, "unreadable", "warn", lost, f"Left out: {_bars(lost, 'row')} without a readable time or price.", near)
    table = table[good].astype({"time": np.int64})

    times = table["time"].to_numpy()
    back = np.diff(times) < 0
    if back.sum() > 0.99 * len(back):
        _add(quality, "order", "note", len(table), "The file starts with the newest bar. It was turned round.")
    elif back.any():
        _add(quality, "order", "note", back.sum(), f"{_bars(back.sum())} came after a later one. The file was sorted by time.",
             times[1:][back])
    table = table.sort_values(["time", "volume", *PRICES, *names[6:]], na_position="first", ignore_index=True)

    times, again = table["time"].to_numpy(), table["time"].duplicated(keep="last").to_numpy()
    if again.any():                                                     # of several versions the one with the most ticks is last
        other = again & ~table.duplicated(keep="last").to_numpy()
        held, differ = f"The file held {_bars(again.sum())} more than once", f"{other.sum():,} of them with different values"
        if _many(other.sum(), len(table)):
            _add(quality, "duplicates", "reject", other.sum(), f"{held}, {differ}. It seems to mix two sources: export it from "
                 "one.", times[other])
        if other.any():
            _add(quality, "duplicates", "warn", again.sum(), f"{held}, {differ}. One version of each was kept, if "
                 "possible the one with more ticks.", times[other])
        else:
            _add(quality, "duplicates", "note", again.sum(), f"{held}, always with the same values. Each counts once.",
                 times[again])
    return table[~again]


def _one_timeframe(table, quality):
    """The rows on the grid most bars are on, and the seconds from one bar to the next. One bar at another distance follows a
    hole, 20 in a row are a second timeframe. Weekends say nothing about either."""
    times = table["time"].to_numpy()
    gap = np.diff(times)
    sizes, counts = np.unique(gap, return_counts=True)
    step = int(sizes[counts.argmax()]) if len(gap) else HOUR
    if not 60 <= step <= DAY or DAY % step:
        raise DataError(f"These are {_length(step)} bars, which this tool cannot use. Export bars of 1, 5, 15 or 30 minutes, "
                        "1 or 4 hours, or 1 day.")
    _enough(table)
    minute = times % math.gcd(step, HOUR)
    off = minute != np.bincount(minute).argmax()
    near = np.flatnonzero(gap < 40 * HOUR)
    first = np.flatnonzero(np.diff(gap[near], prepend=0))
    size = np.diff(np.r_[first, len(near)])
    other = (size >= 20) & (gap[near[first]] != step)
    if other.any() or _many(off.sum(), len(off)):
        odd = off.copy()
        odd[near[np.repeat(other, size)]] = True
        _add(quality, "timeframe", "reject", odd.sum(), f"The file mixes timeframes: most bars are {_length(step)} bars, but "
             f"{odd.sum():,} are not, the first at {_when(times[odd][0])}. Export one timeframe.", times[odd])
    if off.any():
        _add(quality, "timeframe", "warn", off.sum(), f"Left out: {_bars(off.sum())} starting between two {_length(step)} "
             "bars.", times[off])
    return table[~off], step


def _possible_prices(table, quality):
    """The bars whose prices can be true. Even in a crash a price stays above half of those around it; with a slipped decimal
    point it does not."""
    prices, times = table[PRICES].to_numpy(), table["time"].to_numpy()
    top, bottom = prices.max(axis=1), prices.min(axis=1)
    around = table["close"].rolling(97, center=True, min_periods=20).median().to_numpy()
    wrong = (bottom <= 0) | (top > 2 * around) | (bottom < around / 2)
    wrong |= (table["high"].to_numpy() < top * (1 - 1e-9)) | (table["low"].to_numpy() > bottom * (1 + 1e-9))
    if _many(wrong.sum(), len(table)):
        _add(quality, "prices", "reject", wrong.sum(), f"{wrong.sum():,} bars have impossible prices, such as a high below "
             "the low. Check that open, high, low and close got the right columns.", times[wrong])
    if wrong.any():
        _add(quality, "prices", "warn", wrong.sum(), f"Left out: {_bars(wrong.sum())} with impossible prices, such as a high "
             "below the low or ten times the price around it.", times[wrong])
    table, times = table.assign(high=top, low=bottom)[~wrong], times[~wrong]        # equal but for rounding in the last digit

    level = table["close"].groupby(times // DAY).median()
    change = level / level.shift()
    jump = np.flatnonzero((change > 1.25) | (change < 0.8))
    if len(jump):
        starts = times[np.searchsorted(times, level.index[jump].to_numpy() * DAY)]
        crash = change.iloc[jump].between(0.5, 2).all()
        _add(quality, "level", "warn" if crash else "reject", len(jump), f"The price jumps from {level.iloc[jump[0] - 1]:g} to "
             f"{level.iloc[jump[0]]:g} on {_when(starts[0])[:10]}. " + ("Unless that was a crash, the" if crash else "The")
             + " file mixes two instruments or two ways of writing prices. Load only one part.", starts)
    return table


def _without_fillers(table, step, quality):
    """The bars without those that only repeat the price before them for a day or longer. Some exports fill weekends that way, but
    an open market never stands still for so long. Shorter stretches are kept and listed."""
    times, close = table["time"].to_numpy(), table["close"].to_numpy()
    moved = (table["high"] > table["low"]).to_numpy() | (np.diff(close, prepend=np.nan) != 0)
    first = np.flatnonzero(moved)
    length = np.diff(np.r_[first, len(moved)])                          # each bar that moved, with those that repeat its close
    filler = ~moved & (np.repeat(length - 1, length) * step >= DAY)
    if filler.any():
        _add(quality, "filler", "note", filler.sum(), f"Left out: {_bars(filler.sum())} that only repeat the price before them "
             "for a day or longer. The market was closed, or the source was down.", times[filler])
    stuck = (length >= _few(step)) & ((length - 1) * step < DAY)
    if stuck.any():
        _add(quality, "stuck", "warn", stuck.sum(), f"The price stood still for up to {length[stuck].max():,} bars. The source "
             "may have been down.", times[first[stuck]])
    return table[~filler]


# ---------- the clock ----------

def _fixed(minutes):
    hours, rest = divmod(abs(minutes), 60)
    return "UTC" + (f"{'-' if minutes < 0 else '+'}{hours}" + (f":{rest:02d}" if rest else "") if minutes else "")


def _weekends(times, step):
    """How many ordinary weekends the file has, and a function that counts how many of their closing and opening times a clock
    explains. Longer holidays are passed over, because the market opens at another hour after them."""
    gap = np.diff(times)
    at = np.flatnonzero((gap > 40 * HOUR) & (gap < 60 * HOUR + step))
    end, start = times[at] + step, times[at + 1]
    day = (end + start) // 2 // DAY
    saturday = day + (8 - (day + 3) % 7) % 7 - 3                        # the one nearest to the middle of the gap
    pauses = times[1:][gap == HOUR + step] % DAY                        # gold rests for an hour every day, on Sunday as well
    opening = 18 if np.isin(pauses, start % DAY).sum() >= 2 * len(at) else 17
    close, begin = (_utc((saturday + k) * DAY + hour * HOUR, NEW_YORK) for k, hour in ((-1, 17), (1, opening)))

    def score(clock):                   # both inside the bar next to the gap, or in half an hour without a tick next to it
        stop, go = _printed(close, clock), _printed(begin, clock)
        return int(((end - step < stop) & (stop < end + 1800)).sum() + ((start - 1800 < go) & (go < start + step)).sum())
    return len(at), score


def _on_clock(times, step, chosen, quality):
    """The clock of a file and its times in UTC. Asks when the clocks that fit disagree about a bar, or when none fits."""
    weekends, score = _weekends(times, step)
    fixed = [_fixed(minutes) for minutes in range(-720, 841, 30 if step <= HOUR else 60)]
    hits = {clock: score(clock) for clock in OFFERED + fixed}
    ranked = sorted(hits, key=hits.get, reverse=True)
    fit = lambda n: n >= 1.8 * weekends and hits[ranked[0]] - n < 3
    fits = [clock for clock in ranked if weekends and fit(hits[clock])]
    choices = fits or [clock for clock in ranked if hits[clock] or clock in OFFERED][:12]
    if chosen:
        try:
            utc = _utc(times, chosen)
        except (KeyError, OSError, TypeError, ValueError):
            raise DataError(f"I don't know the clock {chosen!r}. Choose one of these.", "clock", choices) from None
        if (np.diff(utc) <= 0).any():
            raise DataError(f"The clock {chosen} never shows some of these times. Choose another.", "clock", choices)
        n = score(chosen)
        doubt = "" if fit(n) else (f", but the weekly closing and opening times fit {', '.join(fits)}" if fits else
                                   f", but only {n:,} of {2 * weekends:,} weekly closing and opening times fit")
        _add(quality, "clock", "warn" if doubt else "note", weekends, f"You chose {chosen}{doubt}.")
        return chosen, utc

    readings = [_utc(times, clock) for clock in fits]
    if weekends < 3 or not fits or (np.diff(readings, axis=0) != 0).any() or (np.diff(readings[0]) <= 0).any():
        why = "" if weekends >= 3 else f"It takes 3 ordinary weekends to work that out, and the file has {weekends}. "
        if weekends:
            why += f"These fit: {', '.join(fits)}. " if fits else "Its weekly closing and opening times fit no clock I know. "
        raise DataError(f"Which clock are the times in this file on? {why}The export settings of your data provider name it.",
                        "clock", choices)
    same = f" {', '.join(fits[1:])} would mean the same moments." if fits[1:] else ""
    _add(quality, "clock", "note", weekends, f"The times are on {fits[0]}: {hits[fits[0]]:,} of {2 * weekends:,} weekly closing "
         f"and opening times fit.{same}")
    return fits[0], readings[0]


# ---------- holes and doubtful bars ----------

def _ended(table, utc, step, written, quality):
    """The bars that were over when the file was saved. The last one often is not: its prices would still change."""
    late = utc + step > written
    if late.any():
        _add(quality, "unfinished", "note" if late.sum() == 1 else "warn", late.sum(),
             "The last bar had not ended when the file was saved. It was left out." if late.sum() == 1 else
             f"{late.sum():,} bars end after the file was saved, so the clock may be wrong. They were left out.",
             table["time"].to_numpy()[late])
    _enough(table[~late])
    return table[~late], utc[~late]


def _check_closed(times, utc, step, quality):
    """Bars at times when the market is closed, and dates that cannot belong to the file."""
    shut = ~is_open(utc)
    if shut.any():
        many = shut.mean() > 0.001
        _add(quality, "closed", "warn" if many else "note", shut.sum(), f"The file has {_bars(shut.sum())} between Friday "
             "and Sunday 17:00 New York, when currencies do not trade."
             + (" The clock may be wrong, or these are weekend prices that nobody trades at." if many else ""), times[shut])
    if times[-1] - times[0] > 10 * step * len(times):
        at = np.diff(times).argmax()
        _add(quality, "gaps", "reject", 1, "Most of the time the file covers has no bars. The longest hole is from "
             f"{_when(times[at])} to {_when(times[at + 1])}. Look for a wrong date there.", times[at:at + 2])


def _check_gaps(times, step, clock, quality):
    """Bars that are missing while the market is open: at the same time in most weeks, on holidays, and all others."""
    before = np.flatnonzero(np.diff(times) > step)
    slots = [np.arange(times[i] + step, times[i + 1] - step + 1, step) for i in before]
    hole, missing = np.repeat(before, np.array([len(s) for s in slots], int)), np.concatenate([times[:0], *slots])
    moment = _utc(missing, clock)
    wanted = is_open(moment + step // 2)
    hole, missing, york = hole[wanted], missing[wanted], _printed(moment[wanted], NEW_YORK)
    if not len(missing):
        return
    long = np.bincount(hole)[hole] * step >= 900                        # shorter ones are minutes without a tick
    slot = york % WEEK // step
    pause = long & (np.bincount(slot)[slot] > max(2, (times[-1] - times[0]) / WEEK / 2))
    if pause.any():
        usual = np.unique(slot[pause]) * step
        much = len(usual) * step > 10 * HOUR                            # gold pauses for five hours a week
        _add(quality, "pause", "warn" if much else "note", pause.sum(), f"Missing in most weeks: {_bars(len(usual))}, such as "
             f"{time.strftime('%A %H:%M', time.gmtime(usual[0]))} New York. "
             + ("The file leaves out part of every week: export all hours." if much else
                "Gold and indices pause like that, currencies do not."),
             missing[pause])
    date = pd.DatetimeIndex(york.astype("datetime64[s]"))
    holiday = np.isin(date.month * 100 + date.day, HOLIDAYS) & ~pause
    lost = ~pause & ~holiday
    if not (lost | holiday).any():
        return
    size = np.bincount(hole[lost], minlength=1)
    longest, total = size.max(), len(times) + lost.sum()
    severity = ("reject" if (lost & long).sum() > 0.05 * total else
                "warn" if lost.sum() > 0.01 * total or longest > _few(step) else "note")
    message = f"Missing: {_bars(lost.sum())}, at most {longest:,} in a row" if lost.any() else "No bar is missing"
    if holiday.any():
        message += f", besides {holiday.sum():,} around Christmas and New Year"
    if lost.sum() > 0.01 * total:
        message += f". That is {lost.sum() / total:.0%} of the file"
    if severity != "note":
        message += ". Export it again without holes" + (" if your source has these bars" if severity == "warn" else "")
    shown = lost if lost.any() else holiday
    _, first, size = np.unique(hole[shown], return_index=True, return_counts=True)
    _add(quality, "gaps", severity, (lost | holiday).sum(), message + ".",
         missing[shown][first[np.argsort(-size, kind="stable")]])


def _check_wicks(table, utc, step, point, quality):
    """Bars that may be wrong. They are listed and kept, because news makes real bars that look as odd."""
    top, bottom = table[["open", "close"]].max(axis=1), table[["open", "close"]].min(axis=1)
    wick = np.maximum(table["high"] - top, bottom - table["low"]).to_numpy()
    around = (table["high"] - table["low"]).rolling(96, min_periods=24, closed="left").median().clip(lower=point).to_numpy()
    volume = table["volume"].reset_index(drop=True)
    usual = volume.groupby(utc % DAY // step).rolling(20, min_periods=5, closed="left").median().droplevel(0).sort_index()
    odd = (wick > 10 * around) | ((wick > 5 * around) & (volume < 1.5 * usual).to_numpy())
    if odd.any():
        _add(quality, "spikes", "warn", odd.sum(), f"Kept, but look at them in the chart: {_bars(odd.sum())} with a very long "
             "wick. News does that, and so do wrong prices.", table["time"].to_numpy()[odd])


def _volume(given, times, step, quality):
    """Ticks per bar, zero where the file has none."""
    volume = given.where(np.isfinite(given) & (given > 0), 0.0)
    none = (volume == 0).to_numpy()
    if none.all():
        _add(quality, "volume", "warn", none.sum(), "The file has no volume. Kronos forecasts without it, but a rule "
             "that asks for volume makes no sense here.")
    elif none.any():
        _add(quality, "volume", "warn" if none.mean() > 0.05 else "note", none.sum(), f"No volume in {_bars(none.sum())}. It "
             "counts as zero.", times[none])
    years = volume.groupby(times.astype("datetime64[s]").astype("datetime64[Y]").astype(int) + 1970).agg(["median", "size"])
    level = years["median"][years["size"] > 0.4 * YEAR * DAY / step]
    if len(level) > 1 and level.max() > 2 * level.min() > 0:
        _add(quality, "volume level", "note", 0, f"A typical bar has {level.max():,.0f} ticks in {level.idxmax()} but "
             f"{level.min():,.0f} in {level.idxmin()}. A fixed volume limit means something else every year.")
    return volume.to_numpy()


def _point_and_pip(close):
    """The last digit of a broker's price, and a pip: ten points, or one where prices are quoted in whole pips (EURUSD with 4
    digits, USDJPY with 2). Brokers quote up to 5 digits after the point, or 3 at prices like the yen's; more digits than that
    come from averaging bid and ask."""
    price, most = close.median(), 3 if close.median() > 50 else 5
    whole = lambda digits: np.mean(np.abs(close * 10 ** digits - np.rint(close * 10 ** digits)) < 1e-3) > 0.99
    digits = next((d for d in range(most) if whole(d)), most)
    point = 10.0 ** -digits
    return point, point if digits in (2, 4) and price < 500 else 10 * point


def _spread(table, point, pip, unit, quality):
    """The spread of each bar in price units, NaN where the file has none."""
    given = table["spread"].to_numpy() if "spread" in table else np.full(len(table), np.nan)
    known = np.isfinite(given) & (given > 0)
    if not known.any():
        _add(quality, "spread", "note", 0, "The file has no spread. Every trade pays the one you enter under costs.")
        return np.full(len(table), np.nan)
    price, typical, highest = table["close"].median(), np.median(given[known]), given[known].max()
    sizes, least = {"points": point, "pips": pip, "price": 1.0}, 0.999 * point      # no spread is smaller than a point
    if not unit:
        fits = [name for name, size in sizes.items() if least < typical * size < 2e-3 * price]
        if "points" in fits and (given[known] % 1 == 0).all() and highest > given[known].min():
            fits = ["points"]                                           # whole numbers that vary, as in MetaTrader exports
        if len({sizes[name] for name in fits}) != 1:
            meaning = ", ".join(f"{typical * sizes[name] / pip:g} if the column is in {name}" for name in fits)
            why = f"In pips that is {meaning}." if fits else "That fits no unit, so check that this is the spread."
            raise DataError(f"Which unit is the spread column in? Its typical value is {typical:g}. {why}", "spread_unit",
                            fits or list(sizes))
        unit = fits[0]
    elif str(unit) not in sizes:
        raise DataError(f"The spread can be in points, pips or price, not {unit!r}.", "spread_unit", list(sizes))
    size = sizes[unit]
    doubt = ("a lot" if typical * size > 5e-4 * price else
             "less than the last digit of the price" if typical * size < least else "")
    message = f"Spread read as {unit}: {typical * size / pip:,.2f} pips in a typical bar, {highest * size / pip:,.2f} at most."
    if doubt:
        message += f" That is {doubt}: check the unit."
    message += f" A pip is {np.format_float_positional(pip, trim='-')} here."
    if not known.all():
        message += f" {_bars((~known).sum())} without one get the spread you enter under costs."
    _add(quality, "spread", "warn" if doubt else "note", (~known).sum(), message, table["time"].to_numpy()[~known])
    return np.where(known, given * size, np.nan)


# ---------- looking closer at a stored file ----------

def part(dataset, first=None, last=None, bars=None, step=None):
    """A new dataset cut from a stored one: the bars that open from `first` to `last` on the file's clock, joined to bars of
    `step` seconds, and of those the newest `bars`. Locked prices stay locked, because a lock goes by date and not by file."""
    whole = dataset.bars
    start = 0 if first is None else np.searchsorted(whole.time, first)
    end = len(whole) if last is None else np.searchsorted(whole.time, last, side="right")
    cut = whole.part(start, max(start, end))
    _enough(cut)
    if step and step != whole.step:
        joined = resample(cut, step)
        complete = np.isin(joined.utc, resample(whole, step).utc)    # the first one may have lost its beginning to the cut
        cut = joined.part(int(complete.argmax()) if complete.any() else len(joined), None)
    if bars is not None:
        cut = cut.part(max(0, len(cut) - bars), None)
    _enough(cut)
    if len(cut) == len(whole):                          # longer bars are always fewer
        raise DataError("That is the whole price file. Choose other dates, fewer bars or longer ones.")
    span = f"{_when(cut.time[0])[:10]} to {_when(cut.time[-1])[:10]}"
    quality = [*dataset.quality]
    _add(quality, "cut", "note", len(cut), f"Cut from {dataset.name}: {_bars(len(cut))} of {_length(cut.step)} length, {span}. "
         "The notes above are about the whole file.")
    return Dataset(_id(cut), f"{dataset.name}, {span}", dataset.symbol, dataset.clock, cut, quality)


def statistics(dataset):
    """The facts of a price file in groups of rows: [label, value] or [label, value, unit]. Sizes are in pips, a unit "time" is a
    moment on the file's clock, in seconds."""
    bars = dataset.bars
    pip = _point_and_pip(pd.Series(bars.close))[1]

    def sizes(word, values):
        x = np.sort(values[np.isfinite(values)]) / pip
        edge = max(1, math.ceil(len(x) / 100))
        found = [("average", x.mean), ("smallest", x.min), ("largest", x.max), ("average of the smallest 1%", x[:edge].mean),
                 ("average of the largest 1%", x[-edge:].mean)]
        return [[f"{word}: {name}", float(f()) if len(x) else None, "pips"] for name, f in found]

    waits = np.diff(bars.utc) - bars.step
    longest = int(waits.argmax())
    groups = {
        "series": [["Bars", len(bars)], ["First bar", int(bars.time[0]), "time"], ["Last bar", int(bars.time[-1]), "time"],
                   ["Length of a bar", bars.step, "seconds"], ["Trading days", len(np.unique(trading_days(bars.utc)))],
                   ["Lowest price", float(bars.low.min()), "price"], ["Highest price", float(bars.high.max()), "price"],
                   ["Change from first to last close", float(bars.close[-1] / bars.close[0] - 1), "share"]],
        "ranges": sizes("Body", np.abs(bars.close - bars.open)) + sizes("High to low", bars.high - bars.low),
        "spread": [["Bars with a spread", int(np.isfinite(bars.spread).sum())], *sizes("Spread", bars.spread)],
        "gaps": [*sizes("Gap from a close to the next open", np.abs(bars.open[1:] - bars.close[:-1])),
                 ["Longest pause without a bar", int(waits[longest]) / HOUR, "hours"],
                 ["It began", int(bars.time[longest] + bars.step), "time"]],
        "quality": [[q["message"], q["count"]] for q in dataset.quality],
    }
    return {"groups": [{"name": name, "rows": rows} for name, rows in groups.items()]}
