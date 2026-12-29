# Fine-tuning Kronos on currencies: plan and cost

27 December 2026. Nothing was trained, downloaded or booked for this plan. The sources in square brackets are at the end.

Fine-tuning means training a finished model a little further, here on currency prices. A bar is half an hour. A window is what the model
works on at once: 100 bars it reads and the 48 after them (one day) it has to guess.

**My advice: leave it.** Money is not the problem, the full run costs about $20. But it will most likely not teach Kronos which way a price
goes, and what it can probably repair, a range that is too narrow, can be had without training. If you want to see for yourself, the first
step takes your Mac an hour and costs nothing.

## 1. Is it worth trying?

**Measured** with the terminal's own test, 510 forecasts on EURUSD from July 2024 to June 2026: the direction was right 43% to 55% of the
time, and luck alone gives 46% to 54%. The forecasts missed by 11% to 15% more than the simple guess "the price stays". The range should
hold the price 72% of the time. It did 50% of the time after half an hour and 31% after a day.

**What training could repair: two habits.** Kronos pulls the price back to the average of the bars it has read, after a day 44% of the way
(measured; real prices did not go there). And its range is too narrow. One user trained the smallest Kronos on 80,000 windows and the pull
was gone, but the forecasts still did not beat "the price stays" [issue 422].

**What it can hardly give: direction.**

- Kronos already knows 462 million currency bars, from 2020 to June 2024 [1]. The full run has 4.9 million, about 1% of that.
- The best its authors report for currencies is a correlation of 0.0555 between forecast and outcome [1]. That is the right direction
  51.8% of the time (0.5 + arcsin 0.0555 / π). Your costs of 1.6 pips a trade (`instruments.yaml`) need 52.2% over a day, with its average
  move of 36.6 pips in your file (0.5 + 1.6 / (2 × 36.6)), and 66.5% over half an hour (4.84 pips).
- The author of Kronos writes that fine-tuning often makes such models worse [issue 177]. In a study on share index futures the miss grew
  from 1.72 to 1.99 times that of "the price stays" [2]. A user with half-hour prices of US shares did lower the error on new prices, but
  the direction was right only 45% to 60% of the time [issue 355].

**The odds, my judgement and not measured:** direction stays at luck: 9 in 10. The range becomes honest: 2 in 3. It becomes better than a
simple range made of the usual moves of the last ten days: 1 in 4. It earns money after costs: 1 in 50 at best.

**The way without training, measured.** Put the middle of each forecast on the last price and multiply its width by one number per distance
(1.3 at 3 bars up to 3.1 at 48, worked out on prices before July 2024). On the 510 later forecasts the range then held the price 64% to 78%
of the time from 3 bars on. That is about as good as the simple range, not better: it makes Kronos honest, not clever.

## 2. Which data

| Part | Dates | Small try: your EURUSD file | Full run: 28 pairs |
|---|---|---|---|
| Learn | to December 2023 | 25,409 bars, from December 2021 | 4.9 million, from 2010 (28 × 14 years × 12,450) |
| Check | January to June 2024 | 6,196 | 173,000 |
| Test | July 2024 to 18 June 2026 | 24,516 | 686,000 |
| Locked | 18 June to 18 December 2026 | 6,286 | 176,000 |

The check part only says when to stop and which setting is best, because Kronos has probably seen it before [1]. The test is used twice at
most, the locked part once at the very end. All pairs share the same dates: they move together, so the future of one would give away the
others. The 28 pairs of the eight main currencies count as only 7 independent prices, because the rest follows from those. The small try is
really small: 171 separate windows for a model with 102 million numbers.

- **Your provider, sbp.forexsb.com: first choice.** It has these 28 pairs in the format the terminal reads. You may use them for your own
  trading research and not pass them on [3]. The terms do not mention rented computers, so ask first. How far back each pair goes is open;
  the first export shows it.
- **Reserve for older years: HistData.com.** Free one-minute prices, EURUSD from 2000, but I found no written terms of use [4]. Not
  Dukascopy itself: building a database from its site is forbidden [5].

## 3. How

- **Tokenizer: keep it.** It turns every bar into two code words and back, and the close returns within 1.7 pips on average (measured): a
  third of a usual half-hour move, a twentieth of a day's. Training it would change every word, and the big model would have to learn its
  language anew.
- **Settings to try:** all 12 layers or only the top 4 (36 of the 102 million numbers, less room to learn by heart), each with a learning
  rate of 0.00001, the most the author advises [issue 177], and of 0.000003. The rest as in `Kronos/finetune/config.py`, 32 windows at a time.
- **Three repairs to the published recipe.** The average and scale of a window come from its 100 past bars only; `finetune_csv` includes the
  future ones, which teaches the pull. Only the 48 future bars count as error. One layer treats positions alike in training and in
  forecasting, which neither the original [issue 423] nor our `fast_kronos.py` does. This takes a script of our own, about 150 lines and no
  new package.
- **Learned by heart?** Then the error keeps falling on the learn part and rises on the check part, for some users from the second round on
  [issue 94]. Training stops when it has risen twice in a row, and the best state is kept. A second sign: on made-up random prices a sound
  model shows neither a pull nor a direction.

## 4. What it costs

**Your Mac, measured** with complete training steps of the real model, results thrown away: 43 windows a second cold, 34.2 once it is warm,
because it has no fan. **Rented card, estimated:** an A100 trains GPT-2, a model of similar size, at 178,000 words a second [6]. I assume a
third of that for a script that is not tuned: 59,000 bars or 400 windows a second, for $2.09 an hour [7].

| | Windows | Your Mac | Rented A100 |
|---|---|---|---|
| Small try: 4 settings × 80,000 | 320,000 | 2.6 h, with checks **3¼ h, $0** | 13 min, with checks and set-up 1.3 h: **$3** |
| Full run: 3 × 3 million | 9 million | 73 h, with checks **91 h, $0** | 6¼ h, with checks and set-up 8.8 h: **$18** |

Hours are windows ÷ windows per second ÷ 3,600, plus a quarter for checks and one hour to set up the card (both assumed). Storage adds $2
(20 GB × $0.10), tax may come on top. At half the assumed speed the full run costs $37. 80,000 windows removed the pull in [issue 422];
3 million is the authors' standard (30 rounds of 100,000) and an upper limit, because training stops when it no longer helps. The three full
runs are two learning rates and a repeat of the better one. They would block your Mac for four days, so: small try on the Mac, full run on
the card.

## 5. How it is judged

With the terminal's own test and settings. Kronos as it is today, from the 510 forecasts:

| Bars ahead | 1 | 3 | 6 | 12 | 24 | 48 |
|---|---|---|---|---|---|---|
| Direction right | 43% | 52% | 50% | 51% | 55% | 50% |
| Needed to pay your costs | 67% | 60% | 57% | 55% | 53% | 52% |
| Correlation of forecast and outcome | −0.11 | −0.01 | −0.03 | −0.01 | +0.03 | −0.03 |
| Miss (1 = "the price stays") | 1.13 | 1.11 | 1.12 | 1.12 | 1.12 | 1.15 |
| Range holds the price | 50% | 52% | 50% | 49% | 42% | 31% |
| Whole forecast (1 = simple range) | 1.15 | 1.13 | 1.15 | 1.16 | 1.23 | 1.30 |
| The same, stretched without training | 1.05 | 0.99 | 0.99 | 0.98 | 1.01 | 1.01 |

- **Range marks,** at every distance from 3 bars on: miss below 1, range holds 67% to 78%, whole forecast below 1 and below the stretched
  one. Half an hour is left out, because your costs rule out such trades anyway.
- **Direction marks,** at one distance at least: a direction that pays the costs, and a correlation above luck. By the terminal's rule
  that is 0.117 on one pair (2.64 / √509) and 0.048 on 28 (2.87 / √3,569: they count like 7 × 510 forecasts, and it is the second look).

| Step | Cost | Go on only if |
|---|---|---|
| 1. One setting: 12 layers, 0.00001 | 50 min | check error clearly below today's 2.70 (measured), pull on random prices within ±0.1 |
| 2. The three others; the best takes the test | 2½ h | all range marks are met |
| 3. Full run; the best takes the test on 28 pairs | $20, never above $40 | the range and the direction marks are met |
| 4. The locked months, once | $0 | |

Step 3 exists for one reason: a skill as small as the authors' would be noticed 1 time in 12 on one pair and 2 times in 3 on 28. The marks
are fixed now. After a look at the test nothing is tuned any more, because a test that is asked often enough says yes in the end.

## 6. What is needed from you

- **Steps 1 and 2:** your yes, and the Mac plugged in without forecasts on the page meanwhile. No money, no account, no new prices.
- **Step 3:** you ask the provider whether the prices may go on a rented computer, export the 28 files, open and pay the account for the
  card yourself, and set the limit of $40 there.

**The first small step** is step 1: 50 minutes that show whether anything is learned at all. What I would do instead is put the stretched
range into the terminal. It needs no training and makes the forecasts honest now.

**Done since (27 December 2026):** the terminal shows the stretched range, with two numbers for all distances instead of one for each, see
`architecture.md`. Its test of Kronos now judges that range, counts so that an honest one holds 80% of the prices instead of 72%, and
starts at all hours of the day. The marks above are for the range as the model gives it, counted the old way.

## Sources

All read on 27 December 2026; "measured" means on your Mac that day.

1. Kronos paper, tables 13 and 16, appendix D: arxiv.org/abs/2508.02739, 2 August 2025
2. Study with rules fixed beforehand: arxiv.org/abs/2611.12141, 9 November 2026
3. Terms of sbp.forexsb.com, 14 November 2026
4. histdata.com, files of 16 November 2026
5. Terms of dukascopy.com, no date given
6. Speed of an A100: github.com/karpathy/llm.c/discussions/481, 28 May 2024
7. Card prices: runpod.io/pricing, 15 December 2026

Issues are at github.com/shiyu-coder/Kronos/issues, remarks and not reviewed studies: 177 (answers of the author, 5 November 2025), and
reports of users: 94 (15 September 2025), 355 (26 July 2026), 422 and 423 (29 October 2026).
