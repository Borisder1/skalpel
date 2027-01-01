"""One bounded research worker. Reads M1 cache, never receives a trading client."""
from contextlib import closing
from collections import Counter,deque
from datetime import datetime,timezone
from pathlib import Path
import json
import math
import sqlite3
import threading
import time
import zlib

import replay28 as sim
import study29
import public31

BOOK=deque(maxlen=50)
MIN=60000


def book(ob,side,size):
    try:
        bid,ask=float(ob['bids'][0][0]),float(ob['asks'][0][0])
        if not (0<bid<=ask and size>0 and math.isfinite(bid+ask+size)):
            return
        sign=1 if side=='LONG' else -1
        top=ask if sign==1 else bid
        left=size
        cost=0.
        for level in ob['asks' if sign==1 else 'bids']:
            price,amount=map(float,level[:2])
            if not (price>0 and amount>=0 and math.isfinite(price+amount) and sign*(price-top)>=0):
                return
            used=min(left,amount)
            cost+=used*price
            left-=used
            if left<=1e-10:
                break
        BOOK.append((20000*(ask-bid)/(ask+bid),None if left>1e-10 else 1e4*sign*(cost/size/top-1)))
    except (TypeError,KeyError,ValueError,IndexError,ArithmeticError):
        return


def config(c):
    cap=min(float(c.get('max_trade_risk_usd',98)),105)
    return dict(trigger=float(c.get('be_trigger_rr',1.65)),age=int(c.get('max_position_age_seconds',21600))//60,
                risk=min(cap,float(c.get('allocated_capital_usd',30000))*float(c.get('risk_pct',.3))/100),
                cap=max(2500,cap*115),loss=float(c.get('max_position_loss_usd',112)),
                profit_pct=float(c.get('take_profit_pct_of_size',80)))


def rates(events):
    result={}
    for e in events:
        t,v=int(e['fundingRateTimestamp']),float(e['fundingRate'])
        if t in result and result[t]!=v:
            raise ValueError('funding')
        result[t]=v
    return result


def extension(symbol,start,end):
    from minute_lab import public,PACER
    if not symbol.endswith('/USDT:USDT') or not 0<end-start<=1000*MIN:
        raise ValueError('length')
    market=symbol.split('/')[0]+'USDT'
    data=public('kline',dict(symbol=market,category='linear',interval='1',start=start,end=end-1,limit=1000))
    rows=sorted([[int(r[0]),*map(float,r[1:5])] for r in data])
    sim.validate(rows,start)
    if len(rows)*MIN!=end-start or PACER.interval>.25 or PACER.pause>time.monotonic():
        raise ValueError('partial')
    events=public('funding/history',dict(symbol=market,category='linear',startTime=start,endTime=end-1,limit=50))
    if any(not start<=t<end for t in rates(events)):
        raise ValueError('rates')
    return rows,events


def load(file,fx,cfg,cache,now,allow):
    # Reuse completed calculations. Keep no unpacked histories between jobs.
    from market_transport import PACER
    with closing(sqlite3.connect(file.resolve().as_uri()+'?mode=ro',uri=True,timeout=.25)) as db:
        cursor=db.execute("""SELECT s.symbol,s.birth,s.start,s.side,s.stop,s.gate,s.context
            FROM samples s JOIN minute_cache m USING(symbol,start)
            ORDER BY s.start DESC,s.symbol,s.birth,s.side LIMIT 600""")
        jobs=cursor.fetchall()
    pending=[]
    active=set()
    counts=Counter()
    for symbol,birth,start,side,stop,gate,raw in jobs:
        key=(symbol,birth,side,start)
        active.add(key)
        if key in cache:
            if cache[key] and cache[key]['tail']:
                pending.append(key)
            continue
        if counts['batch']>=40:
            continue
        counts['batch']+=1
        try:
            with closing(sqlite3.connect(file.resolve().as_uri()+'?mode=ro',uri=True,timeout=.25)) as db:
                hit=db.execute('SELECT pack FROM minute_cache WHERE symbol=? AND start=?',(symbol,start)).fetchone()
            rows,events=json.loads(zlib.decompress(hit[0]))
            if len(rows)!=480 or rows[0][0]!=start or start+480*MIN>now:
                raise ValueError('time')
            ctx=json.loads(raw)
            ctx['yen']=symbol.startswith('USDJPY/')
            first=sim.run(rows,rates(events),ctx,side,stop,cfg,fx)
            f=ctx.get('entry21') or {}
            regime=f.get('regime') if f.get('asof')==start-15*MIN else None
            cache[key]=dict(start=start,side=side,gate31=gate,rs=ctx.get('rs281'),causes=sim.causes(ctx,gate),regime=regime,
                            arms=first,short=first,tail=any(x['open'] for x in first.values()))
            if not fx:
                try:
                    import lab35
                    cache[key]['v35']=lab35.study(rows,side,stop,ctx,rates(events))
                except Exception:
                    cache[key]['v35']=None
                try:
                    import sweep36
                    cache[key]['v36']=sweep36.m5_study(rows,side,stop,ctx,rates(events))
                except Exception:
                    cache[key]['v36']=None
                try:
                    cache[key]['observation']=study29.observation(ctx,start,side,symbol,stop,rows,first)
                except (TypeError,KeyError,ValueError,AttributeError,ArithmeticError):
                    cache[key]['observation']=None
            try:
                import stops30
                cache[key]['stop30']=stops30.sample(symbol,start,side,stop,ctx,regime,rows,rates(events),fx)
            except Exception:
                cache[key]['stop30']=None
            if cache[key]['tail']:
                pending.append(key)
        except (ValueError,KeyError,TypeError,IndexError,ArithmeticError,zlib.error):
            cache[key]=None
    for key in list(cache):
        if key not in active:
            del cache[key]
    # Persist only public price history, independent of the current simulation policy.
    if pending:
        with closing(sqlite3.connect(file.parent/'tails28.db',timeout=.25)) as tails:
            with tails:
                tails.execute("CREATE TABLE IF NOT EXISTS tail(sym,start,end,pack,PRIMARY KEY(sym,start,end))")
                tails.execute("DELETE FROM tail WHERE start<?",(now-7*86400000,))
            for key in reversed(pending):
                symbol,birth,side,start=key
                end=start+(3*cfg['age']+30)*MIN
                if end+5000>now or cache[key].get('retry',0)>now:
                    continue
                args=(symbol,start,end)
                saved=tails.execute('SELECT pack FROM tail WHERE sym=? AND start=? AND end=?',args).fetchone()
                try:
                    if saved:
                        tail,extra=json.loads(zlib.decompress(saved[0]))
                    elif (allow and not counts['fetch'] and PACER.interval<=.25 and
                          time.monotonic()-PACER.last_limit>300 and PACER.pause<=time.monotonic()):
                        counts['fetch']=1
                        tail,extra=extension(symbol,start+480*MIN,end)
                        with tails:
                            tails.execute('INSERT OR REPLACE INTO tail VALUES(?,?,?,?)',
                                          (*args,zlib.compress(json.dumps([tail,extra]).encode())))
                    else:
                        continue
                    with closing(sqlite3.connect(file.resolve().as_uri()+'?mode=ro',uri=True,timeout=.25)) as db:
                        pack,raw,stop=db.execute("""SELECT m.pack,s.context,s.stop FROM samples s
                            JOIN minute_cache m USING(symbol,start) WHERE s.symbol=? AND s.birth=?
                            AND s.side=? AND s.start=?""",key).fetchone()
                    rows,events=json.loads(zlib.decompress(pack))
                    ctx=json.loads(raw)
                    ctx['yen']=symbol.startswith('USDJPY/')
                    result=sim.run(rows+tail,rates(events+extra),ctx,side,stop,cfg,fx)
                    if any(v['open'] for v in result.values()):
                        raise ValueError('incomplete')
                    cache[key].update(arms=result,tail=False)
                except Exception as exc:
                    cache[key]['retry']=now+3600000
                    print('EXTEND28_SKIP',type(exc).__name__)
    records=[v for v in cache.values() if v]
    # All records before the first incomplete start form a closed cohort.
    cutoff=min((v['start'] for v in records if v['tail']),default=now)
    complete=[v for v in records if v['start']<cutoff]
    full=sim.summarize(complete,True)
    early=sim.summarize([dict(v,arms=v['short']) for v in records],False)
    return dict(rows=len(jobs),loaded=len(cache),invalid=len(cache)-len(records),
                pending=sum(v['tail'] for v in records),
                full=full,early=early,regimes=sim.regimes(complete),
                pairs=sim.paired(records),protection=sim.protection(records),rs=sim.relative_strength(records)),bool(counts['fetch'])


def worker(root,cfg,ledger=None):
    caches={'crypto':{},'fx':{}}
    due=time.monotonic()+120
    time.sleep(25)
    while True:
        try:
            report=dict(utc=datetime.now(timezone.utc).isoformat(timespec='seconds'),config=cfg)
            for label,name in [('fx','fx_paper.db'),('crypto','strategy_lab_v1.db')]:
                try:
                    current=int(time.time()*1000)
                    allow=time.monotonic()>=due and not public31.defer(current)
                    r,used=load(root/name,label=='fx',cfg,caches[label],current,allow)
                    if used:
                        due=time.monotonic()+300
                    report[label]=r
                    if label=='crypto':
                        try:
                            import trial31
                            report['trial31']=trial31.update(root,caches[label],int(time.time()*1000))
                            print('TRIAL31',json.dumps(report['trial31'],allow_nan=False),flush=True)
                        except Exception as exc:
                            print('TRIAL31_SKIP',type(exc).__name__,flush=True)
                    if label=='crypto' and r['loaded']==r['rows']:
                        try:
                            import sweep36
                            report['m536']=sweep36.selected(caches[label])
                            print('M536',json.dumps(report['m536'],separators=(',',':'),allow_nan=False),flush=True)
                        except Exception as exc:
                            print('M536_SKIP',type(exc).__name__,flush=True)
                        try:
                            import lab35
                            report['lab35']=lab35.compare(caches[label])
                            print('LAB35',json.dumps(report['lab35'],separators=(',',':'),allow_nan=False),flush=True)
                            if ledger:
                                report['loss35']=lab35.losses(ledger)
                                print('LOSS35',dict(report['loss35']['counts']),flush=True)
                        except Exception as exc:
                            print('LAB35_SKIP',type(exc).__name__,flush=True)
                        try:
                            import audit31
                            report['sides31']=audit31.side_replay(caches[label].values())
                            print('SIDES31',json.dumps(report['sides31'],allow_nan=False),flush=True)
                        except Exception as exc:
                            print('SIDES31_SKIP',type(exc).__name__,flush=True)
                        try:
                            result=study29.run(root,list(caches[label].values()),int(time.time()*1000))
                            report['model29']=result
                            print('MODEL29',json.dumps(result,allow_nan=False),flush=True)
                        except Exception as exc:
                            print('MODEL29_SKIP',type(exc).__name__,flush=True)
                        try:
                            import evidence30
                            report['flow30']=evidence30.flow(root,int(time.time()*1000))
                            print('FLOW30',json.dumps(report['flow30'],allow_nan=False),flush=True)
                        except Exception as exc:
                            print('FLOW30_SKIP',type(exc).__name__,flush=True)
                    if r['loaded']==r['rows']:
                        try:
                            import stops30
                            rows30=[v['stop30'] for v in caches[label].values() if v and v.get('stop30')]
                            r['stops30']=stops30.compare(rows30)
                            print('STOPS30',label,json.dumps(r['stops30'],separators=(',',':'),allow_nan=False),flush=True)
                            if label=='crypto':
                                import evidence30
                                boundary,trial=evidence30.archive(root,rows30,int(time.time()*1000))
                                report['future30']=dict(start=boundary,report=stops30.compare(trial))
                                print('FUTURE30',json.dumps(report['future30']),flush=True)
                        except Exception as exc:
                            print('STOPS30_SKIP',label,type(exc).__name__,flush=True)
                except Exception as exc:
                    print('REPLAY28_SKIP',label,type(exc).__name__)
            tmp=root/'replay28.tmp'
            tmp.write_text(json.dumps(report,allow_nan=False))
            tmp.replace(root/'replay28.json')
            for label in caches:
                if label in report:
                    r=report[label]
                    print('REPLAY28',label,r['loaded'],r['rows'],r['pending'],json.dumps(r['early']['arms']),flush=True)
                    print('COVER28',label,r['invalid'],r['early']['excluded'],r['full']['n'],json.dumps(r['regimes']),flush=True)
                    print('PAIRS281',label,json.dumps(r['pairs'],separators=(',',':')),flush=True)
                    print('EXIT281',label,json.dumps(r['protection']),flush=True)
                    print('RS281',label,json.dumps(r['rs']),flush=True)
                    print('REASONS28',label,json.dumps(r['early']['reasons']),flush=True)
        except Exception as exc:
            print('WORKER28_SKIP',type(exc).__name__)
        time.sleep(5 if any(report[k]['loaded']<report[k]['rows'] for k in caches if k in report) else 120)


def start(root,c,ledger=None):
    threading.Thread(target=worker,args=(Path(root),config(c),ledger),daemon=True,name='replay28').start()


def drift(rows):
    if any(not t.get('closed') for t in rows):
        return dict(status='INCOMPLETE')
    ordered=sorted(rows,key=lambda t:t['closed'],reverse=True)
    if len(ordered)<16:
        return dict(status='COLLECT',n=len(ordered))
    groups=[ordered[:8],ordered[8:16]]
    if any(not (t.get('initial_risk') or 0)>0 for group in groups for t in group):
        return dict(status='INCOMPLETE')
    recent,old=[sum(t['pnl']/t['initial_risk'] for t in group)/8 for group in groups]
    return dict(status='WATCH' if recent<0 and recent-old<=-.25 else 'OBSERVE',
                recent=round(recent,4),prior=round(old,4))


def losses(rows,page=1):
    lost=sorted([t for t in rows if t['pnl']<0],key=lambda t:t.get('closed') or 0,reverse=True)
    lines=[f"Demo · збиткові {len(lost)}/{len(rows)} · сторінка {page}"]
    for t in lost[(page-1)*10:page*10]:
        path=t.get('path') or {}
        stamp=datetime.fromtimestamp(t['closed']/1000,timezone.utc).strftime('%d.%m %H:%M') if t.get('closed') else '—'
        lines.append(f"{stamp} UTC · {t['symbol']} {t['direction']} · {t['pnl']:+.2f} USDT")
        if path.get('state')=='done':
            mfe=path['mfe']
            tag='відкат після +1R' if mfe>=1 else 'частковий рух' if mfe>=.5 else 'не зафіксовано +0,5R'
            lines.append(f"{tag} · макс. {mfe:+.2f}R / мін. {path['mae']:+.2f}R")
        else:
            lines.append('Повних даних M1 немає')
    if len(lost)>10*page:
        lines.append(f'Далі /losses {page+1}')
    lines.append('Лише повні M1. R за ціною. Причину закриття не встановлено.')
    return '\n'.join(lines)


def report(cmd,state,replay,lab):
    if cmd in ('ideas','forward'):
        from study281 import render
        return render(lab,cmd=='forward')
    if cmd=='pairs':
        return pair_report(replay)
    if cmd.startswith('losses'):
        items=cmd.split()
        if len(items)>1 and items[1] not in {str(i) for i in range(1,11)}:
            return 'Приклад /losses 2'
        demo=state.get('DEMO20',{}).get('data',{})
        return losses(demo['trades'],int(items[1]) if len(items)>1 else 1) if 'trades' in demo else 'Очікуємо журнал Demo'
    if cmd=='walk':
        lines=['Перевірка на наступних періодах · Δ Brier логіт / групи',
               'Плюс означає меншу похибку. Витрати моделі історичних тестів.']
        for k,r in lab.get('research',{}).items():
            folds=r.get('local_ml',{}).get('walk28',[])
            lines.append(k+' · '+' | '.join(f"{i['n']} · {i['logit']:+.4f}/{i['bins']:+.4f}" if i['n'] else '—' for i in folds))
        return '\n'.join(lines)
    if cmd=='health28':
        d=state.get('DRIFT28',{}).get('data',{})
        quotes=list(BOOK)
        lines=['Demo · рання перевірка · '+d.get('status','—'),
               f"Останні 8 · {d.get('recent','—')}R / попередні 8 · {d.get('prior','—')}R",
               'Середні за закриттям. WATCH є попередженням.',
               f'Книга перед заявкою · {len(quotes)} спроб від запуску, до 50']
        if quotes:
            spread=[a for a,b in quotes]
            slip=[b for a,b in quotes if b is not None]
            lines.append(f'Середній спред {sum(spread)/len(spread):.2f} б.п. · бракує глибини {len(quotes)-len(slip)}')
            if slip:
                lines.append(f'Оцінка ковзання від найкращої ціни {sum(slip)/len(slip):.2f} б.п.')
        return '\n'.join(lines)
    lines=['V28.1 · симуляція M1 · '+replay.get('utc','очікуємо дані')]
    for label in ('crypto','fx'):
        r=replay.get(label)
        if not r:
            continue
        lines.append(f"{label} · оброблено {r['loaded']}/{r['rows']} · невалідних {r['invalid']} · очікують продовження {r['pending']}")
        if cmd=='reasons':
            lines.append('8 год · групи можуть перетинатися')
            for k,(n,m) in sorted(r['early']['reasons'].items(),key=lambda z:-z[1][0]):
                lines.append(f'{k} · {n} · {m:+.3f}R')
            continue
        if not r['rows']:
            continue
        for key in ('early','full'):
            data=r[key]
            h='8 год' if key=='early' else 'до '+str(replay['config']['age']*3/60)+' год'
            lines.append(f"{h} · n={data['n']} · неоднозначні {data['excluded'].get('ambiguous',0)}")
            if key=='full' and r['pending']:
                lines.append('Лише серія до першого незавершеного запису.')
            if data['n']:
                lines.append('Входів · R на можливість · Δ до бази')
                for k,v in data['arms'].items():
                    lines.append(f"{k} · {v['n']} · {v['per']:+.3f} · {v['delta']:+.3f}")
        for k,(n,a,b) in r['regimes'].items():
            lines.append(f'{k} · {n} · база {a:+.3f}R / режим {b:+.3f}R')
    return '\n'.join(lines)


def pair_report(replay):
    lines=['V28.1 · M1 · оцінка через 8 год · '+replay.get('utc','очікуємо'),
           'Входи/придатні · база → тест на тих самих входах · Δ на можливість, R',
           'Пропуск = 0. Неоднозначні свічки відкинуто лише для цієї пари.']
    for label in ('crypto','fx'):
        r=replay.get(label,{})
        if not r.get('pairs'):
            continue
        lines.append(f"{label} · оброблено {r['loaded']}/{r['rows']}")
        for k,v in r['pairs'].items():
            means=f"{v['base']:+.3f} → {v['arm']:+.3f}" if v['n'] else '—'
            gain=f"{v['delta']:+.3f}" if v['eligible'] else '—'
            lines.append(f"{k} · {v['n']}/{v['eligible']} · {means} · {gain}")
        t=r.get('protection',{})
        if t.get('n'):
            lines.append(f"Той самий M5 · захист 1,25R · {t['n']} · {t['base']:+.3f} → {t['arm']:+.3f} · Δ {t['delta']:+.3f}R")
        for side,d in r.get('rs',{}).items():
            lines.append(f"BTC_RS {side} · нових {d['n']} · відсіяно / Δ до входу без фільтра")
            for key in ('0.01','0.015','0.02'):
                n,delta=d[key]
                lines.append(f"{float(key)*100:g}% · {n} / {delta:+.3f}R")
    return '\n'.join(lines)
