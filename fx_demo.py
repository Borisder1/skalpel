"""One FX position across the Demo account. Called under the bot's order lock."""
import math
import time

import execution
import forex_lab as fx

HOST = "https://api-demo.bybit.com"


def enabled(ex, cfg):
    return (cfg.get("fx_demo") is True and cfg.get("use_demo") is True
            and cfg.get("dry_run") is False and cfg.get("require_confirmation") is False
            and cfg.get("base_url", "").rstrip("/") == HOST
            and ex.implode_hostname(ex.urls["api"]["private"]).rstrip("/") == HOST)


def check_account(ex, cfg, positions, orders, ledger):
    if not enabled(ex,cfg):
        return "DISABLED"
    for items in (positions,orders,ledger):
        if not isinstance(items,list):
            return "UNKNOWN"
        for item in items:
            sym = item["symbol"]
            if fx.is_fx(sym,ex.market(sym)["info"]):
                return "FX_BUSY"
    # Confirm the complete USDT snapshot, including symbols absent from the local cache.
    for call,field in ((ex.private_get_v5_position_list,"size"),
                       (ex.private_get_v5_order_realtime,None)):
        response = call(dict(category="linear",settleCoin="USDT",limit=50))
        result = response["result"]
        if str(response["retCode"]) != "0" or result.get("nextPageCursor") or not isinstance(result["list"],list):
            return "INCOMPLETE"
        for item in result["list"]:
            if field and float(item[field]) == 0:
                continue
            if ex.markets_by_id.get(item["symbol"]) is None:
                return "UNKNOWN_SYMBOL"
            if any(fx.is_fx(item["symbol"],m["info"]) for m in ex.markets_by_id[item["symbol"]]):
                return "FX_BUSY"
    return "CLEAR"


def enter(ex, cfg, info, rows, signal, budget, cap):
    if signal.get("shadow") or str(signal.get("pattern","")).startswith(("FX20_","FX21_")):
        return "RESEARCH_ONLY"
    if not enabled(ex,cfg) or signal["news"] != "CLEAR":
        return "DISABLED"
    raw = info["symbol"]
    fx.validate(info,raw)
    symbol = raw[:-4]+"/USDT:USDT"
    market = ex.market(symbol)
    fx.validate(market["info"],raw)
    if market["id"] != raw or float(market["contractSize"]) != 1 or not market["active"]:
        return "CONTRACT"
    sign = 1 if signal["side"] == "LONG" else -1
    exposure = sign if raw.startswith("USD") else -sign
    if not (0 <= signal["correlation"] <= 1 and math.isfinite(signal["usd_bps"])):
        return "INCOMPLETE"
    if signal["correlation"] >= .7 and exposure*signal["usd_bps"] < 0:
        return "USD_CONFLICT"
    if not (0 < budget <= 10 and 0 < cap <= 3000):
        return "BUDGET"
    quote = fx.public("tickers",dict(category="linear",symbol=raw))[0]
    now = int(time.time()*1000)
    if not 0 <= now-rows[-1][0] <= 180000:
        return "EXPIRED"
    reason,ctx = fx.plan(info,rows,quote,now,budget,cap,pattern=signal["pattern"])
    if not ctx or ctx["side"] != signal["side"]:
        return reason
    entry,stop = ctx["entry"],ctx["stop"]
    unit = abs(entry-stop)
    qty = float(ex.amount_to_precision(symbol,ctx["qty"]))
    tp1,tp2 = [float(ex.price_to_precision(symbol,entry+sign*unit*r)) for r in (3.,4.8)]
    if not (0 < qty <= ctx["qty"] and qty*(unit+.0015*entry) <= budget
            and qty*entry <= cap and min(stop,tp2)>0 and sign*(tp2-tp1)>0
            and sign*(tp1-entry)>0 and float(ex.price_to_precision(symbol,stop)) == stop):
        return "PRECISION"
    payload = dict(kind="entry",direction=ctx["side"],sl=stop,tp1=tp1,tp2=tp2,
                   fib=.5,sl_mult=.25,quant_score=None,
                   factors_snapshot=dict(_entry_quote=entry,fx_pattern=ctx["pattern"],
                                         usd_bps=signal["usd_bps"],correlation=signal["correlation"]))
    params = dict(timeInForce="IOC",stopLoss=ex.price_to_precision(symbol,stop),
                  takeProfit=ex.price_to_precision(symbol,tp2),tpslMode="Full",positionIdx=0)
    order = execution.submit(ex,symbol,"buy" if sign==1 else "sell",qty,payload,params,
                             limit_price=entry)
    return "FILLED" if order else "CHECK_LEDGER"
