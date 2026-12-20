# App improvement log

The weekday morning check adds one line here for every change it makes, so later checks don't redo or undo earlier work.
Format: date, what changed, why, tests run.

## Rules the morning check follows
- It never changes how any book trades: signals, entries, exits, stops, hold times, thresholds. It also never changes `news_signal.py`, `positioning.py` or `EVALUATION_PLAN.md`.
- It never looks at how the News or Positioning tests are scoring before their review dates.
- It only ever uses the practice account. No live keys, no orders.
- Before anything is pushed, every check in `tests/run_all.sh` must pass.

## Log
- 2026-12-20: Added `tests/` (157 checks plus a phone-width page check) and this log, so the morning check can test before it changes anything.
