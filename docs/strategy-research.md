# Strategy Research

**Strategies → Research** pools the BUY signals of every completed daily run in a date range and reports how they turned out: win rate, success ratio, average return, comparison with SPY, and how other holding periods and limits would have done.

The dates start at the three months ending yesterday, and can be up to 400 days apart. Only saved runs are used: a strategy is not replayed on days it was not run.

## Rules

- A signal is bought at its signal day's closing price. The same stock signalled by the same strategy twice for one day counts once, from the earlier run.
- It sells at the profit limit or the stop, whichever comes first, otherwise at the close after the chosen number of trading days. Opening past a limit sells at the open. Touching both in one day counts as the stop. Trading fees are not included.
- **A win is any trade sold above its buy price.** Backtest reports with a profit target count only trades that reach the target, so their win rate can differ.
- A trade counts only once its whole holding period has finished, even if it was stopped out early.
- Every run is priced from the stored Massive daily prices. A run scored on FinViz prices is used only where its recorded close agrees with Massive's for that day.
- Left out and reported on the page: failed, intraday and multi-day candle runs, missing prices, share splits between stored days, and price mismatches.

## How it is scored

`strategy_research.py` collects the trades and sends them once to the private service's `POST /research` with up to 40 exit rules. The service stores one job per rule in the shape the existing worker already runs, so the licensed worker image needs no rebuild. The jobs are kept out of backtest history, and their prices are deleted once the batch finishes. Results are saved in `strategies/research/`, newest 30 kept.

## AI summary

Runs only when asked. It sends the finished, rounded figures plus the eight best and worst trades to OpenAI, and the model is told not to calculate anything. Any number in its text that is not in the evidence is flagged on the page. It uses `OPENAI_API_KEY` and the optional `RESEARCH_OPENAI_MODEL`. Models other than gpt-3 and gpt-4 get a larger output limit and a longer wait, because they reason before answering.
