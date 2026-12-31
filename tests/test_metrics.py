"""Every figure against a calculation by hand, a reason for every missing one, and the published Deflated Sharpe Ratio example."""
import json
from math import comb, sqrt
from types import SimpleNamespace

import numpy as np
import pytest

from terminal import metrics
from terminal.data import Bars
from terminal.metrics import best_by_luck, chance_above, count_tries, daily, deflated_sharpe, figures

MONDAY = 20_458                        # 2026-01-05 as a day number, counted from 1 January 1970
AVERAGES = ["win_rate", "avg_win_r", "avg_loss_r", "expectancy_r", "expectancy_low", "expectancy_high", "profit_factor",
            "streak_low", "streak_high"]
RATIOS = ["sharpe", "sharpe_margin", "sortino"]
KEYS = ["trades", "wins", "losses", *AVERAGES, "total_r", "money", "growth", "max_drawdown", "drawdown_days", "recovered",
        "losing_streak", *RATIOS, "calmar", "years", "per_year", "why"]


def trade(net, gross=None, risk=100.0, bars=(0, 0)):
    return SimpleNamespace(net=net, gross=net if gross is None else gross, risk=risk, r=net / risk, entry_bar=bars[0],
                           exit_bar=bars[1])


def weekdays(n):
    return np.array([MONDAY + i // 5 * 7 + i % 5 for i in range(n)])


def account(*closes, start=100.0):
    """One bar a day after a first bar that shows the account before anything happened."""
    return np.concatenate([[MONDAY], weekdays(len(closes))]), np.array([start, *closes])


FLAT = account(100.0)
WAVE = 100 * np.cumprod(np.tile([1.01, 0.995], 150))                              # up 1% and down 0.5% in turn
# 12 winners of 200 and 18 losers of 100 after costs of 10 each; the losers come in runs of 4, 3, 2, 2, 2 and five times 1.
ORDER = "WLLLLWLLLWLLWLLWLLWLWLWLWLWLWW"
TRADES = [trade(200, 210) if x == "W" else trade(-100, -90) for x in ORDER]


# ---------- trades ----------

def test_trade_figures_by_hand():
    f = figures(TRADES, *FLAT)
    assert (f["trades"], f["wins"], f["losses"], f["losing_streak"]) == (30, 12, 18, 4)
    assert f["win_rate"] == pytest.approx(12 / 30)
    assert (f["avg_win_r"], f["avg_loss_r"]) == pytest.approx((2.0, -1.0))
    assert f["total_r"] == pytest.approx(12 * 2 - 18)                             # 6
    assert f["expectancy_r"] == pytest.approx(6 / 30)
    assert f["profit_factor"] == pytest.approx(24 / 18)
    spread = sqrt((12 * 1.8 ** 2 + 18 * 1.2 ** 2) / 29)                           # distances from the average of 0.2
    assert f["expectancy_low"] == pytest.approx(0.2 - 1.96 * spread / sqrt(30)) == pytest.approx(-0.33491, abs=1e-5)
    assert f["expectancy_high"] == pytest.approx(0.2 + 1.96 * spread / sqrt(30)) == pytest.approx(0.73491, abs=1e-5)


def test_trades_that_were_open_together_count_as_one_witness():
    """Every trade of ORDER twice at the same time: twice the trades, but not one more thing that happened."""
    alone = [trade(t.net, bars=(10 * i, 10 * i + 5)) for i, t in enumerate(TRADES)]
    twice = [*alone, *(trade(t.net, bars=(t.entry_bar + 1, t.exit_bar + 3)) for t in alone)]
    one, two = figures(alone, *FLAT), figures(twice, *FLAT)
    assert [two[k] for k in AVERAGES[3:6]] == pytest.approx([one[k] for k in AVERAGES[3:6]])
    assert metrics.score(twice) == pytest.approx(metrics.score(alone)) == pytest.approx(0.2 / (0.53491 / 1.96), abs=1e-4)
    few = [trade(t.net, bars=(i // 3, i // 3 + 1)) for i, t in enumerate(TRADES * 2)]     # 60 trades in 20 spells
    assert metrics.score(few) is None
    assert figures(few, *FLAT)["why"]["expectancy_low"] == "Needs 30 trades that were not open together, so far 20."


def test_gross_leaves_the_costs_out():
    f = figures(TRADES, *FLAT, gross=True)
    assert (f["avg_win_r"], f["avg_loss_r"]) == pytest.approx((2.1, -0.9))
    assert f["total_r"] == pytest.approx(12 * 2.1 - 18 * 0.9)                     # 9
    assert f["profit_factor"] == pytest.approx(25.2 / 16.2)


def test_a_trade_that_only_paid_costs_is_neither_a_winner_nor_a_loser_before_them():
    trades = [*TRADES, trade(-10, 0)]
    before, after = figures(trades, *FLAT, gross=True), figures(trades, *FLAT)
    assert (before["wins"], before["losses"], after["wins"], after["losses"]) == (12, 18, 12, 19)


def test_size_does_not_matter_in_r():
    larger = [trade(t.net * 7, t.gross * 7, t.risk * 7) if i % 2 else t for i, t in enumerate(TRADES)]
    assert figures(larger, *FLAT)["expectancy_r"] == pytest.approx(0.2)


def chance_of_streak_up_to(k, lost, other):
    """Exact chance that no more than k of `lost` losers stand together when they are mixed with `other` trades at random."""
    ways = sum((-1) ** j * comb(other + 1, j) * comb(lost + other - j * (k + 1), other) for j in range(lost // (k + 1) + 1))
    return ways / comb(lost + other, other)


def test_usual_losing_streak_matches_the_exact_chances():
    f = figures(TRADES, *FLAT)
    low = next(k for k in range(1, 19) if chance_of_streak_up_to(k, 18, 12) >= 0.05)
    high = next(k for k in range(1, 19) if chance_of_streak_up_to(k, 18, 12) >= 0.95)
    assert (f["streak_low"], f["streak_high"]) == (low, high) == (3, 8)


# ---------- account ----------

def test_ratios_by_hand():
    """300 trading days, up 1% and down 0.5% in turn, one of them with a dip of 3% below the last high before it closed."""
    days, equity = account(*WAVE)
    days, equity = np.insert(days, 101, days[101]), np.insert(equity, 101, equity[99] * 0.97)       # equity[99] was a high
    f = figures([], days, equity)
    years = 418 / 365.25                                                          # Monday of week 1 to Friday of week 60
    assert f["years"] == pytest.approx(years)
    assert f["money"] == pytest.approx(WAVE[-1] - 100)
    assert f["growth"] == pytest.approx(1.00495 ** 150 - 1)                       # 1.01 x 0.995 = 1.00495
    assert f["max_drawdown"] == pytest.approx(0.03)
    yearly = sqrt(300 / years)
    assert f["sharpe"] == pytest.approx(0.0025 / (0.0075 * sqrt(300 / 299)) * yearly) == pytest.approx(5.387922)
    assert f["sharpe_margin"] == pytest.approx(1.96 / sqrt(years))
    assert f["sortino"] == pytest.approx(0.0025 / sqrt(0.005 ** 2 / 2) * yearly) == pytest.approx(11.448606)
    assert f["calmar"] == pytest.approx((1.00495 ** (150 / years) - 1) / 0.03)
    assert f["why"].keys().isdisjoint({"sharpe", "sharpe_margin", "sortino", "calmar"})


@pytest.mark.parametrize("closes, fall, days, recovered", [
    ([110, 99, 104.5, 110, 115.5, 92.4, 100, 100], 0.2, 3, False),                # below 115.5 for three days and still there
    ([110, 99, 104.5, 110, 115.5, 92.4, 100, 100, 115.5], 0.2, 3, True),
    ([110, 99, 104.5, 109, 115.5, 92.4], 0.2, 3, True),                           # the longest wait is over, a shorter one is not
    ([90, 95, 80], 0.2, 3, False),                                                # the high was the account before any trade
    ([101, 102, 103], 0.0, 0, True),
])
def test_drawdown_by_hand(closes, fall, days, recovered):
    f = figures([], *account(*closes))
    assert (f["max_drawdown"], f["drawdown_days"], f["recovered"]) == (pytest.approx(fall), days, recovered)


def test_trades_per_year():
    f = figures(TRADES, *account(*[100.0] * 130))                                 # 26 weeks less the last weekend
    assert f["per_year"] == pytest.approx(30 / (180 / 365.25))


def test_sunday_evening_belongs_to_monday():
    """New York is five hours behind UTC in January, so the market opens on Sunday at 22:00 UTC and a day ends at 22:00 UTC."""
    hours = [(4, 22), (5, 10), (5, 21), (5, 22), (6, 21), (9, 21), (11, 22), (12, 21)]        # day of January 2026, hour in UTC
    utc = np.array([(MONDAY - 5 + d) * 86400 + h * 3600 for d, h in hours])
    n = np.zeros(len(utc))
    bars = Bars(utc + 3600, utc, n, n, n, n, n, n, 3600)
    days, values = daily(bars, 0, np.arange(8.0))
    assert days.tolist() == [MONDAY, MONDAY + 1, MONDAY + 4, MONDAY + 7]
    assert values.tolist() == [2, 4, 5, 7]
    days, values = daily(bars, 3, np.array([30.0, 40.0]))                         # an account that lives from bar 3 to bar 4
    assert (days.tolist(), values.tolist()) == ([MONDAY + 1], [40.0])


def test_weekend_bars_count_towards_monday():
    days = np.array([MONDAY + 4, MONDAY + 5, MONDAY + 6, MONDAY + 7])
    found, values = metrics.day_ends(days, np.array([1.0, 2.0, 3.0, 4.0]))
    assert (found.tolist(), values.tolist()) == ([MONDAY + 4, MONDAY + 7], [1.0, 4.0])


# ---------- what cannot be said ----------

@pytest.mark.parametrize("trades, equity, names, reason", [
    (TRADES[:29], FLAT, AVERAGES, "Needs 30 trades, so far 29."),
    ([trade(200)] * 9 + [trade(-100)] * 91, FLAT, AVERAGES, "Needs 10 winning trades, so far 9."),
    ([trade(5)] * 91 + [trade(-100)] * 9, FLAT, AVERAGES, "Needs 10 losing trades, so far 9."),
    ([], account(*WAVE[:249]), RATIOS, "Needs 250 trading days, so far 249."),
    ([], account(*[100.0] * 300), RATIOS, "The account did not move."),
    ([], account(*WAVE[:299], -5.0), RATIOS, "The account was lost."),
    ([], account(*[100.0] * 290, *[99, 98, 97, 96, 95, 94, 93, 92, 91, 100]), ["sortino"], "Needs 10 losing days, so far 9."),
    ([], account(*WAVE[:255]), ["calmar"], "Needs a year, so far 12 months."),
    ([], account(*[100.0 + i for i in range(300)]), ["calmar"], "The account never fell."),
])
def test_a_missing_figure_says_why(trades, equity, names, reason):
    f = figures(trades, *equity)
    for name in names:
        assert f[name] is None and f["why"][name] == reason
    assert {k for k, v in f.items() if v is None} == f["why"].keys()


@pytest.mark.parametrize("trades, equity", [([], FLAT), (TRADES, FLAT), (TRADES, account(*WAVE)), (TRADES, account(*WAVE, -5.0))])
def test_figures_always_have_the_same_keys_and_are_plain_json(trades, equity):
    f = figures(trades, *equity)
    assert sorted(f) == sorted(KEYS)
    json.dumps(f, allow_nan=False)


def test_a_lost_account():
    f = figures(TRADES, *account(*WAVE[:299], 0.0))
    assert (f["growth"], f["max_drawdown"], f["calmar"]) == (-1, 1, -1)


# ---------- Deflated Sharpe Ratio ----------

def test_published_example():
    """Bailey and Lopez de Prado: a Sharpe Ratio of 2.5 a year over 1,250 days (250 a year) with a skew of -3 and a kurtosis of
    10, the best of 100 tries whose Sharpe Ratios have a variance of 1/2 a year."""
    hurdle = sqrt(0.5 / 250) * best_by_luck(100)
    assert hurdle == pytest.approx(0.1132, abs=5e-5)
    assert chance_above(hurdle, 2.5 / sqrt(250), 1250, -3, 10) == pytest.approx(0.9004, abs=5e-5)


def returns(seed, n=650, mean=0.0):
    return weekdays(n), np.random.default_rng(seed).normal(mean, 0.01, n)


def test_first_run_has_nothing_to_correct():
    days, values = returns(1, mean=0.0005)
    d = deflated_sharpe((days, values), [])
    assert (d["attempts"], d["effective"], d["luck_sharpe"]) == (1, 1, 0) and "First run" in d["note"]
    z = values.mean() / values.std() * sqrt(649)
    assert d["value"] == pytest.approx(metrics.NORMAL.cdf(z), abs=2e-3)           # nearly normal returns: the plain chance


def test_tries_by_hand():
    """Two series that have nothing in common and their sum, which has a correlation of 1 / sqrt(2) with both."""
    a, b = np.tile([1.0, -1.0], 40), np.tile([1.0, 1.0, -1.0, -1.0], 20)
    runs = [(weekdays(80), x) for x in (a, b, a + b)]
    alike = (0 + sqrt(0.5) + sqrt(0.5)) / 3
    assert count_tries(runs) == (3, pytest.approx(alike + (1 - alike) * 3))
    d = deflated_sharpe((weekdays(80), a + b + 0.5), runs[:2])
    hurdle = best_by_luck(alike + (1 - alike) * 3) / sqrt(79)
    assert d["luck_sharpe"] == pytest.approx(hurdle * sqrt(80 / (110 / 365.25)))  # 16 weeks less a weekend
    assert "3 versions" in d["note"]


def test_repeats_and_idle_runs_are_not_tries():
    mine, other, idle = returns(1), returns(2), (weekdays(650), np.zeros(650))
    assert count_tries([mine, mine, idle]) == (1, 1)
    assert count_tries([mine, other, mine, other, idle])[0] == 2
    rounded = mine[0], np.round(mine[1], 6)
    assert count_tries([mine, rounded]) == (1, 1)


def test_copies_with_small_changes_count_as_little_more_than_one_try():
    base = returns(1)[1]
    near = [(weekdays(650), base + np.random.default_rng(i).normal(0, 0.002, 650)) for i in range(20)]
    tries, effective = count_tries(near)
    assert tries == 20 and 1 < effective < 2
    assert count_tries([returns(i) for i in range(20)])[1] > 18


def test_runs_that_share_few_days_count_in_full():
    early, late = returns(1, 100), returns(2, 100)
    late = late[0] + 7 * 19, early[1]                                             # five shared days, on which they look the same
    assert count_tries([early, late]) == (2, 2)


def test_more_tries_never_help():
    mine, others = returns(7, mean=0.001), [returns(100 + i) for i in range(30)]
    values = [deflated_sharpe(mine, others[:n])["value"] for n in (0, 1, 3, 10, 30)]
    assert values == sorted(values, reverse=True) and values[0] > values[-1] + 0.05


def test_the_best_of_useless_ideas_rarely_passes():
    """A correct rule passes at most 5% of them. The review measured 4 to 5% for one idea and 0.5 to 1.3% for the best of five."""
    rng, day, passed = np.random.default_rng(0), weekdays(650), {1: 0, 5: 0}
    for _ in range(400):
        ideas = sorted(rng.normal(0, 0.01, (5, 650)), key=lambda x: x.mean() / x.std())
        passed[1] += deflated_sharpe((day, ideas[2 if rng.random() < 0.5 else 0]), [])["value"] >= 0.95
        passed[5] += deflated_sharpe((day, ideas[-1]), [(day, x) for x in ideas[:-1]])["value"] >= 0.95
    assert passed[5] <= 0.03 * 400


def test_no_answer_for_an_account_that_did_not_move():
    assert deflated_sharpe((weekdays(300), np.zeros(300)), []) is None
