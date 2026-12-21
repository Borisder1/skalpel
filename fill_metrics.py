"""Price distances in R before fees. Never used to authorize an order."""
import math


def geometry(direction, entry, sl, tp1, tp2):
    sign = {"LONG": 1, "SHORT": -1}[direction]
    entry, sl, tp1, tp2 = map(float, (entry, sl, tp1, tp2))
    unit = sign * (entry - sl)
    if not all(map(math.isfinite, (entry, sl, tp1, tp2))) or min(entry, sl, tp1, tp2, unit) <= 0:
        raise ValueError("Invalid stop or price")
    return unit, sign * (tp1 - entry) / unit, sign * (tp2 - entry) / unit


def fill_metrics(data, price):
    """Old intents may lack plan metadata. Never interrupt reconciliation."""
    try:
        direction = data["direction"]
        args = data["sl"], data["tp1"], data["tp2"]
        _, a, b = geometry(direction, price, *args)
        result = dict(fill_tp1_r=a, fill_tp2_r=b)
        snap = data.get("factors_snapshot") or {}
        plan = snap.get("_planned_entry")
        quote = snap.get("_entry_quote")
        sign = 1 if direction == "LONG" else -1
        if quote and float(quote) > 0:
            result["quote_to_fill_bps"] = sign * (price / float(quote) - 1) * 10000
        if plan:
            _, c, d = geometry(direction, plan, snap.get("_planned_sl", args[0]), *args[1:])
            result.update(plan_tp1_r=c, plan_tp2_r=d,
                          adverse_bps=sign * (price / float(plan) - 1) * 10000)
        return {k: round(v, 5) for k, v in result.items() if math.isfinite(v)}
    except (KeyError, ValueError, TypeError, AttributeError, ArithmeticError):
        return {}
