# App improvement log

The weekday morning check adds one line here for every change it makes, so later checks don't redo or undo earlier work.
Format: date, what changed, why, tests run.

## Rules the morning check follows
- It never changes how any book trades: signals, entries, exits, stops, hold times, thresholds. It also never changes `news_signal.py`, `positioning.py` or `EVALUATION_PLAN.md`.
- It never looks at how the News or Positioning tests are scoring before their review dates.
- It only ever uses the practice account. No live keys, no orders.
- It never changes `order_agent.py`'s mode (practice since 20 Dec 2026), server or safety limits. Only Harry decides those (see `LIVE_SETUP.md`).
- Before anything is pushed, every check in `tests/run_all.sh` must pass.

## Log
- 2026-12-20: Added `tests/` (157 checks plus a phone-width page check) and this log, so the morning check can test before it changes anything.
- 2026-12-20: Added the order agent in shadow mode (`order_agent.py`). It shows trade sizes, stops, spread costs and safety limits for a pretend £1,000 account, adds an after-spread result to every paper trade, adds a "Ready for real money?" checklist to the Test screen, and adds `LIVE_SETUP.md`. It logs spreads to `spread_log.csv`. All checks pass (203 plus the page check).
- 2026-12-20: At Harry's request, switched the order agent to practice orders. It copies the news and positioning books onto the OANDA practice account (pretend money, about £5 risk a trade, its own tagged trades only, never rejoining or chasing). The Trade agent screen shows its open and closed practice trades. Actions are logged to `practice_log.csv`. All checks pass (214 plus the page check).
- 2026-12-20: Added three safeguards and reports found in research on other bots: (1) at most 2 practice trades betting on the same currency going the same way; (2) no new practice trades 30 minutes either side of high-impact news, using the free Forex Factory weekly calendar, with a note on the page if the calendar can't be read; (3) slippage for every practice fill, plus the best and worst point (in R) each paper trade reached. All checks pass (226 plus the page check).
- 2026-12-20: Built in safeguards based on other people's losses (SAFEGUARDS.md): a 10% total-loss halt, at most 4 new orders a run and 12 a day, no new trades from Friday 18:00 GMT, any of its trades found without a stop closed at once, no orders on pairs the broker marks untradeable, a scan that fails if a key appears in the repo, and a safety status line in the app. All checks pass (234 plus the page check).
- 2026-12-20: At Harry's request, added two slow watch-only books with the longest track record among professional funds: Trend (60-day momentum on daily closes, 3 x ATR stop, up to 60 days, replayed from 1 Dec) and Carry (holds the side that earns overnight interest, from the broker's financing rates logged daily to `carry_log.csv`, forward only from 21 Dec, 3 x ATR stop, up to 30 days, interest shown in R). The book buttons now sit at their natural width. All checks pass (254 plus the page check).
- 2026-12-21: Added a note under the positioning count on the Test screen: since 16 Dec 2026 the CFTC publishes twice a week (Monday's data on Wednesday, Wednesday's on Friday), so reports arrive about twice as fast as the written test assumed. Wording only; how the test should handle this is Harry's decision. All checks pass (255 plus the page check).
- 2026-12-21: At Harry's request ("go"), the positioning test now counts only the CFTC's Friday report, compared with the Friday before (`positioning.py`, dated amendment in `EVALUATION_PLAN.md`). The 14 and 16 Dec rows are marked `superseded`; the 16 Dec report is logged again on the next run. Replaces this morning's note on the Test screen. All checks pass (263 plus the page check).
- 2026-12-22: On the Trade agent screen, each planned trade now shows what really happened on the practice account: "Holding" if it is open, "Missed" (with a one-line reason) if the bot ran too late to join it, instead of "Would hold" for both. Display only; the agent is unchanged. All checks pass (265 plus the page check).
- 2026-12-23: The Test screen's written-test note now names all five watch-only books (EMA cross, Breakout, Bollinger, Trend and Carry); it had missed the two added on 20 Dec. Wording only. All checks pass (266 plus the page check).
- 2026-12-24: The note at the top of the Trade agent screen now says the agent is in practice mode, copying the two test books onto the practice account with pretend money. It still said "Preview ... cannot place an order" from before 20 Dec. Wording only, follows the agent's mode. All checks pass (268 plus the page check).
