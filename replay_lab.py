"""Read-only public historical replay. Does not import the trading worker."""
import argparse
import json
import time
import requests
from strategy_lab import BARS, M15, replay, excursions, realistic_rr


def analyze(rows, opened, closed, direction, entry, stop):
    bucket = opened//M15*M15
    prior = [r for r in rows if r[0] < bucket]
    future = [r for r in rows if bucket+M15 <= r[0] < bucket+(BARS+1)*M15]
    if (len(prior) < 193 or not future or future[0][0] != bucket+M15
            or any(b[0]-a[0]!=M15 for a,b in zip(rows,rows[1:]))):
        raise ValueError('Missing closed candles')
    atr = sum(max(b[2],a[4])-min(b[3],a[4]) for a,b in zip(prior[-15:],prior[-14:]))/14
    return dict(actual_full_bars=excursions(rows,opened,closed,direction,entry,stop),
                room=realistic_rr(prior,direction,entry,stop,atr),
                next_open=future[0][1], shadow=replay(future,direction,stop))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('symbol')
    parser.add_argument('direction',choices=('LONG','SHORT'))
    parser.add_argument('opened',type=int)
    parser.add_argument('closed',type=int)
    parser.add_argument('entry',type=float)
    parser.add_argument('stop',type=float)
    a = parser.parse_args()
    bucket = a.opened//M15*M15
    end = max(bucket+(BARS+1)*M15, a.closed//M15*M15)
    start = bucket-193*M15
    if end > time.time()*1000 or end-start > 500*M15 or a.closed <= a.opened:
        parser.error('Require a complete historical window, at most 500 bars')
    res = requests.get('https://api.bybit.com/v5/market/kline',timeout=10,
                       params=dict(category='linear',symbol=a.symbol,interval='15',
                                   start=start,end=end-1,limit=500))
    res.raise_for_status()
    payload = res.json()
    if payload['retCode'] or payload['result']['symbol'] != a.symbol:
        raise ValueError('History unavailable')
    rows = sorted([[int(r[0]),*map(float,r[1:6])] for r in payload['result']['list']])
    if not rows or rows[0][0]!=start or rows[-1][0]!=end-M15:
        raise ValueError('Truncated series')
    print(json.dumps(analyze(rows,a.opened,a.closed,a.direction,a.entry,a.stop)))
