# Trend / Moving-Average Strategy Audit

Eleven EMA strategies, one engine, real costs. Five come from two YouTube channels (Codetrading and Quant Tactics), each rebuilt from what its video showed. One is a control built without the flaws they share, with its parameters and pass rule written down before the first run. Four are challengers that ask a different question under the same rules.

- 7 USD majors, one position at a time ("Global Lock" portfolio), about 10 years of data (the two scalpers, 3 years)
- next-bar-open fills, measured spread, slippage and commission (`EXECUTION_MODE = "production"`)
- 1% risk per trade, a ruin floor, random-entry baselines, a holdout and bootstrap checks

**Video:** coming soon (the link is added here when it is published).

## Headline

The control strategy (Strategy 6) failed its own pass rule, written before the first run. At least 100 trades and a net profit factor above 1 passed. Entries beating random and a positive last two years did not.

- 194 trades over ten years, win rate 35.6%, **+5.9%** with the default pair order (the mean across eight pair orders is +3.3%, range −0.7% to +5.9%)
- expectancy +0.039 R per trade, 95% month-clustered bootstrap interval [−0.144, +0.241], which includes zero
- last two years (nothing refitted): 39 trades, −0.163 R
- with the control's own exit, 30 of 100 random-entry versions were also profitable (p = 0.24)
- fill assumption check: filling at the entry candle's midpoint instead of the next open gives −7.2%; with no costs at all it gives +16.7%

| Strategy | Source | Return |
|---|---|---|
| 1a, 1b scalper (RSI, ADX, EMA; M5, M15) | Codetrading | −99.0%, −99.0% |
| 2 MACD with the 200 EMA pullback | Codetrading | −56.8% |
| 3 triple EMA 34/55/200 | Quant Tactics | −23.3% |
| 4 EMA(200) plus MACD momentum | Quant Tactics | −28.0% |
| 5 ribbon 5/8/13 with H4 and parabolic SAR | Quant Tactics | −38.8% |
| 6 control | built by me | +5.9% |
| 7a stretch fade, 7b slope-gated pullback, 7c ribbon squeeze release, 7d daily EMA(200) trend | built by me | −96.4%, −53.6%, −1.4%, −3.4% |

Read it as: no demonstrated edge, for these implementations, on these instruments, under this cost model. It is not a claim that moving averages never work. The notebook's "What this test cannot show" section lists the limits.

Every number the video quotes is printed in the **Findings + receipts** cell (Section 15).

## Run it

```bash
cd audits/trend-ma-audit
pip install -r requirements.txt
cp .env.example .env        # fill in your OANDA practice token and account id
jupyter lab Trend_MA_Strategy_Framework.ipynb
```

You need a free OANDA practice account for the API token and account id; practice data is enough.

**Data is not included.** The notebook downloads price history through OANDA's API and caches it to `data_cache/` on your machine (git-ignored). Results depend on the data window, so yours can differ slightly from the saved run, whose outputs are visible in the notebook. The saved run used Python 3.14.

`quantstack_viz.py` (next to the notebook) draws the signal clips and checks the signals; Section 16 uses it.

To run a different strategy, set `ACTIVE_VARIANT` in Section 9d. To compare all eleven, use `run_all_strategies()` (Section 9a).

## Credits

Strategies 1 and 2 are from Codetrading; strategies 3, 4 and 5 are from Quant Tactics. This repository contains my audit framework, not their code. Quant Tactics' code is behind a paywall, so strategies 3 to 5 were rebuilt from the rules spoken in the videos, and the values I had to guess are listed in the notebook's title cell.

## Corrections log

_None yet._

## Notes

The "Video Notes" section at the end is my working notes: claims, each paired with the receipt that backs it.
