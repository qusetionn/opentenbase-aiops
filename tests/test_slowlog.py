"""测试慢查询日志通道：调阈值 → 跑慢 SQL → 从日志捕获 → 解析出 SQL + 耗时。"""
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for p in (ROOT, ROOT.parent / ".pywheels", ROOT.parent / ".pylibs"):
    sys.path.insert(0, str(p))
sys.stdout.reconfigure(encoding="utf-8")

from app import db  # noqa: E402
from app.modules import slow_query  # noqa: E402

print("=" * 78)
print("1) 把慢日志阈值调到 300ms（逐节点生效）")
print("=" * 78)
print(slow_query.enable_slow_log(300))

print("\n" + "=" * 78)
print("2) 在所有节点确认参数已生效")
print("=" * 78)
for node in ["cn", "dn0001", "dn0002"]:
    v = db.scalar("select setting from pg_settings where name='log_min_duration_statement'", node=node)
    print(f"  {node}: log_min_duration_statement = {v}")

print("\n" + "=" * 78)
print("3) 跑两条慢 SQL（一条全表扫、一条自关联聚合）")
print("=" * 78)
SQLS = [
    "select count(*) from order_item where upper(info) like '%ABC%'",
    "select status, count(*), sum(length(info)) from order_item group by status",
]
for s in SQLS:
    t0 = time.time()
    try:
        r = db.query(s, timeout_ms=60000)
        print(f"  OK  {int((time.time()-t0)*1000):5d} ms  {s[:70]}  -> {r}")
    except Exception as e:
        print(f"  ERR {s[:70]}: {str(e)[:120]}")

print("\n等 2 秒让日志刷盘…")
time.sleep(2)

print("\n" + "=" * 78)
print("4) 从日志解析慢查询")
print("=" * 78)
r = slow_query.log_slow(limit=50)
print("可用:", r["available"], "| 条数:", r["count"], "| 错误:", r["error"])
for it in r["items"][:8]:
    print(f"  [{it['node']}] {it['time']} pid={it['pid']} {it['duration_ms']:.1f}ms")
    print(f"      SQL: {it['statement'][:110]}")

print("\n" + "=" * 78)
print("5) 采样器入库")
print("=" * 78)
slow_query.clear_history()
n = slow_query.sampler.capture_once()
print("新入库:", n)
print("统计:", slow_query.history_stats())
for h in slow_query.history(6):
    print(f"  {h['ts']} {h['node']} {h['duration_ms']}ms  {h['query'][:90]}")

print("\n" + "=" * 78)
print("6) 实时视图（当前正在跑的慢语句）")
print("=" * 78)
print(slow_query.live_long_queries(200))

print("\n" + "=" * 78)
print("7) 恢复阈值到 2000ms（演示完调回合理值，不留在 300）")
print("=" * 78)
print(slow_query.enable_slow_log(2000))
