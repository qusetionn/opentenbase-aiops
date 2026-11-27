"""精确定位：为什么阻塞 JOIN 匹配不上。"""
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for p in (ROOT, ROOT.parent / ".pywheels", ROOT.parent / ".pylibs"):
    sys.path.insert(0, str(p))
sys.stdout.reconfigure(encoding="utf-8")

import psycopg2  # noqa: E402

from app import config  # noqa: E402

cn = config.cluster()["cn"]
DSN = dict(host=cn["host"], port=cn["port"], user=cn["user"],
           password=cn["password"], dbname=cn["dbname"], connect_timeout=10)


def q(port, sql):
    c = psycopg2.connect(host=cn["host"], port=port, user=cn["user"],
                         password=cn["password"], dbname=cn["dbname"], connect_timeout=10)
    try:
        c.autocommit = True
        cur = c.cursor(); cur.execute(sql)
        cols = [d[0] for d in cur.description] if cur.description else []
        rows = cur.fetchall() if cur.description else []
        return cols, rows
    finally:
        c.close()


holder = psycopg2.connect(**DSN)
holder.autocommit = False
hc = holder.cursor()
hc.execute("SET statement_timeout = 0")
hc.execute("SELECT buyer_id FROM orders ORDER BY buyer_id LIMIT 1")
bid = hc.fetchone()[0]
hc.execute("UPDATE orders SET update_time = now() WHERE buyer_id = %s", (bid,))


def waiter():
    c = psycopg2.connect(**DSN)
    try:
        c.autocommit = True
        cur = c.cursor(); cur.execute("SET statement_timeout = 0")
        cur.execute("UPDATE orders SET update_time = now() WHERE buyer_id = %s", (bid,))
    except Exception:  # noqa: BLE001
        pass
    finally:
        c.close()


threading.Thread(target=waiter, daemon=True).start()
time.sleep(3.0)

DN = 11006
try:
    print("=" * 76)
    print("1) dn0001 全部 pg_locks（含 granted 与 pid）")
    print("=" * 76)
    print(q(DN, "select pid, locktype, mode, granted, database, transactionid, relation::regclass::text as rel, "
                "page, tuple, virtualxid from pg_locks where locktype in ('transactionid','tuple') order by granted, pid")[1])

    print()
    print("=" * 76)
    print("2) 未授予锁的 pid 是否出现在 pg_stat_activity")
    print("=" * 76)
    print(q(DN, """
        select l.pid as lock_pid,
               (select count(*) from pg_stat_activity a where a.pid = l.pid) as in_activity,
               (select state from pg_stat_activity a where a.pid = l.pid) as state,
               (select left(regexp_replace(query,'\\s+',' ','g'),60) from pg_stat_activity a where a.pid = l.pid) as query
          from pg_locks l where not l.granted
    """)[1])

    print()
    print("=" * 76)
    print("3) 纯 pg_locks 自连接（不碰 pg_stat_activity）能否找到阻塞对")
    print("=" * 76)
    cols, rows = q(DN, """
        select bl.pid as waiter_pid, kl.pid as blocker_pid, bl.transactionid, bl.mode
          from pg_locks bl
          join pg_locks kl
            on kl.locktype = bl.locktype
           and kl.database  is not distinct from bl.database
           and kl.transactionid is not distinct from bl.transactionid
           and kl.granted and kl.pid <> bl.pid
         where not bl.granted
    """)
    print(cols); [print(r) for r in rows]

    print()
    print("=" * 76)
    print("4) dn0001 上 pg_stat_activity 全量（不过滤 state）")
    print("=" * 76)
    cols, rows = q(DN, "select pid, state, wait_event_type, wait_event, backend_start, "
                       "left(regexp_replace(query,'\\s+',' ','g'),50) as query "
                       "from pg_stat_activity order by pid")
    print(" | ".join(cols))
    for r in rows:
        print(" | ".join("" if v is None else str(v)[:50] for v in r))

    print()
    print("=" * 76)
    print("5) 未授予锁对应 pid 的进程信息（从 pg_stat_get_activity 拿不到就说明不是常规后端）")
    print("=" * 76)
    print(q(DN, "select pid from pg_stat_get_activity(null) where pid in "
                "(select pid from pg_locks where not granted)")[1])
finally:
    holder.rollback(); holder.close()
