"""Serialized research jobs. No exchange client is passed to the child."""
from contextlib import closing
from pathlib import Path
import json
import os
import sqlite3
import re
import subprocess
import sys
import time
import threading
from statistics import median

from replay194 import STEP
from engine24 import frame
from history21 import UNIVERSE


def compute(rows,fx,start281=None):
    result=subprocess.run([sys.executable,'-B',str(Path(__file__).with_name('engine24.py'))],
                          input=json.dumps(dict(rows=rows,fx=fx,start281=start281),allow_nan=False),text=True,
                          capture_output=True,timeout=90,check=True,
                          env={'PATH':os.defpath,'PYTHONNOUSERSITE':'1'})
    return json.loads(result.stdout)


def history(root,symbol,fx):
    file=root/('fx23.db' if fx else 'archive21.db')
    key='sym' if fx else 'symbol'
    with closing(sqlite3.connect(file.resolve().as_uri()+'?mode=ro',uri=True,timeout=.25)) as db:
        data=db.execute(f'SELECT t,o,h,l,c,v FROM bars WHERE {key}=? ORDER BY t DESC LIMIT 11000',
                        (symbol,)).fetchall()
    for i in range(1,len(data)):
        if data[i-1][0]-data[i][0]!=STEP:
            data=data[:i]
            break
    data.reverse()
    return data


def estimate(trades):
    rates=[]
    for t in trades:
        if t.get('fee') is None or t.get('symbol','').split('/')[0] in ('EURUSD','GBPUSD','USDJPY'):
            continue
        try:
            bps=5000*float(t['fee'])/(float(t['entry_price'])*float(t['initial_qty']))
            if 0<bps<100:
                rates.append(bps)
        except (KeyError,ValueError,TypeError,ZeroDivisionError):
            continue
    return dict(n=len(rates),bps=round(median(rates),4) if rates else None)


def publish(root,data):
    temp=root/'research24.tmp'
    temp.write_text(json.dumps(data,allow_nan=False))
    temp.replace(root/'research24.json')


def screen(candles,now):
    # A single closed M15 per symbol. No account or strategy settings.
    end=now//STEP*STEP
    records={}
    for symbol,bars in candles.items():
        name=symbol.split(':')[0].replace('/','')
        if not re.fullmatch('[A-Z0-9]{2,28}USDT',name):
            continue
        try:
            rows=[r for r in bars if r[0]+STEP<=end][-50:]
            if len(rows)<50 or rows[-1][0]+STEP!=end:
                continue
            from replay194 import _validated
            f=frame(_validated(rows),49)
            records[name]=dict(regime=f['regime'],signals=f['signals'],rv=round(f['rv'],3))
        except (ValueError,TypeError,IndexError):
            continue
    return dict(end=end,items=records)


def launch_boundary(root,now):
    # Never backdate a prospective series or silently replace a corrupted marker.
    marker=root/'start281'
    try:
        with marker.open('x') as out:
            out.write(str((now//STEP+1)*STEP))
    except FileExistsError:
        pass
    start=int(marker.read_text())
    if start<=0 or start%STEP or start>now+STEP:
        raise ValueError('invalid forward marker')
    return start


def batch(root,now,cache):
    import study281
    try:
        start=launch_boundary(root,now)
    except (ValueError,OSError) as exc:
        print('BOUNDARY281_SKIP',type(exc).__name__,flush=True)
        start=None
    changed=False
    source=json.loads((root/'research194.json').read_text())
    fx=source.get('CATALOG23',{}).get('data',{}).get('symbols',[])
    report={'utc':now,'fx':fx,'research':{},'status':{},'fee':estimate(
        source.get('DEMO20',{}).get('data',{}).get('trades',[]))}
    for symbol in [*fx,*UNIVERSE]:
        try:
            is_fx=symbol in fx
            # Retry missing histories without rereading completed 11k-bar series every 2 min.
            previous = cache.get(symbol)
            if (previous and len(previous)==4 and previous[0][0]==now//86400000
                    and 0<=now-previous[3]<STEP):
                report['research'][symbol]=previous[1]
                report['status'][symbol]=previous[2]
                continue
            rows=history(root,symbol,is_fx)
            if len(rows)<400 or rows[-1][0]+STEP>now:
                raise ValueError('history')
            key=(now//86400000,len(rows)//1000,(rows[-1][0]+STEP)//86400000,start)
            if cache.get(symbol,(None,))[0]!=key:
                cached=compute(rows,is_fx,start)
                changed=True
                cache[symbol]=(key,cached)
                slim=dict(cached,local_ml={k:v for k,v in cached.get('local_ml',{}).items() if k!='research281'})
                print('FACTORY24',symbol,json.dumps(slim),flush=True)
                study=cached.get('local_ml',{}).get('research281')
                if study:
                    short={k:[r['n'],r['mean'],r['double']] for k,r in study['parts']['recent'].items()}
                    print('STUDY281',symbol,study['end'],study['fresh'],json.dumps(short),flush=True)
                time.sleep(1)
            report['research'][symbol]=cache[symbol][1]
            report['status'][symbol]=dict(bars=len(rows),end=rows[-1][0]+STEP,
                                            regime=frame(rows,len(rows)-1,STEP,is_fx)['regime'])
            cache[symbol]=(key,report['research'][symbol],report['status'][symbol],now)
        except Exception as exc:
            report['status'][symbol]=dict(error=type(exc).__name__)
            print('FACTORY24_SKIP',symbol,type(exc).__name__,flush=True)
    if report['research']:
        if start is not None:
            report['study281']=study281.group(report,start)
            if changed:
                for label,g in report['study281']['groups'].items():
                    print('POOL281',label,start,g['count'],json.dumps(g['parts']['recent']),flush=True)
                    print('FORWARD281',label,start,g['fresh'],json.dumps(g['parts']['forward']),flush=True)
                    print('SPLITS281',label,json.dumps({k:[g['parts'][j][k]['mean'] for j in
                          ('first','middle','recent')] for k in study281.RULES}),flush=True)
        publish(root,report)
        print('BATCH24',len(report['research']),len(report['status']),flush=True)
    return report


def run(root):
    cache={}
    time.sleep(60)
    while True:
        try:
            data=batch(root,int(time.time()*1000),cache)
            delay=900 if data['fx'] and len(data['research'])==len(data['status']) else 120
        except Exception as exc:
            print('BATCH24_SKIP',type(exc).__name__,flush=True)
            delay=120
        time.sleep(delay)


def start(root):
    threading.Thread(target=run,args=(Path(root),),daemon=True,name='factory24').start()
