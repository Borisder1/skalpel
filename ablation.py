"""Offline paired Racer core experiments. No exchange client or order path."""
import argparse
import pandas as pd
from data_fetcher import load_csv, resample_to_htf
from racer_core import analyze_racer
from racer_engine import RacerEngine
from run_backtest import racer_config


def compare(df, config, splits=3):
    if splits < 1 or len(df) < 500 + splits:
        raise ValueError("Provide 500 warmup candles plus test folds")
    if not df.timestamp.diff().dropna().eq(pd.Timedelta(minutes=15)).all():
        raise ValueError("Need contiguous M15 UTC bars")
    htf = resample_to_htf(df, "4h")
    output = []
    for omit in (None, 'ADX', 'VOL', 'FVG', 'RANGE', 'EXTENSION'):
        bars = analyze_racer(df, htf, config, omit=omit)
        for fold in range(splits):
            start = 500 + (len(df)-500)*fold//splits
            end = 500 + (len(df)-500)*(fold+1)//splits
            engine = RacerEngine(config)
            stats = engine.run(bars[start:end], symbol="CSV")
            returns = [t.pnl_cash / (t.risk*t.qty_total) for t in engine.trades]
            output.append(dict(omit=omit or "BASE", fold=fold+1,
                               candidates=sum(b.setup.valid and b.setup.born_bar == b.i
                                              for b in bars[start:end]),
                               longs=sum(t.direction=="Long" for t in engine.trades),
                               expectancy_R=sum(returns)/len(returns) if returns else None,
                               **stats))
    return pd.DataFrame(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv")
    parser.add_argument("--fee-bps", type=float, required=True)
    parser.add_argument("--slippage-bps", type=float, required=True)
    args = parser.parse_args()
    cfg = racer_config(10000)
    cfg.update(fee_bps=args.fee_bps, slippage_bps=args.slippage_bps)
    print(compare(load_csv(args.csv), cfg).to_csv(index=False), end="")
