"""Read-only explanation of an existing decision. Never determines eligibility."""
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import time


def snapshot(file,cfg,now):
    day = datetime.fromtimestamp(now,timezone.utc).date().isoformat()
    key = (cfg.get('pool_reset_id','V17_0_30K_POOL'),day)
    with closing(sqlite3.connect(Path(file).resolve().as_uri()+'?mode=ro',uri=True,timeout=.1)) as db:
        db.execute('PRAGMA query_only=ON')
        db.execute('BEGIN')
        risk = db.execute('SELECT halted FROM risk_days WHERE pool=? AND day=?',key).fetchone()
        intents,unknown = db.execute('SELECT count(*),count(*) FILTER(WHERE oid IS NULL) FROM intents').fetchone()
        open_n,waiting = db.execute("""SELECT count(*) FILTER(WHERE status='OPEN'),
            count(*) FILTER(WHERE status='PENDING_RECONCILIATION') FROM trades""").fetchone()
        row = db.execute("SELECT value,updated FROM runtime WHERE name='positions'").fetchone()
    out = dict(day=day,halted=bool(risk[0]) if risk else None,intents=intents,
               unacknowledged=unknown,ledger_open=open_n,pending_pnl=waiting)
    if row:
        info = json.loads(row[0])
        out.update(exchange=int(info['exchange']),managed=int(info['managed']),
                   unmatched=len(info['unmatched']),age_s=round(now-row[1],1))
    return out


def emit(file,cfg,permitted,synced,margin,has_balance,stale):
    # Report the exact three booleans already evaluated by the worker.
    try:
        labels = [k for k,v in [('PERMISSION',permitted),('SYNC',synced),('MARGIN',margin)] if not v]
        out = dict(block=labels,stale_sync=bool(stale),balance_response=bool(has_balance))
        try:
            out.update(snapshot(file,cfg,time.time()))
        except Exception as exc:
            out['diagnostic_error'] = type(exc).__name__
        print('GUARD361',json.dumps(out,separators=(',',':'),allow_nan=False),flush=True)
    except Exception:
        # Logging failure must never affect the risk branch or break supervision.
        pass
