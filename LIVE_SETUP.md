# Setting up the real-money version (later, and only if the tests pass)

This repository is **public**, so it never holds live keys and never talks to a live account.
The order agent here (`order_agent.py`) copies the two test books onto the OANDA **practice** account
(pretend money). Harry asked for this on 20 Dec 2026. It can never reach a live account from here.

## What has to happen first, in this order
1. **A written test passes.** The news test reviews by 4 June 2027 and the positioning test by 31 July 2027 (see `EVALUATION_PLAN.md`). If neither passes, we stop here, and that is a fine result.
2. **Four or more weeks of practice orders.** These started early, on 20 Dec 2026 (`MODE = "practice"`), copying both test books on pretend money to show real fills, spreads and slippage. Once a test passes, the four weeks are counted on the book that passed, and its practice results are compared with the paper book.
3. **A private repository.** Harry creates it himself on GitHub (New repository, then tick Private). Nothing below goes into this public one.
4. **Live keys entered by Harry only.** He makes a new API token for the live OANDA account and adds it to the private repository's secrets. He never pastes it into a chat, and it never goes into this repository.
5. **A small first stake.** Start with an amount Harry is fully prepared to lose. Keep the same limits as now: 0.5% risk a trade, 4 positions at most, 2 at most backing the same currency, 2% at risk in total, no new trades 30 minutes either side of big news, and stop for the day after a 2% loss.

## What changes in the private copy
- The server address moves from `api-fxpractice` to OANDA's live address. This happens only in the private repository, and only Harry turns it on.
- A two-factor-protected GitHub account and an off switch (`STOP_TRADING` file) that Harry can use from his phone.
- A daily summary of real positions, and a hard check that any stake above the starting amount needs Harry's yes.

## The off switch
Adding a file called `STOP_TRADING` to the repository makes the agent hold nothing on its next run.
On a phone: open the repository on GitHub, tap Add file, then Create new file, name it `STOP_TRADING`, and tap Commit.

## What it won't do, ever
- Place an order from this public repository on anything but the practice server.
- Follow the practice books (EMA cross, Breakout, Bollinger). They are watch only.
- Raise the stake or loosen a limit without Harry saying so.
