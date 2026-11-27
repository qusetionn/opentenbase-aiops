"""测试模块三：会话异常诊断。

做法：真的起两个连接，一个持有行锁不提交，另一个去更新同一行被阻塞，
      然后让诊断模块去发现它。测完立刻回滚，不留残留。
"""
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT.parent / ".pywheels"))
sys.path.insert(0, str(ROOT.parent / ".pylibs"))
sys.stdout.reconfigure(encoding="utf-8")

import psycopg2  # noqa: E402

from app import config  # noqa: E402
from app.modules import session_diag  # noqa: E402

cn = config.cluster()["cn"]
DSN = dict(host=cn["host"], port=cn["port"], user=cn["user"],
           password=cn["password"], dbname=cn["dbname"], connect_timeout=10)


def show(title, val):
    print(f"\n{title}")
    print("-" * 78)
    print(val if isinstance(val, str) else val)


print("=" * 80)
print("第一步：无锁状态下的诊断")
print("=" * 80)
d0 = session_diag.diagnose()
print("阻塞关系:", len(d0["blocking_pairs"]), " 空闲事务:", len(d0["idle_transactions"]))
print("索引总数:", d0["index_waste"]["total_indexes"],
      " 重复组:", d0["index_waste"]["duplicate_count"],
      " 未使用:", d0["index_waste"]["unused_count"])
print("死锁日志:", d0["deadlocks"].get("count"), " 错误:", d0["errors"])
print("严重程度:", d0["severity"])
print("\n规则引擎结论:\n" + d0["narrative"])

# ------------------------------------------------------------------ 造锁
print()
print("=" * 80)
print("第二步：制造真实行锁阻塞")
print("=" * 80)

holder = psycopg2.connect(**DSN)
holder.autocommit = False
hc = holder.cursor()
hc.execute("SELECT buyer_id FROM orders ORDER BY buyer_id LIMIT 1")
target_buyer = hc.fetchone()[0]
print(f"目标行：orders 表 buyer_id = {target_buyer}")

hc.execute("SET statement_timeout = 0")
hc.execute("UPDATE orders SET update_time = now() WHERE buyer_id = %s", (target_buyer,))
print("连接A：已 UPDATE 并持有行锁（不提交）")

waiter_done = threading.Event()
waiter_err: list[str] = []


def waiter():
    conn = psycopg2.connect(**DSN)
    try:
        conn.autocommit = True
        cur = conn.cursor()
        cur.execute("UPDATE orders SET update_time = now() WHERE buyer_id = %s", (target_buyer,))
    except Exception as e:  # noqa: BLE001
        waiter_err.append(str(e)[:200])
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass
        waiter_done.set()


t = threading.Thread(target=waiter, daemon=True)
t.start()
time.sleep(2.5)
print("连接B：已发起同一行的 UPDATE，正在等待锁")

try:
    d1 = session_diag.diagnose()
    print()
    print(f"检测到阻塞关系: {len(d1['blocking_pairs'])} 条")
    for p in d1["blocking_pairs"]:
        print(f"  pid {p['blocked_pid']} ({p['blocked_state']}) 等 {p['locktype']}/{p['mode']}")
        print(f"     锁对象: {p['locked_object']}  已等待 {p['wait_s']}s")
        print(f"     被阻塞语句: {p['blocked_query'][:100]}")
        print(f"     阻塞源 pid {p['blocking_pid']} state={p['blocking_state']} 事务 {p['blocker_xact_s']}s")
        print(f"     阻塞源语句: {p['blocking_query'][:100]}")
    print()
    print("阻塞树:", d1["blocking_tree"])
    print()
    print("严重程度:", d1["severity"])
    print("findings:")
    for f in d1["findings"]:
        print(f"  [{f['level']}] {f['name']}: {f['value']}")
        print(f"      {f['advice']}")
    print()
    print("规则引擎结论:\n" + d1["narrative"])
finally:
    print()
    print("第三步：清理（回滚连接A，释放锁）")
    holder.rollback()
    holder.close()
    waiter_done.wait(timeout=15)
    time.sleep(0.8)
    d2 = session_diag.diagnose()
    print("清理后阻塞关系:", len(d2["blocking_pairs"]), "  严重程度:", d2["severity"])
    if waiter_err:
        print("连接B 的异常（预期是取消/超时）:", waiter_err[0][:150])

print()
print("=" * 80)
print("第四步：死锁日志与索引体检")
print("=" * 80)
print("死锁日志:", d2["deadlocks"])
print()
iw = d2["index_waste"]
print(f"索引总数 {iw['total_indexes']}，重复组 {iw['duplicate_count']}，未使用 {iw['unused_count']} 个")
for g in iw["duplicates"][:5]:
    print(f"  重复: {g['table']} 列 {g['columns']} -> {[i['name'] for i in g['indexes']]}, 建议删 {g['suggest_drop']}")
for u in iw["unused"][:8]:
    print(f"  未使用: {u['table']}.{u['index']} {u['bytes']//1024} kB (seq_scan={u['table_seq_scan']})")
