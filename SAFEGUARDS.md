# Lessons from other people's losses, and what this bot does about each

| What cost others money | What happened | What this bot does |
|---|---|---|
| A runaway program | Knight Capital lost $440 million in about 45 minutes in 2012 when faulty trading code fired off orders nobody stopped. | At most 4 new orders a run and 12 a day. Every order is tagged, so it can never open the same trade twice. Off switch: a `STOP_TRADING` file. |
| Weekend and shock gaps | In January 2015 the Swiss franc jumped up to 41% in minutes. Stops couldn't fill, clients' losses exceeded their deposits, and Alpari UK went insolvent. | No new trades from Friday 18:00 GMT. A small risk per trade (0.5%) and a margin cap, so even a gap past the stop can't wipe out the account. Real money should also look at guaranteed stops. |
| Too much leverage | Most retail CFD accounts lose money: a median of 78% across 28 providers in 2019. Leverage is the usual reason. | Size comes from the stop distance, so each trade risks the same 0.5%. At most 2% at risk in total, and half the account at most in margin. |
| Trading without a stop | One bad move empties the account. | Every order goes in with a stop attached at the broker. Any of its trades found without one is closed at once. |
| Doubling up after losses (martingale) | Fine until one long losing run blows the account up. | Never. The size per trade is fixed and doesn't depend on past results. |
| Losing streaks with no brake | Small losses snowball. | A 2% daily loss limit, and a full stop at a 10% total loss, which only Harry can reset. |
| One big bet in disguise | Several pairs that all depend on the US dollar. | At most 2 trades backing the same currency the same way. |
| Trading straight into big news | Spreads widen and prices jump at releases like US jobs figures. | No new trades 30 minutes either side of high-impact news. |
| Chasing and joining late | AI agents that chased moves did worse than random picks (six-month study, 2026). | It never joins a signal more than 4 hours old and never reopens a trade after its stop. |
| AI making things up, or prompts ignored | Instructions to an AI to be careful didn't stop it. Rules in the order code did. | The AI only scores news. Every limit is in code that the AI can't change. |
| Leaked keys | A 3Commas API-key leak in 2022 let attackers trade other people's accounts, taking about $6 million. | No key is ever in this public repository, and a test fails if anything that looks like one appears. Keys live only in GitHub secrets. Real money gets its own private repository and keys. |
| Curve fitting | Tuning settings on past data makes a strategy look great until it goes live. | The tests were written before the results (`EVALUATION_PLAN.md`), and nothing gets tuned to recent results. |
| Nobody watching | Bots fail silently. | The app's lamps, a morning check every weekday, and every error logged and shown. |
| Scam bots | "Guaranteed" bots that want a deposit or a phone call. | We build and test our own, and check any outside bot before trusting it. |
