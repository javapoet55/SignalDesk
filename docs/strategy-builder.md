# AI Strategy Builder

Open **Strategies → AI Strategy Builder**. Choose **Create with AI** for the full scan universe, **Use existing strategy** to filter a saved strategy's BUY signals, or **Upload Python strategy** to start from a .py file. The existing strategy checker validates the file before it appears in Strategies. An identical upload reuses its base. A different file with the same name gets a numbered suffix.

## SSL Hybrid walkthrough

1. Choose Upload Python strategy and select ssl_hybrid.py. Review the file with View code. Explain with AI asks for approval before sending source to OpenAI.
2. Try “Keep my original BUY signal. Price between $5 and $100, relative volume above 2× the prior 30 sessions, RSI (14) above 50, close above SMA (200), and average volume of at least 500,000 shares over the previous 30 sessions.”
3. Select Update rules. Check the summary, editable rules and daily scan. Click an indicator to change its period. Run preview again after manual changes.
4. Check Filter breakdown, Matching stocks and Excluded. AND shows survivors after each rule. OR shows cumulative matches within the base BUY set. Missing values fail the affected comparison. An entry in Excluded lists the failed comparisons.
5. Save as new strategy uses a new name and stores a snapshot of the source plus validated rule metadata. Changing or deleting the parent leaves the copy intact. Backtest runs a saved copy at daily close and opens VectorBT for configuration. Existing replay eligibility applies. Use archived signals for whole scripts, V5 and strategies that need multiple timeframes.

## Scope and data

- Runs require an existing scan and daily close data. The close and SMA include the current session. Relative and average volume use only prior sessions. RSI uses Wilder smoothing. Other supported fields are signal-day volume and percentage change. Windows span 1–252 sessions, subject to available history.
- One group contains 1–12 rules, with up to eight successive groups. Strategy versions include the rule metadata. Keep both the Python file and strategy metadata when backing up a builder copy. The Python file alone contains only the base logic.
- The model translates instructions into a restricted JSON format and supplies a summary. The application computes all filters locally. The model cannot supply executable Python. Ambiguous or unsupported requests should be clarified before saving.
- Set OPENAI_API_KEY for AI features. The shared Responses client defaults to gpt-6.2-astra. RESEARCH_OPENAI_MODEL takes precedence if set. Manual rules and previews work without a key.
- Update rules sends instructions and the current editable rules. Explain sends the selected source and its saved filters on confirmation. AI report uses server-side counts, conditions, base name and date. The client requests store=false. Saved prompts stay in the browser. Preview handles are process-local and temporary.

Run the tests on the same Linux environment as the strategy worker with python -m unittest -v test_strategy_builder.
