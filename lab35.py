"""Secondary M1 studies, using only the already validated V28 in-memory window."""
from collections import Counter
from pathlib import Path
import math
from edge34 import reader
from paths34 import HOLD, path, stats
from replay28 import entries


def study(rows,side,stop,ctx,rates):
    sign = {'LONG':1,'SHORT':-1}[side]
    entry = rows[0][1]
    risk = sign*(entry-stop)
    atr = ctx['atr']
    if risk<=0 or not math.isfinite(risk+atr) or atr<=0:
        raise ValueError('risk')
    a = {f'base{k}':path(rows,0,sign,stop,k,rates) for k in (3,5)}
    f = ctx.get('entry21') or {}
    if f.get('asof')==rows[0][0]-900000 and f.get('confirmed') is True:
        a['sweep3'] = a['base3']
    distance = min(risk*1.5,max(risk*.75,atr*1.5))
    a['atr3'] = path(rows,0,sign,entry-sign*distance,3,rates)
    for mode,i in entries(rows,sign,stop,atr):
        if mode!='confirm' or sign*(rows[i][1]-stop)<=0:
            continue
        for k in (3,5):
            a[f'select{k}'] = a[f'base{k}']
            a[f'm5_{k}'] = path(rows,i,sign,stop,k,rates)
        level = max(sign*b[2 if sign>0 else 3] for b in rows[i-10:i-5])*sign
        if sign*(level-stop)>0 and sign*(rows[i][1]-level)>0:
            for j in range(i,i+15):
                worst = rows[j][3 if sign>0 else 2]
                if sign*(level-worst)>=level*.0001:
                    a['limit3'] = path(rows,j,sign,stop,3,rates,limit=level)
                    break
        break
    return a


def compare(cache):
    last,rows = {},[]
    for key in sorted(cache,key=lambda k:(k[3],k[:3])):
        symbol,_,side,t = key
        if t<last.get(symbol,-HOLD)+HOLD:
            continue
        last[symbol] = t
        rows.append((t,symbol,(cache[key] or {}).get('v35')))
    valid = [x for x in rows if x[2]]
    result = {}
    for key in ('base3','base5','sweep3','select3','m5_3','select5','m5_5','limit3','atr3'):
        a = stats([(t,s,x.get(key)) for t,s,x in valid])
        result[key] = {k:a[k] for k in ('n','trade','per','stress','dd','wins')}
    return dict(n=len(valid),excluded=len(rows)-len(valid),arms=result)


def losses(ledger):
    with reader(Path(ledger)) as db:
        data = db.execute("""SELECT symbol,direction,opened_ms,pnl,initial_risk,mae_r,mfe_r,observations
            FROM trades WHERE confirmed=1 AND status IN ('WIN','LOSS','FLAT')
            AND length(order_id)>0 AND order_id NOT LIKE 'VIRTUAL_%'
            ORDER BY opened_ms DESC LIMIT 100""").fetchall()
    counts,rows = Counter(),[]
    for symbol,side,t,pnl,risk,mae,mfe,n in data:
        if pnl is None or pnl>=0:
            continue
        label = 'unknown' if not n or mfe is None else 'one' if mfe>=1 else 'half' if mfe>=.5 else 'small'
        counts[label] += 1
        rows.append(dict(symbol=symbol,side=side,t=t,net=round(pnl,4),
            r=round(pnl/risk,3) if risk and risk>0 else None,mae=mae,mfe=mfe,n=n))
    return dict(counts=dict(counts),rows=rows)
