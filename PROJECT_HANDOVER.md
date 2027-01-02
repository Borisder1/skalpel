# SKALPEL · Continuation guide

Start with [V39](V39.md), [V38](V38.md), [V37](V37.md), [V36](V36.md), [V35](V35.md), [V34](V34.md), [V33](V33.md), [V32](V32.md) and [V31.1](V31_1.md). Check GitHub main and the actual Render worker commit before assuming a version is running. This repository is public. Keep personal data, account figures, private logs, credentials, service identifiers and database files outside it.

## Execution and research

- bybit_bot.py runs the scanner and the existing Bybit Demo policy. demo_monitor.py supervises positions. Review execution.py and fx_demo.py before any proposed execution change. Real funds are outside the scope of this project.
- async_scanner.py, market_transport.py and public31.py handle public requests. strategy_diagnostics.py records one outcome per selected symbol. New entries use closed data. kline30.py and close33.py keep the stream comparison separate from decisions.
- research194.py runs research jobs. forecast32.py owns the hourly journal. direction32.py generates forecasts. paired33.py and xrp33.py compare models. tape29.py reads public data. demo32.py verifies closed trades over the two V32 read-only Demo routes.
- telegram25.py and the view modules serve the owner privately. Use /v39, /loss39, /flow39, /events39, /v38, /compare38, /news38, /cross38, /api38, /manual, /v37, /v36, /grid36, /m536, /v35, /m535, /loss35, /v34, /rs34, /fx34, /v33, /audit32, /edge32, /api31 and /api33. Preserve the existing calendar guards and FX limits, one position and up to 10 USDT of planned risk. Keep new signals research-only. The paused web panel is outside the runtime path.

## Release checklist

1. Check main, the current worker deploy, any intervening changes, disk attachment and open Demo supervision. Keep trade rules and new research separate. A merge to main can restart the worker with its existing disk.
2. Run `python -m unittest discover` and `python -m unittest verify_v17_1 verify_v17_2` in an isolated checkout with no credentials. Some legacy test imports also require Flask and mplfinance for offline discovery. Inspect code and the versioned release notes before merging.
3. Match the deployed commit with main, wait for live and verify the supervisor, FX_MODE, TG25_READY, SCAN_DIAG, DEMO32 and V33 observations, EDGE34, FX34, REPLAY35, LAB35, LOSS35, SWEEP36, GRID36 and M536. Check memory, errors, clock, account sync and pending data. Keep separate restart windows for cumulative counters.
4. For a scanner audit collect every SCAN_DIAG page, deduplicate IDs and check totals against MARKET_IO and HTTP31. Count repeated scans separately from distinct symbol and candle pairs. Compare first-batch coverage, time to recover all missed symbols and error 10006 per actual request. A full batch after radar rotation does not prove complete recovery.
5. Keep Demo fills, hypothetical signals and forecasts separate. Check directional correctness and net after friction on identical opportunities. Inspect missing coverage and stress. Do not use a model score as an order permission.

## Next checks

- Review several H4 boundaries and the share of matches on both H1 and ordinary M15. Investigate every candle discrepancy before considering any alternative source.
- Inspect /ab33 and /fx33 per pair. Respect both predeclared XRP windows. Continue monitoring the existing /v31 trial separately.
- Separate funding from other unexplained differences in the Demo audit only with evidence that links each cash flow. Do not infer funding by subtraction.
- At each release record assumptions, known limitations, validation steps and the rollback commit in a versioned note. Keep the current private operational snapshot separate from the public guide.
