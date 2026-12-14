# News signal: evaluation plan

Written on 12 December 2026, **before any version 2 data exists**. The test below is
fixed now so the rules can't be bent to fit the results later. Any change to this plan
must be dated and explained, and must happen before the review.

## Data used

- Only rows in `news_signal_log_v2.csv` with `status = ok`.
- Version 1 rows (`news_signal_log.csv`) are excluded, because they could score the
  same news more than once.
- A **signal run** is a row where at least one currency score is not 0.

## What counts as a prediction

For each signal run, each of the four pairs gets a predicted direction from the
currency scores. For pair X/Y, the direction is the sign of (score of X minus score of Y).

| Pair | Predicted up when |
|---|---|
| EUR/USD | EUR score > USD score |
| GBP/USD | GBP score > USD score |
| USD/JPY | USD score > JPY score |
| AUD/USD | AUD score > USD score |

Pairs where the two scores are equal are not predictions and are skipped.

## Measuring the outcome

- **Start price:** the mid price logged in that row.
- **End price:** the OANDA mid price **24 hours later**. If the market is closed at
  that moment (a weekend), use the first price after it reopens.
- **Hit:** the price moved in the predicted direction. An exact zero move is skipped.

## Pass mark

Pairs in the same run move together, so they are not independent. The main test
therefore counts **one vote per signal run**:

- A run **wins** if more than half of its pair predictions were hits, and **loses** if
  fewer than half were. Exactly half is a tie and is skipped.
- A run that wins or loses is a **decided run**.

The signal **passes** only if all of these are true:

1. At least **50 decided runs**.
2. The win rate beats a coin flip with one-sided binomial p < 0.05. With 50 decided
   runs that means at least **32 wins (64%)**. With 100 it means at least 59 (59%).
3. Across all pair predictions, the hit rate is at least **55%**.
4. It beats a simple baseline: "predict that the last 24 hours' move continues", tested
   on the same runs and pairs. This checks that the AI isn't just repeating a move that
   had already happened.

Anything less is a **fail**.

## When to review

- **Progress checks** (7 January and 4 March 2027): confirm that runs happen and errors
  are rare, and count signal runs. **Don't look at hit rates at these checks.**
- **Results review:** when there are 50 decided runs, or on **4 June 2027**, whichever
  comes first. If there are fewer than 50 by then, the result is **inconclusive**. Decide
  then whether to keep collecting or stop.

## What a pass would and would not mean

A pass means the scores predicted 24-hour direction better than chance on this sample.
It does not mean a trading strategy would make money after spreads, slippage and
financing. That would be a separate test, run on the demo account only.
