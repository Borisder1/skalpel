"""Research only. Historical Racer signals, not exchange fills or historical AI decisions."""
from collections import Counter
import math
import pandas as pd

from adaptive_filters import AdaptiveFilterManager
from minute_lab import path
from racer_core import analyze_racer, calc_key_zones
from replay194 import _validated
from strategy_diagnostics import M15, H4, policy, required_volume
from strategy_lab import summarize

COLUMNS = ['timestamp','open','high','low','close','volume']
# name, risk distance multiplier, first cut, TP1, TP2
EXITS = [('base',1.,1.65,3.,4.8),('early',1.,1.25,3.,4.8),
         ('wide',1.2,1.65,3.,4.8),('near',1.,1.65,2.5,3.8)]
HOLD = 24


def frame(rows):
    df = pd.DataFrame(rows,columns=COLUMNS)
    df.timestamp = pd.to_datetime(df.timestamp,unit='ms')
    return df


def higher(df):
    g = df.set_index('timestamp').resample('4h')
    candles = g.agg(dict(open='first',high='max',low='min',close='last',volume='sum'))
    return candles[g.size()==16].reset_index()


def assess(i, states, df, htf, btc, cfg):
    setup = states[i-1].setup
    birth = states[setup.born_bar]
    s = setup.dir
    adx,vol,atr = birth.adx,birth.rel_vol,birth.atr
    gap = birth.bull_size if s==1 else birth.bear_size
    if not all(math.isfinite(x) for x in (adx,vol,atr,gap,birth.adx_threshold,setup.sl,setup.tp1)) or atr<=0:
        return 'invalid',None
    if (adx<birth.adx_threshold or vol<required_volume(setup.setup_type,cfg['vol_multiplier_min'])
            or gap<cfg['fvg_min_size']):
        return 'runtime',None
    bar = df.iloc[i]
    p = float(bar.open)
    if s*(p-setup.sl)<=0 or s*(setup.tp1-p)<=0 or s*(p-birth.c)>.65*atr:
        return 'price',None
    c = df.close
    if abs(c.iloc[i-1]/c.iloc[i-81]-1)>.30:
        return 'exhaustion',None
    if s*(c.iloc[i-1]/c.iloc[i-5]-btc[i-1][4]/btc[i-5][4])<-.015:
        return 'relative',None
    hour = bar.timestamp.hour
    if not 3<=hour<18:
        return 'virtual',None
    # Match the live matrix convention. Markers contain only the known opening tick.
    def marked(source,stamp):
        marker = pd.DataFrame([[stamp,p,p,p,p,0]],columns=COLUMNS)
        return pd.concat([source,marker],ignore_index=True)
    boundary = bar.timestamp.floor('4h')
    z = calc_key_zones(marked(df.iloc[i-499:i],bar.timestamp),
                       marked(htf[htf.timestamp<boundary].tail(109),boundary),p,atr)
    wall = 'res' if s==1 else 'sup'
    dist = z['dist_to_'+wall+'_atr']
    votes = z['mtf_bull_count' if s==1 else 'mtf_bear_count']
    limit = 72 if adx>=25 and vol>=1.25 else 64
    if not all(math.isfinite(x) for x in (dist,z['rsi'],z['range_pct'],votes)):
        return 'invalid',None
    if (s*(z['rsi']-50)>17 or dist<.65 or votes<3 or s*(z['range_pct']-50)>limit-50
            or z['reversal_signal']==('BEARISH_CHOCH' if s==1 else 'BULLISH_CHOCH')):
        return 'zone',None
    if hour<7 and (adx<18 or vol<.85 or votes<4):
        return 'asia',None
    if s<0 and (adx<18 or vol<.8 or votes<4):
        return 'short',None
    raw = s*(p-setup.sl)
    floor = max(atr*.85,p*.0062)
    unit = max(floor,min(raw,atr*1.65))
    if raw>1.72*atr or (dist*atr/unit<2.2 and z[wall+'_touches']>=2 and adx<26):
        return 'stop',None
    return 'accepted',(s,p,unit)


def compare(events, split):
    """Fixed paired exit variants. Historical holdout never chooses the variant."""
    def stats(group,name):
        vals = [r[name]['budget_r'] for _,r in group]
        return dict(summarize(vals),ambiguous=sum(bool(r[name]['ambiguous']) for _,r in group)) if vals else dict(n=0)
    train = [(i,r) for i,r in events if i+HOLD<=split]
    test = [(i,r) for i,r in events if i>=split]
    return {name:dict(train=stats(train,name),test=stats(test,name)) for name,*_ in EXITS}


def run(rows, btc_rows, config, level=2, *, paired=None):
    bars,btc = _validated(rows),_validated(btc_rows)
    if len(bars)<1800 or len(bars)!=len(btc) or bars[0][0]!=btc[0][0]:
        raise ValueError('aligned M15 history required')
    df = frame(bars)
    htf = higher(df)
    ladder = AdaptiveFilterManager.LADDER[level]
    cfg = policy(config,ladder)
    states = analyze_racer(df,htf,cfg)
    if paired is not None:
        from history21 import compare as compare_entries
        paired.update(compare_entries(bars,states))
    counts, events, seen = Counter(), [], set()
    first = 1760
    split = first + (len(bars)-first)*7//10
    free = first
    for i in range(first,len(bars)-HOLD+1):
        a = states[i-1].setup
        if not a.valid or a.born_bar in seen or not 0<=i-1-a.born_bar<=3:
            continue
        seen.add(a.born_bar)
        if i<free:
            counts['overlap']+=1
            continue
        reason,trade = assess(i,states,df,htf,btc,cfg)
        counts[reason]+=1
        if trade:
            s,p,unit = trade
            future = [row[:5] for row in bars[i:i+HOLD]]
            variants = {name:path(future,s,p,p-s*unit*mult,be,{},tp1,tp2)
                        for name,mult,be,tp1,tp2 in EXITS}
            events.append((i,variants))
            free = i+HOLD
    return dict(level=ladder['label'],bars=len(bars),births=len(seen),gates=dict(counts),
                split_ms=bars[split][0],exits=compare(events,split),funding=False)
