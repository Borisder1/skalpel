"""Read-only SKALPEL Demo report. Does not import the bot or connect to Bybit."""
import argparse
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import sqlite3
from statistics import mean


def number(value):
    return isinstance(value, (int,float)) and math.isfinite(value)


def describe(items):
    amounts = [t["pnl"] for t in items]
    gains = sum(x for x in amounts if x > 0)
    losses = -sum(x for x in amounts if x < 0)
    rs = [t["pnl"]/t["initial_risk"] for t in items
          if number(t["initial_risk"]) and t["initial_risk"] > 0]
    seen = [t for t in items if (t["observations"] or 0) > 0 and
            number(t["mae_r"]) and number(t["mfe_r"])]
    return dict(n=len(items), net=round(sum(amounts),4),
                win_pct=round(100*sum(x>0 for x in amounts)/len(items),2) if items else None,
                profit_factor=round(gains/losses,3) if losses else None,
                r_count=len(rs), expectancy_r=round(mean(rs),4) if rs else None,
                observed=len(seen),
                avg_mae=round(mean(t["mae_r"] for t in seen),3) if seen else None,
                avg_mfe=round(mean(t["mfe_r"] for t in seen),3) if seen else None,
                reached={str(level):sum(t["mfe_r"]>=level for t in seen)
                         for level in (1.65,2.3,3.0,4.8)},
                positive_move_nonprofit=sum(t["mfe_r"]>=1.65 and t["pnl"]<=0 for t in seen))


def load(path, since=None):
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True)) as c:
        c.row_factory=sqlite3.Row
        c.execute("PRAGMA query_only=ON")
        rows=c.execute("""SELECT symbol,direction,status,pnl,initial_risk,mae_r,mfe_r,
            observations,opened_ms,factors_snapshot,confirmed FROM trades
            WHERE ((confirmed=1 AND status IN ('WIN','LOSS','FLAT')) OR
                   (status IN ('VIRTUAL_WIN','VIRTUAL_LOSS','VIRTUAL_FLAT') AND initial_risk>0))
            AND opened_ms IS NOT NULL AND opened_ms>=? ORDER BY id""",(since or 0,)).fetchall()
    result={}
    for bucket in ("demo","virtual"):
        groups={key:defaultdict(list) for key in ("pattern","symbol","side","session_utc","regime")}
        trades=[]
        skipped=0
        for row in rows:
            if row["status"].startswith("VIRTUAL_") != (bucket=="virtual"):
                continue
            if not number(row["pnl"]) or not number(row["opened_ms"]):
                skipped+=1
                continue
            try:
                meta=json.loads(row["factors_snapshot"] or "{}")
            except (TypeError,ValueError,UnicodeError):
                meta={}
            if not isinstance(meta,dict):
                meta={}
            hour=datetime.fromtimestamp(row["opened_ms"]/1000,timezone.utc).hour
            trades.append(row)
            labels=(meta.get("_setup_type"),row["symbol"],row["direction"],
                    "03-18" if 3<=hour<18 else "18-03",meta.get("_btc_regime"))
            for table,label in zip(groups.values(),labels):
                table[str(label or "unknown")].append(row)
        result[bucket]={"total":describe(trades),"invalid":skipped,
                        "groups":{k:{name:describe(items) for name,items in table.items()}
                                  for k,table in groups.items()}}
    return result


def display(data):
    for bucket,report in data.items():
        total=report["total"]
        print("\n"+("BYBIT DEMO / ПІДТВЕРДЖЕНО" if bucket=="demo" else "ВІРТУАЛЬНІ / СИМУЛЯЦІЯ"))
        if report["invalid"]:
            print("Пропущено пошкоджених записів", report["invalid"])
        if not total["n"]:
            print("Немає закритих угод із потрібними даними.")
            continue
        def line(name,row):
            values=[row[k] for k in ("n","net","win_pct","profit_factor","expectancy_r","r_count","avg_mae","avg_mfe","observed")]
            print(" | ".join([str(name).replace("\n"," ")] + ["—" if v is None else str(v) for v in values]))
        print("Група | N | USD | Win % | PF | E[R] | N(R) | MAE | MFE | N(ціни)")
        line("Всього",total)
        if total["observed"]:
            print("Зафіксовано рух ціни від входу, кількість із",total["observed"])
            for level,n in total["reached"].items():
                print(f"  ≥{level}R  {n} ({100*n/total['observed']:.1f}%)")
            print("Досягли 1.65R, закрилися з PnL ≤ 0:",total["positive_move_nonprofit"])
        for key,table in report["groups"].items():
            print(key)
            for name in sorted(table,key=lambda k:(-table[k]["n"],k)):
                line(name,table[name])
    print("\nE[R] = PnL / початковий ризик у USD, усереднено за угодами.")
    print("MAE/MFE враховують лише спостережені ціни у відстанях до початкового SL.")
    print("Дотик ціни не підтверджує виконання. PF без збитків не визначений.")
    print("Віртуальні входи можуть мати інші фільтри. Порівняння сесій лише описове.")


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--since",help="UTC opening date YYYY-MM-DD")
    parser.add_argument("--json",action="store_true")
    args=parser.parse_args()
    base=Path("/data") if Path("/data").is_dir() else Path(__file__).parent
    try:
        start=int(datetime.strptime(args.since,"%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()*1000) if args.since else None
        report=load(base/"skalpel_demo_v172.db",start)
    except (ValueError,sqlite3.Error) as error:
        parser.error(str(error))
    if args.json:
        print(json.dumps(report,ensure_ascii=False,allow_nan=False))
    else:
        display(report)
