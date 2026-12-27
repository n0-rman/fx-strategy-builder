"""Questions about finished runs: what they have in common."""
import numpy as np

SHARED = 30                                             # days two runs must have in common to be compared


def compare(runs):
    """The accounts of some run results on the days they have in common, and how much their daily results move together."""
    for run in runs:
        if not run["curve"]["day"]:
            raise ValueError(f"{run['strategy']['name']} made no trades, so there is nothing to compare.")
    accounts = [dict(zip(run["curve"]["day"], run["curve"]["net"])) for run in runs]
    day = sorted(set.intersection(*map(set, accounts)))
    if len(day) < SHARED:
        raise ValueError(f"These runs have only {len(day)} days in common. It takes {SHARED} to compare them.")
    curves = np.array([[account[d] for d in day] for account in accounts])
    if (curves <= 0).any():
        raise ValueError("One of these runs lost its whole account, so its daily results cannot be compared.")
    with np.errstate(invalid="ignore"):                 # an account that never moves has no correlation: NaN
        correlation = np.corrcoef(np.diff(np.log(curves)))
    return {"day": day, "curves": curves, "correlation": correlation}
