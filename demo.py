"""一键演示脚本：按顺序跑完五大模块，输出适合课堂讲解的走查记录。

用法：
    python demo.py            # 全流程，含 LLM
    python demo.py --no-llm   # 全部走规则引擎（断网也能演示）

设计意图：课堂演示时不用手点五个页面，一条命令跑完并打印结构化的讲解要点；
需要截图时再打开 http://127.0.0.1:8770 逐页截。
"""
from __future__ import annotations

import sys
import threading
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent
for p in (ROOT, ROOT.parent / ".pywheels", ROOT.parent / ".pylibs"):
    sys.path.insert(0, str(p))
sys.stdout.reconfigure(encoding="utf-8")

USE_LLM = "--no-llm" not in sys.argv

from app import db, knowledge, llm  # noqa: E402
from app.modules import health, qa, session_diag, slow_query, sql_audit  # noqa: E402

STEP = 0


def banner(title: str, sub: str = "") -> None:
    global STEP
    STEP += 1
    print()
    print("╔" + "═" * 76 + "╗")
    print(f"║ 步骤 {STEP}  {title}".ljust(77) + "║")
    if sub:
        print(f"║      {sub}".ljust(77) + "║")
    print("╚" + "═" * 76 + "╝")


def kv(k: str, v) -> None:
    print(f"   {k:<16} {v}")


def clip(s: str, n: int = 260) -> str:
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[:n] + "…"


def safe(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except Exception as e:  # noqa: BLE001
        print(f"   !! 失败: {type(e).__name__}: {str(e)[:200]}")
        if "--trace" in sys.argv:
            traceback.print_exc()
        return None


print("=" * 78)
print(" OpenTenBase AIOps 平台 · 功能演示")
print(f" 集群 {db.server_version().split(' on ')[0]}")
print(f" LLM  {'启用 ' + llm.stats()['model'] if USE_LLM and llm.available() else '关闭（走规则引擎）'}")
print("=" * 78)

# ---------------------------------------------------------------- 1 健康巡检
banner("模块二：智能化监控 · 集群健康巡检", "12 项检查 + 加权评分 + 严重项一票否决")
t0 = time.time()
r = safe(health.report, use_llm=USE_LLM)
if r:
    h = r["result"]
    kv("健康分", f"{h['score']}" + (f"（原始 {h['raw_score']}，有严重项已一票否决）" if h["capped"] else ""))
    kv("等级", h["level"])
    kv("检查项", f"正常 {h['counts']['ok']} / 隐患 {h['counts']['warn']} / 严重 {h['counts']['critical']}")
    kv("报告来源", r["narrative_source"])
    kv("耗时", f"{round(time.time()-t0, 1)} s")
    print()
    print("   ── 发现的严重/隐患项 ──")
    for i in h["critical_items"] + h["warn_items"]:
        print(f"   [{i['level'].upper():<8}] {i['name']}：{clip(i['value'], 90)}")
    print()
    print("   ── AI 巡检报告（前 400 字）──")
    for line in r["narrative"].splitlines()[:14]:
        print("   " + line)

# ---------------------------------------------------------------- 2 会话诊断
banner("模块三：会话异常诊断", "现场制造一个真实行锁阻塞，再让平台抓出来")

holder = None
try:
    import psycopg2  # noqa: PLC0415

    from app import config  # noqa: PLC0415

    cn = config.cluster()["cn"]
    DSN = dict(host=cn["host"], port=cn["port"], user=cn["user"], password=cn["password"],
               dbname=cn["dbname"], connect_timeout=10)
    holder = psycopg2.connect(**DSN)
    holder.autocommit = False
    hc = holder.cursor()
    hc.execute("SET statement_timeout = 0")
    hc.execute("SELECT buyer_id FROM orders ORDER BY buyer_id LIMIT 1")
    bid = hc.fetchone()[0]
    hc.execute("UPDATE orders SET update_time = now() WHERE buyer_id = %s", (bid,))
    print(f"   连接A 已 UPDATE orders(buyer_id={bid}) 并持有行锁，不提交")

    def _waiter():
        try:
            c = psycopg2.connect(**DSN)
            c.autocommit = True
            cur = c.cursor()
            cur.execute("SET statement_timeout = 0")
            cur.execute("UPDATE orders SET update_time = now() WHERE buyer_id = %s", (bid,))
        except Exception:  # noqa: BLE001
            pass

    threading.Thread(target=_waiter, daemon=True).start()
    time.sleep(3)
    print("   连接B 已发起同一行的 UPDATE，正在等待锁")
    print()
    d = safe(session_diag.diagnose)
    if d:
        kv("阻塞关系", len(d["blocking_pairs"]))
        kv("严重程度", d["severity"])
        kv("建议来源", d["narrative_source"])
        for p in d["blocking_pairs"]:
            print(f"   节点 {p['node']}：pid {p['blocking_pid']}（{p['blocking_state']}）"
                  f" → 阻塞 pid {p['blocked_pid']}")
            print(f"     等待对象：{p['locked_object']}，已等待 {p['wait_s']}s")
            print(f"     阻塞源语句：{clip(p['blocking_query'], 70)}")
        print()
        print("   ── AI 处置建议（前 350 字）──")
        for line in (d.get("narrative") or "").splitlines()[:10]:
            print("   " + line)
finally:
    if holder is not None:
        print()
        print("   清理：回滚连接A，释放锁")
        holder.rollback()
        holder.close()
        time.sleep(1)
        d2 = safe(lambda: session_diag.blocking_pairs())
        if d2 is not None:
            kv("锁释放后阻塞数", len(d2))

# ---------------------------------------------------------------- 3 SQL 审核
banner("模块五：SQL 审核（上线前拦截）", "静态规则 + 计划审核双层")
SAMPLES = [
    ("灾难级：DML 无 WHERE", "UPDATE orders SET status = 'paid';"),
    ("索引失效：列上做类型转换", "SELECT * FROM order_item WHERE tel::text = '13911046246';"),
    ("合格：分片键等值 + 指定列", "SELECT order_id, amount FROM orders WHERE buyer_id = 12345;"),
]
for name, sql in SAMPLES:
    a = safe(sql_audit.audit, sql, False)
    if not a:
        continue
    print(f"   [{a['verdict'].upper():<16}] 风险 {a['risk_score']:>3}  {name}")
    print(f"      SQL: {sql}")
    for f in a["findings"][:3]:
        print(f"      · [{f['level']}] {f['title']}：{clip(f['detail'], 80)}")
    print()

# ---------------------------------------------------------------- 4 慢查询
banner("模块四：慢查询自动诊断", "EXPLAIN (ANALYZE, BUFFERS) + 7 条规则判读")
SLOW = "SELECT count(*) FROM order_item WHERE upper(info) LIKE '%ABC%'"
print(f"   待分析 SQL：{SLOW}")
t0 = time.time()
s = safe(slow_query.diagnose, SLOW, True, USE_LLM)
if s:
    kv("实际耗时", f"{s.get('execution_ms')} ms")
    kv("严重程度", s.get("severity"))
    kv("建议来源", s.get("narrative_source"))
    kv("平台耗时", f"{round(time.time()-t0, 1)} s")
    print()
    print("   ── 规则引擎命中 ──")
    for f in s["findings"]:
        print(f"   [{f['level'].upper():<6}] {f['title']}")
        print(f"      证据：{clip(f['evidence'], 90)}")
        print(f"      建议：{clip(f['advice'], 110)}")
    print()
    print("   ── AI 优化建议（前 350 字）──")
    for line in (s.get("narrative") or "").splitlines()[:10]:
        print("   " + line)

# ---------------------------------------------------------------- 5 智能问答
banner("模块一：智能问答助手", f"知识库 {knowledge.meta()['count']} 条真实运维案例")
for q in [
    "ERROR: (42P10) Unique index of distributed table must contain the distribution column",
    "分片表一插入数据连接就断了，日志里有 forward port 0",
]:
    a = safe(qa.ask, q, 4, USE_LLM)
    if not a:
        continue
    top = a["sources"][0] if a["sources"] else None
    print(f"   问：{clip(q, 70)}")
    if top:
        print(f"   答：命中 {top['id']}《{top['title']}》（得分 {top['score']}"
              f"{'，报错码精确命中' if top['code_hit'] else ''}）")
    print(f"      来源 {a['source']}")
    print("   " + "\n   ".join((a.get("answer") or "").splitlines()[:8]))
    print()

# ---------------------------------------------------------------- 汇总
banner("演示结束", "打开 http://127.0.0.1:8770 可逐页截图")
print(f"   LLM 调用 {llm.stats()['calls']} 次，token 消耗 "
      f"{llm.stats()['prompt_tokens'] + llm.stats()['completion_tokens']}")
print("   建议截图页：总览 / 健康巡检 / 会话诊断（阻塞树）/ SQL审核 / 慢查询 / 智能问答")
print()
