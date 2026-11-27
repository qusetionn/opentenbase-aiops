"""调试：真实行锁阻塞时，各节点的 pg_locks / pg_stat_activity 到底是什么样。"""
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
           password=cn["password"], dbname=cn["dbname"], connect_timeout=10, options="-c statement_timeout=0")

NODES = [("cn", cn["port"])] + [(d["name"], d["port"]) for d in config.cluster()["dns"]]


def q(port, sql):
    c = psycopg2.connect(host=cn["host"], port=port, user=cn["user"],
                         password=cn["password"], dbname=cn["dbname"], connect_timeout=10)
    try:
        c.autocommit = True
        cur = c.cursor()
        cur.execute(sql)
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
print(f"连接A 持有 buyer_id={bid} 的行锁，未提交；A 的 pid = {hc.connection.get_backend_pid()}")


def waiter():
    c = psycopg2.connect(**DSN)
    try:
        c.autocommit = True
        cur = c.cursor()
        cur.execute("SET statement_timeout = 0")
        print(f"连接B pid = {c.get_backend_pid()} 开始 UPDATE（应被阻塞）")
        cur.execute("UPDATE orders SET update_time = now() WHERE buyer_id = %s", (bid,))
        print("连接B 意外完成了")
    except Exception as e:  # noqa: BLE001
        print("连接B 异常:", str(e)[:200])
    finally:
        c.close()


threading.Thread(target=waiter, daemon=True).start()
time.sleep(3.0)

try:
    for name, port in NODES:
        print("\n" + "=" * 74)
        print(f"节点 {name} (port {port})")
        print("=" * 74)

        print("-- pg_stat_activity（非 idle 的客户端后端）--")
        cols, rows = q(port, """
            select pid, state, wait_event_type, wait_event,
                   round(extract(epoch from now()-xact_start)) as xact_s,
                   left(regexp_replace(query,'\\s+',' ','g'),70) as query
              from pg_stat_activity
             where state is not null and state <> 'idle'
             order by pid
        """)
        print(" | ".join(cols))
        for r in rows:
            print(" | ".join("" if v is None else str(v)[:70] for v in r))

        print("-- pg_locks 全部未授予 --")
        cols, rows = q(port, """
            select pid, locktype, mode, granted,
                   relation::regclass::text as rel, page, tuple, transactionid, virtualxid
              from pg_locks where not granted
        """)
        print(" | ".join(cols) if cols else "(无)")
        for r in rows:
            print(" | ".join("" if v is None else str(v) for v in r))
        if not rows:
            print("(空：该节点没有未授予的锁)")

        print("-- pg_locks 汇总（locktype / granted / 数量）--")
        cols, rows = q(port, "select locktype, granted, count(*) from pg_locks group by 1,2 order by 1,2")
        print(" | ".join(cols))
        for r in rows:
            print(" | ".join(str(v) for v in r))
finally:
    print("\n清理：回滚连接A")
    holder.rollback()
    holder.close()
