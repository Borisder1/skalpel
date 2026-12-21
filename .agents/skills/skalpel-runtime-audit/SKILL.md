---
name: skalpel-runtime-audit
description: Audit SKALPEL V18 Python scanner coverage, public Bybit throttling, M15 previews and Demo execution from Render logs.
---

# Read-only SKALPEL audit

1. Compare the live worker deploy SHA with GitHub main. Bound the UTC window by deploy and restart times. Report local time zone. Collect all SCAN_DIAG pages, deduplicate log IDs, flag truncated JSON and gaps.
2. Sum selected, fresh, evaluated, pattern, unique, setups and score_pass separately. Report unique evaluated (symbol, bucket) and counts by side, regime and level. Repeated scans are correlated. Validate outcome counts against selected. Report healthy cycles separately.
3. Divide BYBIT_10006_EMPTY counts in requests by sum of transport.requests. Count DEFERRED separately. Attribute STALE, ROLLOVER and BTC_DATA to data quality. Compare H4 boundaries with ordinary cycles. Check whether the next scan recovers and whether rotation drops affected symbols.
4. Use deltas of cumulative preview_confirmed and preview_checked within one process. Exclude unresolved previews. Do not trade on a forming candle.
5. For builds emitting BYBIT_DEMO_EVENT, group by symbol, direction and opened_ms. Check for duplicate or unmatched records. Entry means positive filled quantity. Only closed events carry matched PnL. Reconcile against Demo closed PnL before reporting account results. Never mix virtual trades with exchange outcomes or expose keys.
6. Compare equal windows before and after each change. Initial monitoring targets are coverage >=99%, throttle responses <0.1%, and zero stale entries. Report scan latency and missing confirmations alongside rates. Test one gate at a time on closed candles with costs, holdout periods and drawdown. Keep diagnostics separate from trading decisions.

Run isolated regression tests in a scratch checkout without credentials or production data.

    python -m unittest verify_v17_1 verify_v17_2 test_v18 test_v181 test_v182
