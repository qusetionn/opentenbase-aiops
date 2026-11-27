"""模块四：慢查询自动诊断。

三条采集通道（因为本集群没有 pg_stat_statements）：
1. 实时采样：后台线程轮询 pg_stat_activity，把跑超过阈值的语句落库。
2. 日志解析：解析各 DN 的 CSV 日志，拿历史慢语句的实际耗时。
3. 手动分析：贴一条 SQL，平台自动 EXPLAIN (ANALYZE, BUFFERS) 并做计划判读。

分析层：规则引擎逐条识别计划里的问题（重分布、未下推、全表扫描、排序落盘、估算偏差、
嵌套循环），再交给 LLM 生成优化建议和改写。
"""
from __future__ import annotations

import re
import sqlite3
import threading
import time
from datetime import datetime
from typing import Any

from .. import config, db, knowledge, llm, ssh

# ---------------------------------------------------------------- 存储

_SCHEMA = """
CREATE TABLE IF NOT EXISTS slow_queries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    node TEXT NOT NULL,
    pid INTEGER,
    duration_ms INTEGER,
    state TEXT,
    query TEXT NOT NULL,
    fingerprint TEXT
);
CREATE INDEX IF NOT EXISTS idx_sq_ts ON slow_queries(ts DESC);
"""


def _conn() -> sqlite3.Connection:
    c = sqlite3.connect(str(config.history_path()), timeout=10)
    c.executescript(_SCHEMA)
    return c


def _fp(sql: str) -> str:
    """查询指纹：去掉常量，把同构 SQL 归并。"""
    s = re.sub(r"'[^']*'", "?", sql)
    s = re.sub(r"\b\d+\b", "?", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:400]


# ---------------------------------------------------------------- 实时采样

class Sampler:
    """后台采样器：周期性解析各 DN 的 CSV 日志，把 duration 记录落库。

    为什么用日志而不是 pg_stat_activity（实测结论）：
    - 在 OpenTenBase 上，CN 的在途查询在 pg_stat_activity 里表现为 state='idle in transaction'、
      query_start 为 NULL、query 为空，拿不到语句和起始时间；
    - DN 侧虽然 state='active' 且 query_start 有效，但 query 字段只有 'Remote Fragment'，
      看不到原始 SQL。
    - 只有日志（log_min_duration_statement）同时提供「原始 SQL + 真实耗时」。
    所以采样器走日志通道；pg_stat_activity 只用于「当前正在跑什么」的实时视图。
    """

    def __init__(self) -> None:
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._seen: set[tuple] = set()
        self.last_tick: str | None = None
        self.samples: int = 0
        self.last_error: str | None = None

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.running:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="aiops-sampler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
        self._thread = None

    def _loop(self) -> None:
        interval = int(config.app_cfg().get("sampler_interval_s", 3))
        while not self._stop.wait(max(interval, 5)):
            try:
                self.capture_once()
            except Exception:  # noqa: BLE001
                pass

    def capture_once(self) -> int:
        """拉一次日志，返回新入库的条数。"""
        r = log_slow(limit=200)
        if not r.get("available"):
            self.last_error = r.get("error")
            self.last_tick = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            return 0
        rows_to_insert = []
        for it in r["items"]:
            key = (it.get("time"), it.get("pid"), (it.get("statement") or "")[:120])
            if key in self._seen:
                continue
            self._seen.add(key)
            rows_to_insert.append((
                it.get("time") or datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                it.get("node") or "dn",
                int(it.get("pid") or 0),
                int(it.get("duration_ms") or 0),
                "logged",
                (it.get("statement") or "(日志中无语句文本)").strip()[:2000],
                _fp(it.get("statement") or ""),
            ))
        if rows_to_insert:
            with _conn() as c:
                c.executemany(
                    "insert into slow_queries(ts,node,pid,duration_ms,state,query,fingerprint)"
                    " values (?,?,?,?,?,?,?)", rows_to_insert,
                )
            self.samples += len(rows_to_insert)
        if len(self._seen) > 30000:
            self._seen.clear()
        self.last_error = None
        self.last_tick = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        return len(rows_to_insert)


sampler = Sampler()


def live_long_queries(threshold_ms: int = 1000) -> list[dict[str, Any]]:
    """当前正在跑的慢语句（实时视图，逐节点采集）。

    注意：DN 上的 query 字段只有 'Remote Fragment'，拿不到原始 SQL；
    这是 OpenTenBase 回传机制的限制，不是平台缺陷。
    """
    out: list[dict[str, Any]] = []
    for node in ["cn"] + [d["name"] for d in config.cluster()["dns"]]:
        try:
            rows = db.query(
                """
                select pid, state, wait_event_type, wait_event,
                       round(extract(epoch from now()-query_start)*1000)::bigint as duration_ms,
                       left(query, 300) as query
                  from pg_stat_activity
                 where state = 'active' and query_start is not null
                   and pid <> pg_backend_pid()
                   and extract(epoch from now()-query_start)*1000 >= %s
                 order by duration_ms desc limit 20
                """,
                (threshold_ms,), node=node, timeout_ms=10000,
            )
        except Exception:  # noqa: BLE001
            continue
        for r in rows:
            r["node"] = node
            out.append(r)
    out.sort(key=lambda r: -(r.get("duration_ms") or 0))
    return out


def history(limit: int = 50) -> list[dict[str, Any]]:
    with _conn() as c:
        c.row_factory = sqlite3.Row
        return [dict(r) for r in c.execute(
            "select * from slow_queries order by id desc limit ?", (limit,))]


def history_stats() -> dict[str, Any]:
    with _conn() as c:
        total = c.execute("select count(*) from slow_queries").fetchone()[0]
        top = [dict(zip(("fingerprint", "cnt", "max_ms", "avg_ms"), r)) for r in c.execute(
            "select fingerprint, count(*) cnt, max(duration_ms) mx, cast(avg(duration_ms) as int) av"
            " from slow_queries group by fingerprint order by cnt desc limit 10")]
    return {"total": total, "top_fingerprints": top, "sampler_running": sampler.running,
            "last_tick": sampler.last_tick}


def clear_history() -> dict[str, Any]:
    with _conn() as c:
        c.execute("delete from slow_queries")
    return {"ok": True, "message": "慢查询历史已清空"}


# ---------------------------------------------------------------- 日志通道

_DUR_MS_RE = re.compile(r"duration:\s*([\d.]+)\s*ms")
_TS_RE = re.compile(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d+)")
_DUR_MSG_RE = re.compile(r'"(duration:[^"]*)"')
_STMT_RE = re.compile(r"(?:statement|execute [^:]*|parse [^:]*):\s*(.*)$", re.S)


def log_slow(limit: int = 20) -> dict[str, Any]:
    """从各节点 CSV 日志里取 duration 记录。

    真实 CSV 格式（本集群实测）：
        2026-11-04 16:50:00.417 CST,"NC674...","opentenbase","postgres",4305,...
        ...,LOG,00000,"duration: 397.300 ms  execute xxx: Remote Fragment",...,"opentenbase-aiops"

    两个坑：
    1. 时间戳字段**没有引号**，所以不能按引号下标取字段，必须用正则抓时间；
    2. duration 消息本身是一个完整的引号字段，先把它整体抠出来再解析，才不会串到后面的空字段。

    重要限制：OpenTenBase 的 CN 把查询拆成 fragment 下发，DN 侧的日志语句文本只有
    "Remote Fragment"，**原始 SQL 不会出现在 DN 日志里**；CN 侧在途查询也不保留 query 文本。
    因此本通道用于「耗时 + 节点 + 热点分布」，SQL 级归因请用 platform 的手动分析通道。
    """
    cmd = ("grep -H 'duration:' /data/opentenbase/run/instance/*/*/data/pg_log/*.csv "
           f"2>/dev/null | tail -n {limit}")
    r = ssh.run(cmd, timeout=30)
    if not r["ok"]:
        return {"available": False, "error": r["error"], "items": [], "count": 0}
    items = []
    for line in r["out"].splitlines():
        if "duration:" not in line:
            continue
        path, _, payload = line.partition(":")   # grep -H 输出 "文件:内容"
        node = "dn0002" if "dn0002" in path else ("dn0001" if "dn0001" in path else
                                                  ("cn0001" if "cn0001" in path else "?"))
        dm = _DUR_MSG_RE.search(payload)
        if not dm:
            continue
        msg = dm.group(1)
        dur = _DUR_MS_RE.search(msg)
        if not dur:
            continue
        ts = _TS_RE.search(payload)
        sm = _STMT_RE.search(msg)
        stmt = sm.group(1).strip() if sm else ""
        items.append({
            "time": ts.group(1) if ts else "",
            "node": node,
            "pid": None,
            "duration_ms": float(dur.group(1)),
            "statement": stmt[:1500],
            "is_fragment": stmt.strip().lower().startswith(("remote fragment", "fragment")),
        })
    items.sort(key=lambda x: -x["duration_ms"])
    return {"available": True, "error": None, "items": items, "count": len(items)}


def enable_slow_log(threshold_ms: int = 500) -> dict[str, Any]:
    """把慢日志阈值调到合理值（逐节点，因为 GUC 不会跨节点同步）。"""
    done, failed = [], []
    for node in ["cn"] + [d["name"] for d in config.cluster()["dns"]]:
        try:
            db.execute(f"ALTER SYSTEM SET log_min_duration_statement = {int(threshold_ms)}", node=node)
            db.execute("SELECT pg_reload_conf()", node=node)
            done.append(node)
        except Exception as e:  # noqa: BLE001
            failed.append(f"{node}: {type(e).__name__}: {str(e)[:150]}")
    return {"ok": not failed, "threshold_ms": threshold_ms, "reloaded": done, "failed": failed}


# ---------------------------------------------------------------- 计划判读

_DUR_RE = re.compile(r"Execution Time:\s*([\d.]+)\s*ms")
_SEQ_RE = re.compile(r"Seq Scan on (\w+)")
_ROWS_EST_RE = re.compile(r"rows=(\d+)")
_ROWS_ACT_RE = re.compile(r"actual rows=(\d+)")


def _table_bytes() -> dict[str, int]:
    try:
        return {r["relname"]: int(r["total_bytes"]) for r in db.table_size_rows()}
    except Exception:  # noqa: BLE001
        return {}


def analyze_plan(plan: str, sizes: dict[str, int]) -> list[dict[str, Any]]:
    """规则引擎：从执行计划文本识别性能问题。"""
    f: list[dict[str, Any]] = []
    low = plan.lower()

    if "distribute results by" in low:
        targets = re.findall(r"Distribute results by \w+: (\S+)", plan)
        f.append({"level": "high", "code": "redistribute",
                  "title": "存在数据重分布（Distribute results by）",
                  "evidence": "、".join(sorted(set(targets))) or "未知键",
                  "advice": "JOIN 键与分片键不一致，两表数据要按 JOIN 键重新哈希分发一遍，是最贵的操作。"
                            "把 JOIN 条件改成分片键对齐，或把维表改成复制表（DISTRIBUTE BY REPLICATION）。"})

    if "remote fast query execution" not in low and "remote subquery scan on all" in low:
        f.append({"level": "mid", "code": "no_pushdown",
                  "title": "查询没有完整下推到 DN",
                  "evidence": "Remote Subquery Scan on all（各节点算局部结果再回 CN 汇总）",
                  "advice": "带上分片键等值条件，让 CN 能收敛到单节点并把整条 SQL 下推（Remote Fast Query Execution）。"})

    for tbl in set(_SEQ_RE.findall(plan)):
        b = sizes.get(tbl, 0)
        if b > 5 * 1024 * 1024:
            f.append({"level": "high", "code": "seq_scan",
                      "title": f"大表 {tbl} 走了全表扫描",
                      "evidence": f"{tbl} 约 {b // 1024 // 1024} MB",
                      "advice": f"检查过滤条件是否命中索引、是否在索引列上做了类型转换或函数运算；"
                                f"必要时为 {tbl} 建复合索引（等值列在前、范围列在后）。"})

    if "sort method: external merge" in low:
        m = re.search(r"Sort Method: external merge\s+Disk:\s*(\d+)kB", plan)
        f.append({"level": "mid", "code": "sort_disk",
                  "title": "排序落盘（external merge）",
                  "evidence": f"Disk: {m.group(1)}kB" if m else "external merge",
                  "advice": "排序数据量超过 work_mem，拆成多批写临时文件再归并。"
                            "会话级临时调大 SET work_mem，或给排序列建索引让 ORDER BY 免排序。"})

    if "nested loop" in low:
        outer = re.search(r"Nested Loop.*?rows=(\d+)", plan, re.S)
        n = int(outer.group(1)) if outer else 0
        if n > 10000:
            f.append({"level": "high", "code": "nested_loop",
                      "title": "大结果集上使用 Nested Loop",
                      "evidence": f"外层估算 {n} 行",
                      "advice": "Nested Loop 的内层要执行「外层行数」次，几万次随机索引查找代价极高。"
                                "大表关联应让优化器选 Hash Join（检查统计信息是否失准），或调整 JOIN 顺序让过滤后的小表做外表。"})

    for line in plan.splitlines():
        if "actual rows=" in line:
            est = _ROWS_EST_RE.search(line)
            act = _ROWS_ACT_RE.search(line)
            if est and act:
                e, a = int(est.group(1)), int(act.group(1))
                if a > 0 and (e / max(a, 1) > 10 or a / max(e, 1) > 10) and a > 100:
                    f.append({"level": "mid", "code": "estimate_skew",
                              "title": "估算行数与实际偏差超过 10 倍",
                              "evidence": line.strip()[:180],
                              "advice": "统计信息不准，优化器可能选错连接方式和扫描方式。执行 ANALYZE 表名 更新统计信息后重新评估。"})
                    break

    if "buffers: shared read=" in low:
        m = re.search(r"Buffers: shared hit=(\d+) read=(\d+)", plan)
        if m:
            hit, read = int(m.group(1)), int(m.group(2))
            if read > 2000 and read > hit:
                f.append({"level": "low", "code": "cache_miss",
                          "title": "大量物理读（缓存命中率低）",
                          "evidence": f"shared hit={hit} read={read}",
                          "advice": "数据不在 shared_buffers 里，可能需要重复扫盘；考虑加大 shared_buffers 或优化查询减少扫描量。"})

    if not f:
        f.append({"level": "info", "code": "ok", "title": "计划中没有发现明显问题",
                  "evidence": "未命中重分布 / 全表扫描 / 排序落盘 / 嵌套循环 / 估算偏差规则",
                  "advice": "如果这条语句仍然慢，瓶颈可能不在单条计划上，需要结合并发、锁等待、网络传输量一起看。"})
    return f


def diagnose(sql: str, with_analyze: bool = True, use_llm: bool = True) -> dict[str, Any]:
    """分析一条 SQL：执行计划 + 规则结论 + LLM 优化建议。"""
    sizes = _table_bytes()
    out: dict[str, Any] = {"ok": True, "sql": sql, "errors": []}

    # 1) 先取不执行的计划（安全）
    try:
        plan_plain = db.explain(sql, analyze=False)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "sql": sql,
                "error": f"EXPLAIN 失败: {type(e).__name__}: {str(e)[:400]}"}
    out["plan"] = plan_plain
    out["findings_plan"] = analyze_plan(plan_plain, sizes)

    # 2) 可选：真正跑一次拿实际耗时（默认开，因为这是慢查询诊断）
    if with_analyze:
        try:
            t0 = time.time()
            plan_a = db.explain(sql, analyze=True, timeout_ms=120000)
            elapsed = int((time.time() - t0) * 1000)
            out["plan_analyze"] = plan_a
            m = _DUR_RE.search(plan_a)
            out["execution_ms"] = float(m.group(1)) if m else elapsed
            out["findings_analyze"] = analyze_plan(plan_a, sizes)
        except Exception as e:  # noqa: BLE001
            out["errors"].append(f"EXPLAIN ANALYZE 失败（可能是超时或权限）: {type(e).__name__}: {str(e)[:300]}")

    findings = out.get("findings_analyze") or out["findings_plan"]
    out["findings"] = findings
    out["severity"] = ("high" if any(x["level"] == "high" for x in findings)
                       else "mid" if any(x["level"] == "mid" for x in findings) else "low")

    # 3) LLM 优化建议
    narrative, source = None, "rule"
    if use_llm and llm.available():
        hits = knowledge.search(sql + " " + " ".join(x["title"] for x in findings), top_k=2)
        prompt = (
            f"用户在 OpenTenBase 上遇到了慢查询，需要你给出优化建议。\n\n"
            f"SQL：\n{sql}\n\n"
            f"实际耗时：{out.get('execution_ms', '未测量')} ms\n\n"
            f"执行计划：\n{out.get('plan_analyze') or out['plan']}\n\n"
            f"规则引擎已识别的问题：\n"
            + "\n".join(f"- [{x['level']}] {x['title']}：{x['evidence']}" for x in findings)
            + f"\n\n知识库参考：\n{knowledge.context_block(hits, 2500)}\n\n"
            "请输出：\n"
            "1. 一句话根因判断。\n"
            "2. 按优先级列出优化措施（每条给出可执行的 SQL 或参数）。\n"
            "3. 如果能改写这条 SQL 让它更快，给出改写后的完整 SQL 并说明改了什么。\n"
            "4. 控制在 500 字以内。不要编造不存在的索引名或参数。"
        )
        narrative = llm.chat_or_none(llm.BASE_SYSTEM, prompt)
        if narrative:
            source = "llm"
    if not narrative:
        narrative = _fallback(sql, findings, out.get("execution_ms"))
    out["narrative"] = narrative
    out["narrative_source"] = source
    return out


def _fallback(sql: str, findings: list[dict[str, Any]], ms: Any) -> str:
    lines = [f"### 慢查询诊断（耗时 {ms if ms is not None else '未测量'} ms）", ""]
    for f in findings:
        lines.append(f"- **[{f['level']}] {f['title']}**")
        lines.append(f"  - 证据：{f['evidence']}")
        lines.append(f"  - 建议：{f['advice']}")
    return "\n".join(lines)
