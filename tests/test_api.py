"""平台 HTTP 接口端到端测试（真实调用，含 LLM）。"""
import json
import sys
import time
from pathlib import Path

import requests

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8771"
sys.stdout.reconfigure(encoding="utf-8")

passed, failed = [], []


def rec(name, ok, detail=""):
    (passed if ok else failed).append(name)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""))


def get(path, **kw):
    return requests.get(BASE + path, timeout=180, **kw)


def post(path, body=None, timeout=240):
    return requests.post(BASE + path, json=body or {}, timeout=timeout)


print("=" * 80)
print("0. 首页与静态资源")
print("=" * 80)
r = get("/")
rec("GET /", r.status_code == 200 and "<html" in r.text.lower(), f"{r.status_code}, {len(r.text)} 字节")
r = get("/static/app.js")
rec("GET /static/app.js", r.status_code == 200, f"{len(r.text)} 字节")
r = get("/static/style.css")
rec("GET /static/style.css", r.status_code == 200, f"{len(r.text)} 字节")

print("\n" + "=" * 80)
print("1. 元信息")
print("=" * 80)
j = get("/api/meta").json()
rec("/api/meta", j.get("ok"), f"节点 {len(j['cluster']['nodes'])} · LLM {j['llm']['model']} · 知识库 {j['knowledge']['count']}")

print("\n" + "=" * 80)
print("2. 模块二：健康巡检（含 LLM 报告）")
print("=" * 80)
t0 = time.time()
j = post("/api/health/report?use_llm=true").json()
el = round(time.time() - t0, 1)
rec("POST /api/health/report", j.get("ok"), f"{el}s · 健康分 {j['result']['score']} · 报告来源 {j['narrative_source']}")
print(f"      报告前 200 字：{j['narrative'][:200]}...")
j2 = post("/api/health/report?use_llm=false").json()
rec("POST /api/health/report (无 LLM 兜底)", j2.get("ok") and j2["narrative_source"] == "rule",
    f"来源 {j2['narrative_source']}")
j3 = post("/api/health/ask", {"question": "内存为什么这么紧张，该怎么处理？"}).json()
rec("POST /api/health/ask", j3.get("ok"), f"来源 {j3.get('source')} · 命中知识 {[h['id'] for h in j3.get('knowledge_hits', [])]}")

print("\n" + "=" * 80)
print("3. 模块三：会话诊断（含真实锁）")
print("=" * 80)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent / ".pywheels"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent / ".pylibs"))
from app import config  # noqa: E402

import psycopg2  # noqa: E402
import threading  # noqa: E402

cn = config.cluster()["cn"]
DSN = dict(host=cn["host"], port=cn["port"], user=cn["user"], password=cn["password"],
           dbname=cn["dbname"], connect_timeout=10)
h = psycopg2.connect(**DSN); h.autocommit = False
hc = h.cursor(); hc.execute("SET statement_timeout = 0")
hc.execute("SELECT buyer_id FROM orders ORDER BY buyer_id LIMIT 1")
bid = hc.fetchone()[0]
hc.execute("UPDATE orders SET update_time = now() WHERE buyer_id = %s", (bid,))


def waiter():
    c = psycopg2.connect(**DSN)
    try:
        c.autocommit = True
        cur = c.cursor(); cur.execute("SET statement_timeout = 0")
        cur.execute("UPDATE orders SET update_time = now() WHERE buyer_id = %s", (bid,))
    except Exception:
        pass
    finally:
        c.close()


threading.Thread(target=waiter, daemon=True).start()
time.sleep(3)
try:
    j = post("/api/sessions/diagnose?use_llm=true").json()
    rec("POST /api/sessions/diagnose", j.get("ok"),
        f"阻塞 {len(j['blocking_pairs'])} 条 · 严重度 {j['severity']} · 来源 {j['narrative_source']}")
    if j["blocking_pairs"]:
        p = j["blocking_pairs"][0]
        print(f"      阻塞：节点 {p['node']} pid {p['blocking_pid']} -> pid {p['blocked_pid']}，"
              f"{p['locked_object']}，已等 {p['wait_s']}s")
    rec("阻塞链组装成树", bool(j.get("blocking_tree")), f"{len(j.get('blocking_tree') or [])} 个根")
    rec("索引体检", (j.get("index_waste") or {}).get("total_indexes", 0) > 0,
        f"{j['index_waste']['total_indexes']} 个索引 · 重复 {j['index_waste']['duplicate_count']} · 未用 {j['index_waste']['unused_count']}")
finally:
    h.rollback(); h.close()
    time.sleep(1)
j = post("/api/sessions/diagnose?use_llm=false").json()
rec("锁释放后阻塞归零", len(j["blocking_pairs"]) == 0, f"阻塞 {len(j['blocking_pairs'])}")

print("\n" + "=" * 80)
print("4. 模块五：SQL 审核")
print("=" * 80)
CASES = [
    ("UPDATE orders SET status = 'paid';", "block"),
    ("SELECT * FROM order_item WHERE tel::text = '13911046246';", "warn"),
    ("SELECT order_id, amount FROM orders WHERE buyer_id = 12345;", "pass"),
    ("DELETE FROM order_item;", "block"),
]
for sql, want in CASES:
    j = post("/api/audit", {"sql": sql, "use_llm": False}).json()
    ok = j.get("ok") and j.get("verdict") == want
    rec(f"审核 {want:5s} ← {sql[:48]}", ok,
        f"实际 {j.get('verdict')} 风险 {j.get('risk_score')} 发现 {len(j.get('findings', []))} 条")
j = post("/api/audit", {"sql": "UPDATE orders SET status='paid';", "use_llm": True}).json()
rec("审核（含 LLM 意见）", j.get("ok") and j.get("narrative_source") == "llm", f"来源 {j.get('narrative_source')}")

print("\n" + "=" * 80)
print("5. 模块四：慢查询诊断")
print("=" * 80)
t0 = time.time()
j = post("/api/slow/diagnose", {"sql": "SELECT count(*) FROM order_item WHERE upper(info) LIKE '%ABC%'",
                                "use_llm": True, "with_analyze": True}).json()
rec("POST /api/slow/diagnose", j.get("ok"),
    f"{round(time.time()-t0,1)}s · 耗时 {j.get('execution_ms')}ms · 严重度 {j.get('severity')} · 来源 {j.get('narrative_source')}")
for f in j.get("findings", []):
    print(f"      [{f['level']}] {f['title']}")
j = post("/api/slow/diagnose", {"sql": "SELECT 1", "use_llm": False, "with_analyze": False}).json()
rec("简单 SQL 不误报", j.get("ok") and j.get("severity") == "low", f"严重度 {j.get('severity')}")
j = post("/api/slow/enable-log", {"threshold_ms": 300}).json()
rec("POST /api/slow/enable-log", bool(j.get("reloaded")), f"已调整 {j.get('reloaded')} · 失败 {j.get('failed')}")
j = post("/api/slow/capture").json()
rec("POST /api/slow/capture", j.get("ok"), f"新入库 {j.get('new')} 条")
j = get("/api/slow/log?limit=10").json()
rec("GET /api/slow/log", j.get("ok") and j.get("available"), f"日志 {j.get('count')} 条")
j = get("/api/slow/live?threshold_ms=200").json()
rec("GET /api/slow/live", j.get("ok"), f"实时慢语句 {len(j.get('items', []))} 条")

print("\n" + "=" * 80)
print("6. 模块一：智能问答")
print("=" * 80)
for q, want in [
    ("ERROR: (42P10) Unique index of distributed table must contain the distribution column", "k002"),
    ("分片表一插入数据连接就断了，日志里有 forward port 0", "k001"),
    ("psql: command not found", "k028"),
    ("排序的时候出现 Sort Disk 落盘", "k023"),
]:
    j = post("/api/qa/ask", {"question": q, "use_llm": True}).json()
    top = j["sources"][0]["id"] if j.get("sources") else None
    rec(f"问答 top1={top} ← {q[:42]}", top == want,
        f"来源 {j.get('source')} · 置信度 {j.get('retrieval_confidence')}")
j = post("/api/qa/log", {"log_text": "psql:/tmp/a.sql:2: ERROR:  (42P10) Unique index of distributed table must contain the distribution column\nDETAIL: something", "use_llm": False}).json()
rec("日志通道自动抽取报错行", j.get("ok") and j.get("input_mode") == "log", f"抽取 {j.get('extracted_lines')} 行 · 来源 {j.get('source')}")
j = post("/api/qa/image", files=None) if False else None
try:
    import io
    r = requests.post(BASE + "/api/qa/image",
                      files={"file": ("x.png", io.BytesIO(b"\x89PNG\r\n\x1a\n"), "image/png")},
                      data={"hint": ""}, timeout=60)
    j = r.json()
    rec("图片通道（未配置视觉模型时的降级提示）", j.get("ok") is False and "视觉模型" in (j.get("error") or ""),
        (j.get("error") or "")[:60])
except Exception as e:
    rec("图片通道", False, str(e)[:80])

print("\n" + "=" * 80)
print(f"结果：通过 {len(passed)} 项，失败 {len(failed)} 项")
if failed:
    print("失败项：")
    for f in failed:
        print("  -", f)
print("=" * 80)
sys.exit(0 if not failed else 1)
