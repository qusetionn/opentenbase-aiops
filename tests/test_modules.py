"""五个模块的联调测试（真实集群 + 真实 LLM）。"""
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for p in (ROOT, ROOT.parent / ".pywheels", ROOT.parent / ".pylibs"):
    sys.path.insert(0, str(p))
sys.stdout.reconfigure(encoding="utf-8")

from app import llm  # noqa: E402
from app.modules import qa, slow_query, sql_audit  # noqa: E402


def head(t):
    print("\n" + "=" * 78)
    print(t)
    print("=" * 78)


head("LLM 状态")
print(llm.stats())

head("M1 智能问答：42P10 报错")
r = qa.ask("ERROR: (42P10) Unique index of distributed table must contain the distribution column")
print("来源:", r["source"], "| 识别错误码:", r["detected_codes"])
print("检索命中:", [(s["id"], s["title"], s["score"]) for s in r["sources"][:3]])
print("-" * 78)
print(r["answer"][:1200])

head("M5 SQL审核：三种典型 SQL")
CASES = [
    ("灾难级：UPDATE 无 WHERE", "UPDATE orders SET status = 'paid';"),
    ("风险：SELECT * + 索引列上做转换", "SELECT * FROM order_item WHERE tel::text = '13911046246';"),
    ("正常：分片键等值 + 指定列", "SELECT order_id, amount FROM orders WHERE buyer_id = 12345;"),
]
for name, sql in CASES:
    a = sql_audit.audit(sql, use_llm=False)
    print(f"\n[{name}]")
    print(f"  SQL: {sql}")
    print(f"  结论: {a['verdict']}  风险分: {a['risk_score']}  {a['summary']}")
    for f in a["findings"]:
        print(f"    - [{f['level']}] {f['title']}")
        print(f"        {f['detail'][:110]}")

head("M4 慢查询诊断：一条真的慢 SQL")
t0 = time.time()
d = slow_query.diagnose("SELECT count(*) FROM order_item WHERE info LIKE '%abc%'", with_analyze=True, use_llm=False)
print("耗时(平台侧):", round(time.time() - t0, 2), "s")
print("严重程度:", d.get("severity"), "| execution_ms:", d.get("execution_ms"))
print("规则发现:")
for f in d.get("findings", []):
    print(f"  - [{f['level']}] {f['title']}: {f['evidence'][:90]}")
if d.get("errors"):
    print("错误:", d["errors"])
print("-" * 78)
print("计划前 25 行:")
print("\n".join((d.get("plan_analyze") or d.get("plan") or "").splitlines()[:25]))

head("M4 采样器：跑一条慢 SQL 后抓取")
from app import db  # noqa: E402
import threading

def slow():
    try:
        db.query("SELECT pg_sleep(2.5) /* aiops-sampler-test */", timeout_ms=10000)
    except Exception:
        pass

threading.Thread(target=slow, daemon=True).start()
time.sleep(1.5)
n = slow_query.sampler.capture_once()
print("本次采样新增记录:", n)
time.sleep(1.5)
print("历史统计:", slow_query.history_stats())
for h in slow_query.history(3):
    print(f"  {h['ts']} {h['node']} pid={h['pid']} {h['duration_ms']}ms {h['query'][:70]}")
slow_query.clear_history()
print("（已清空历史）")
