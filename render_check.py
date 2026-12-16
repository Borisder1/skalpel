"""Read-only local health report for Render Shell. No exchange clients or bot imports."""
import json
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path


def check(path):
    issues = []
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as c:
        c.execute("PRAGMA query_only=ON")
        c.execute("BEGIN")
        state = {k:(json.loads(v), round(time.time()-ts,1))
                 for k,v,ts in c.execute("SELECT name,value,updated FROM runtime")}
        for name, ttl in (("supervisor",45), ("scanner",300), ("risk",45)):
            value, age = state.get(name, ({},None))
            print(name, "age_s=",age, json.dumps(value,ensure_ascii=False))
            if age is None or age > ttl:
                issues.append(name+" stale or starting")
        sup = state.get("supervisor",({},))[0]
        if not sup.get("synced"):
            issues.append("REST reconciliation incomplete")
        if sup.get("private") != "online" or (sup.get("tracked") and sup.get("public") != "online"):
            issues.append("WebSocket degraded or connecting")
        expected = os.getenv("RENDER_GIT_COMMIT","")[:12]
        if expected and sup.get("commit") != expected:
            issues.append("runtime commit differs from shell")
        risk = state.get("risk",({},))[0]
        if not risk.get("permitted") or risk.get("dry_run") or state.get("scanner",({},))[0].get("phase") == "blocked":
            issues.append("entries suspended")
        print("Positions",state.get("positions",({},))[0])
        print("UTC session", "Demo" if 3 <= time.gmtime().tm_hour < 18 else "virtual only")
        print("Daily guard",c.execute("SELECT day,equity,halted FROM risk_days ORDER BY rowid DESC LIMIT 1").fetchone())
        pending = c.execute("SELECT COUNT(*) FROM intents").fetchone()[0]
        counts = dict(c.execute("SELECT status,count(*) FROM trades GROUP BY status"))
        if pending or counts.get("PENDING_RECONCILIATION"):
            issues.append("pending orders or PnL")
        print("pending intents",pending,"ledger counts",counts)
        print("Confirmed demo only (including resolved legacy orders), count / net USD:",
              c.execute("SELECT count(*),round(coalesce(sum(pnl),0),2) FROM trades WHERE confirmed=1").fetchone())
        print("symbol | side | status | PnL USD | MAE R | MFE R | samples")
        for row in c.execute("""SELECT symbol,direction,status,
                round(CASE WHEN status IN ('OPEN','PENDING_RECONCILIATION') THEN partial_pnl ELSE pnl END,2),
                round(mae_r,3),round(mfe_r,3),observations FROM trades
                WHERE confirmed=1 OR status IN ('OPEN','PENDING_RECONCILIATION')
                ORDER BY CASE WHEN status IN ('OPEN','PENDING_RECONCILIATION') THEN 0 ELSE 1 END,id DESC LIMIT 15"""):
            print(" | ".join("-" if x is None else str(x) for x in row))
    print("CHECK: "+" / ".join(issues) if issues else "OK: fresh supervisor, scanner and risk reports")
    return 1 if issues else 0


if __name__ == "__main__":
    root = Path("/data") if Path("/data").is_dir() else Path(__file__).parent
    try:
        raise SystemExit(check(root / "skalpel_demo_v172.db"))
    except sqlite3.Error as exc:
        raise SystemExit(f"CHECK: Demo ledger unavailable or migration incomplete ({exc})")
