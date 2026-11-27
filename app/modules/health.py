"""模块二：集群健康巡检。

产出结构化检查项 + 加权健康分 + AI 巡检报告。
所有数据都来自集群实时查询，检查项之间互相独立（单项失败不影响整体）。
"""
from __future__ import annotations

from typing import Any

from .. import db, knowledge, llm, ssh

WEIGHT = {
    "node_status": 20,
    "forward_port": 15,
    "conn_usage": 8,
    "long_transaction": 10,
    "lock_wait": 10,
    "stats_freshness": 8,
    "table_bloat": 8,
    "index_health": 6,
    "data_skew": 6,
    "slow_log_config": 3,
    "disk": 4,
    "memory": 2,
}


def _item(cid: str, name: str, level: str, score: float, value: str,
          detail: str = "", advice: str = "") -> dict[str, Any]:
    return {
        "id": cid, "name": name, "level": level,
        "score": round(max(0.0, min(100.0, score)), 1),
        "weight": WEIGHT.get(cid, 5),
        "value": value, "detail": detail, "advice": advice,
    }


def _safe(fn, cid: str, name: str) -> dict[str, Any]:
    try:
        return fn()
    except Exception as e:  # noqa: BLE001
        return _item(cid, name, "unknown", 100,
                     value="检查失败",
                     detail=f"{type(e).__name__}: {str(e)[:300]}",
                     advice="该项无法采集，可能是权限不足或对象不存在；不影响其他检查项。")


# ---------------------------------------------------------------- 检查项

def check_node_status() -> dict[str, Any]:
    pings = {n: db.ping(n) for n in ["cn", "dn0001", "dn0002"]}
    bad = [n for n, p in pings.items() if not p["ok"]]
    nodes = db.nodes()
    types = {r["node_type"]: r for r in nodes}
    detail = "；".join(f"{n}: {'通' if p['ok'] else '不通'} ({p['latency_ms']}ms)" for n, p in pings.items())
    if bad:
        return _item("node_status", "集群节点状态", "critical", 0,
                     value=f"{len(bad)} 个节点不可用: {', '.join(bad)}",
                     detail=detail, advice="检查节点进程与网络：opentenbase_ctl status；查看对应节点 pg_log 最新日志。")
    if not all(k in types for k in ("C", "D", "G")):
        return _item("node_status", "集群节点状态", "warn", 70,
                     value="节点类型不全", detail=detail + f"；pgxc_node 记录 {len(nodes)} 条",
                     advice="确认 GTM/CN/DN 都已在 pgxc_node 注册。")
    return _item("node_status", "集群节点状态", "ok", 100,
                 value=f"{len(nodes)} 个节点全部在线", detail=detail)


def check_forward_port() -> dict[str, Any]:
    nodes = db.nodes()
    zero = [r for r in nodes if r["node_type"] != "G" and int(r["node_forward_port"] or 0) == 0]
    detail = "；".join(f"{r['node_name']}={r['node_port']}→forward {r['node_forward_port']}" for r in nodes)
    if zero:
        names = ", ".join(r["node_name"] for r in zero)
        return _item("forward_port", "forward 数据通道端口", "critical", 0,
                     value=f"{len(zero)} 个节点 forward 端口为 0",
                     detail=detail,
                     advice=f"这是分片表一写入就被杀连接的直接原因。在 CN 和每个 DN 主节点执行 "
                            f"alter node <名> with (forward = <端口+2>); 后重启集群。涉及节点：{names}")
    return _item("forward_port", "forward 数据通道端口", "ok", 100,
                 value="全部节点已注册", detail=detail)


def check_conn_usage() -> dict[str, Any]:
    maxc = int(db.scalar("select setting from pg_settings where name='max_connections'") or 100)
    row = db.one(
        "select count(*) as total,"
        " count(*) filter (where state='active') as active,"
        " count(*) filter (where state='idle in transaction') as iit"
        " from pg_stat_activity where pid <> pg_backend_pid()"
    )
    total = int(row["total"]); active = int(row["active"]); iit = int(row["iit"])
    pct = round(total / maxc * 100, 1)
    detail = f"总连接 {total} / max_connections {maxc}；active {active}；idle in transaction {iit}"
    if iit:
        who = db.query(
            "select pid, usename, application_name, client_addr,"
            " round(extract(epoch from now()-state_change)) as idle_s"
            " from pg_stat_activity where state='idle in transaction'"
            " and pid <> pg_backend_pid() order by idle_s desc limit 5"
        )
        detail += "；空闲事务：" + "；".join(
            f"pid {r['pid']}({r['usename']}@{r['client_addr']}) 已空闲 {r['idle_s']}s" for r in who
        )
    if pct >= 85:
        return _item("conn_usage", "连接数使用率", "critical", 20, f"{pct}%（{total}/{maxc}）",
                     detail, "连接即将耗尽。检查应用连接池配置是否有泄漏，必要时用 pg_terminate_backend 清理空闲连接。")
    if pct >= 70:
        return _item("conn_usage", "连接数使用率", "warn", 60, f"{pct}%（{total}/{maxc}）",
                     detail, "连接使用偏高，建议排查长连接泄漏或调低连接池上限。")
    return _item("conn_usage", "连接数使用率", "ok", 100, f"{pct}%（{total}/{maxc}）", detail)


def check_long_transaction() -> dict[str, Any]:
    row = db.one("""
        select count(*) filter (where state='idle in transaction') as iit_cnt,
               coalesce(max(extract(epoch from now()-xact_start)) filter (where xact_start is not null), 0) as max_xact_s,
               coalesce(max(extract(epoch from now()-state_change)) filter (where state like 'idle%'), 0) as max_idle_s
          from pg_stat_activity where pid <> pg_backend_pid()
    """)
    iit = int(row["iit_cnt"] or 0); mx = float(row["max_xact_s"] or 0); idle = float(row["max_idle_s"] or 0)
    detail = f"idle in transaction {iit} 个；最长事务 {mx:.0f}s；最长空闲 {idle:.0f}s"
    if iit > 0 and mx > 300:
        return _item("long_transaction", "长事务 / 空闲事务", "critical", 25,
                     f"{iit} 个空闲事务，最长事务 {mx:.0f}s", detail,
                     "idle in transaction 会一直持有锁并阻止 vacuum 回收死元组。建议设置 "
                     "idle_in_transaction_session_timeout，并让应用确保异常时 rollback。")
    if iit > 0 or mx > 60:
        return _item("long_transaction", "长事务 / 空闲事务", "warn", 65,
                     f"空闲事务 {iit} 个，最长事务 {mx:.0f}s", detail,
                     "关注事务边界，避免长事务拖慢 vacuum。")
    return _item("long_transaction", "长事务 / 空闲事务", "ok", 100, "无长事务", detail)


def check_lock_wait() -> dict[str, Any]:
    row = db.one("select count(*) as waiting from pg_locks where not granted")
    n = int(row["waiting"] or 0)
    if n:
        blocked = db.query("""
            select a.pid, coalesce(b.pid, 0) as blocked_by, left(a.query, 80) as query
              from pg_locks l join pg_stat_activity a on a.pid = l.pid
              left join pg_locks bl on bl.locktype = l.locktype and bl.relation is not distinct from l.relation
                   and bl.granted and bl.pid <> l.pid
              left join pg_stat_activity b on b.pid = bl.pid
             where not l.granted limit 10
        """)
        chain = "；".join(f"pid {r['pid']} 被 {r['blocked_by']} 阻塞" for r in blocked)
        return _item("lock_wait", "锁等待", "critical", 20, f"{n} 个锁等待",
                     chain or "存在未授予的锁",
                     "用 pg_locks + pg_stat_activity 找阻塞源，确认业务影响后 pg_terminate_backend。")
    return _item("lock_wait", "锁等待", "ok", 100, "无锁等待", "pg_locks 中没有 granted=false 的记录")


def check_stats_freshness() -> dict[str, Any]:
    rows = db.query("""
        select c.relname, c.reltuples::bigint as est,
               coalesce(s.n_live_tup,0) as live,
               s.last_analyze, s.last_autoanalyze
          from pg_class c left join pg_stat_user_tables s on s.relid=c.oid
         where c.relkind='r' and c.relnamespace='public'::regnamespace
           and c.reltuples > 0
         order by c.reltuples desc limit 30
    """)
    never = [r for r in rows if r["last_analyze"] is None and r["last_autoanalyze"] is None]
    zero_live = [r for r in rows if int(r["live"] or 0) == 0]
    detail = f"有数据的表 {len(rows)} 张；从未 analyze {len(never)} 张；pg_stat_user_tables.n_live_tup 为 0 的有 {len(zero_live)} 张"
    if zero_live and len(zero_live) >= max(1, len(rows) // 2):
        return _item("stats_freshness", "统计信息新鲜度", "warn", 55,
                     f"{len(zero_live)}/{len(rows)} 张表的运行统计为空",
                     detail,
                     "pg_stat_user_tables 的运行计数为空说明统计收集被重置或未启用（例如节点重启后）。"
                     "估算行数应以 pg_class.reltuples 为准；建议对这些表执行 ANALYZE 恢复规划质量。")
    if never:
        return _item("stats_freshness", "统计信息新鲜度", "warn", 65,
                     f"{len(never)} 张表从未 analyze", detail,
                     "对从未 analyze 的表执行 ANALYZE，否则优化器按默认估算选计划。")
    return _item("stats_freshness", "统计信息新鲜度", "ok", 100, "统计信息完整", detail)


def check_table_bloat() -> dict[str, Any]:
    rows = db.query("""
        select c.relname,
               coalesce(s.n_live_tup,0) as live, coalesce(s.n_dead_tup,0) as dead,
               pg_relation_size(c.oid) as bytes
          from pg_class c left join pg_stat_user_tables s on s.relid=c.oid
         where c.relkind='r' and c.relnamespace='public'::regnamespace
           and pg_relation_size(c.oid) > 1024*1024
         order by pg_relation_size(c.oid) desc limit 20
    """)
    bad = []
    for r in rows:
        live, dead = int(r["live"] or 0), int(r["dead"] or 0)
        if live + dead > 0:
            ratio = dead / (live + dead)
            if ratio > 0.2:
                bad.append(f"{r['relname']} 死元组 {ratio*100:.1f}%")
    detail = f"检查了 {len(rows)} 张 >1MB 的表"
    if bad:
        return _item("table_bloat", "表膨胀（死元组）", "warn", 60,
                     f"{len(bad)} 张表死元组比例偏高", detail + "；" + "；".join(bad[:5]),
                     "对这些表执行 VACUUM（注意 OpenTenBase 的 VACUUM 不跨节点传播，需在每个 DN 上执行）。")
    return _item("table_bloat", "表膨胀（死元组）", "ok", 100, "无明显膨胀", detail)


def check_index_health() -> dict[str, Any]:
    idx = db.query("""
        select s.relname as table_name, s.indexrelname as index_name, s.idx_scan,
               pg_relation_size(s.indexrelid) as bytes,
               pg_get_indexdef(i.indexrelid) as def
          from pg_stat_all_indexes s
          join pg_index i on i.indexrelid = s.indexrelid
         where s.schemaname='public'
         order by pg_relation_size(s.indexrelid) desc
    """)
    unused = [r for r in idx if int(r["idx_scan"] or 0) == 0 and int(r["bytes"] or 0) > 1024 * 1024]
    # 重复索引：同表、同列定义
    seen: dict[tuple, list[str]] = {}
    for r in idx:
        d = r["def"] or ""
        key = (r["table_name"], d.split(" USING ")[-1] if " USING " in d else d)
        seen.setdefault(key, []).append(r["index_name"])
    dups = [v for v in seen.values() if len(v) > 1]
    total_unused_kb = sum(int(r["bytes"] or 0) for r in unused) // 1024
    detail = f"索引总数 {len(idx)}；从未被扫描且 >1MB 的 {len(unused)} 个（共 {total_unused_kb} kB）；重复索引组 {len(dups)}"
    if dups:
        return _item("index_health", "索引健康（冗余/未使用）", "warn", 55,
                     f"{len(dups)} 组重复索引", detail + "；" + "；".join(" / ".join(d) for d in dups[:3]),
                     "重复索引只增加写入成本没有查询收益，保留一个即可。")
    if len(unused) >= 3:
        return _item("index_health", "索引健康（冗余/未使用）", "warn", 65,
                     f"{len(unused)} 个未使用的大索引（{total_unused_kb} kB）", detail,
                     "先用 pg_stat_all_indexes 确认观察期足够长，再 DROP 掉低选择度的未使用索引。"
                     "注意主键/唯一约束索引不能删。")
    return _item("index_health", "索引健康（冗余/未使用）", "ok", 100, "索引状况良好", detail)


def check_data_skew() -> dict[str, Any]:
    tables = db.query("""
        select relname, reltuples::bigint as est
          from pg_class
         where relkind='r' and relnamespace='public'::regnamespace
           and reltuples > 10000
         order by reltuples desc limit 3
    """)
    problems = []
    detail_parts = []
    for t in tables:
        counts = db.dn_row_counts(t["relname"])
        vals = [v for v in counts.values() if v >= 0]
        if len(vals) < 2 or sum(vals) == 0:
            continue
        mx, mn = max(vals), min(vals)
        skew = (mx - mn) / mx if mx else 0
        detail_parts.append(f"{t['relname']}: " + " / ".join(f"{k}={v}" for k, v in counts.items()))
        if skew > 0.35:
            problems.append(f"{t['relname']} 偏差 {skew*100:.0f}%")
    detail = "；".join(detail_parts) or "没有 >1 万行的表可检查"
    if problems:
        return _item("data_skew", "数据倾斜", "warn", 60,
                     f"{len(problems)} 张表分布不均", detail + "；" + "；".join(problems),
                     "分片键取值基数过低或取值集中。分片表无法 ALTER DISTRIBUTE BY，"
                     "需要新建表 + 迁移；设计期应选高基数列做分片键。")
    return _item("data_skew", "数据倾斜", "ok", 100, "分布均匀", detail)


def check_slow_log_config() -> dict[str, Any]:
    v = db.scalar("select setting from pg_settings where name='log_min_duration_statement'")
    ms = int(v or -1)
    if ms < 0:
        return _item("slow_log_config", "慢查询日志配置", "warn", 50, "未开启（-1）",
                     "log_min_duration_statement = -1，不会记录任何慢语句",
                     "设置为 500~2000ms，才能用日志做慢查询归因。")
    if ms > 5000:
        return _item("slow_log_config", "慢查询日志配置", "warn", 60,
                     f"阈值过高（{ms} ms）", f"log_min_duration_statement = {ms} ms",
                     "阈值高于 5s 会漏掉绝大多数慢查询。建议 500~2000ms。")
    return _item("slow_log_config", "慢查询日志配置", "ok", 100, f"{ms} ms", "阈值合理")


def check_disk() -> dict[str, Any]:
    d = ssh.disk()
    if not d:
        return _item("disk", "磁盘空间", "unknown", 100, "无法采集（SSH 不可用）")
    worst = max(d["rows"], key=lambda r: r["use_pct"])
    detail = "；".join(f"{r['mount']} {r['use_pct']}% (剩 {r['avail_kb']//1024} MB)" for r in d["rows"])
    if worst["use_pct"] >= 90:
        return _item("disk", "磁盘空间", "critical", 15, f"{worst['mount']} 已用 {worst['use_pct']}%",
                     detail, "磁盘即将写满会导致 WAL 无法写入、集群只读甚至崩溃。立即扩容或清理归档/日志。")
    if worst["use_pct"] >= 80:
        return _item("disk", "磁盘空间", "warn", 60, f"{worst['mount']} 已用 {worst['use_pct']}%",
                     detail, "预留空间不足，建议清理过期日志和备份。")
    return _item("disk", "磁盘空间", "ok", 100, f"最紧张分区 {worst['use_pct']}%", detail)


def check_memory() -> dict[str, Any]:
    m = ssh.memory()
    if not m:
        return _item("memory", "内存与交换", "unknown", 100, "无法采集（SSH 不可用）")
    total = m.get("mem_total_mb") or 0
    avail = m.get("mem_avail_mb") or 0
    sw_total = m.get("swap_total_mb") or 0
    sw_used = m.get("swap_used_mb") or 0
    pct = round(avail / total * 100, 1) if total else 0
    sw_pct = round(sw_used / sw_total * 100, 1) if sw_total else 0
    detail = (f"内存 {total} MB，可用 {avail} MB（{pct}%）；"
              f"swap {sw_used}/{sw_total} MB（{sw_pct}%）；CPU {m.get('cpu')}；负载 {m.get('load')}")
    if pct < 8 or sw_pct > 60:
        return _item("memory", "内存与交换", "critical", 25,
                     f"可用内存仅 {pct}%，swap 使用 {sw_pct}%", detail,
                     "内存严重不足会导致编译/查询被 OOM killer 杀掉。加内存或降低 shared_buffers/连接数。")
    if pct < 20 or sw_pct > 30:
        return _item("memory", "内存与交换", "warn", 60,
                     f"可用内存 {pct}%，swap {sw_pct}%", detail,
                     "内存偏紧，关注是否有大查询或过多连接。")
    return _item("memory", "内存与交换", "ok", 100, f"可用内存 {pct}%", detail)


CHECKS = [
    ("node_status", "集群节点状态", check_node_status),
    ("forward_port", "forward 数据通道端口", check_forward_port),
    ("conn_usage", "连接数使用率", check_conn_usage),
    ("long_transaction", "长事务 / 空闲事务", check_long_transaction),
    ("lock_wait", "锁等待", check_lock_wait),
    ("stats_freshness", "统计信息新鲜度", check_stats_freshness),
    ("table_bloat", "表膨胀（死元组）", check_table_bloat),
    ("index_health", "索引健康（冗余/未使用）", check_index_health),
    ("data_skew", "数据倾斜", check_data_skew),
    ("slow_log_config", "慢查询日志配置", check_slow_log_config),
    ("disk", "磁盘空间", check_disk),
    ("memory", "内存与交换", check_memory),
]


def inspect() -> dict[str, Any]:
    """执行全部检查，返回结构化巡检结果。"""
    items = []
    for cid, name, fn in CHECKS:
        items.append(_safe(fn, cid, name))

    scored = [i for i in items if i["level"] != "unknown"]
    tw = sum(i["weight"] for i in scored)
    raw_score = round(sum(i["score"] * i["weight"] for i in scored) / tw, 1) if tw else 0.0

    has_critical = any(i["level"] == "critical" for i in items)
    # 一票否决：只要有一项 critical，总分上限压到 59.9，
    # 否则会出现"91.6 分但存在严重问题"这种自相矛盾的读数。
    score = min(raw_score, 59.9) if has_critical else raw_score

    if has_critical:
        level = "critical"
    elif score >= 90:
        level = "ok"
    elif score >= 75:
        level = "warn"
    else:
        level = "critical"

    counts = {"ok": 0, "warn": 0, "critical": 0, "unknown": 0}
    for i in items:
        counts[i["level"]] = counts.get(i["level"], 0) + 1

    return {
        "score": score,
        "raw_score": raw_score,
        "capped": has_critical,
        "level": level,
        "counts": counts,
        "checks": items,
        "critical_items": [i for i in items if i["level"] == "critical"],
        "warn_items": [i for i in items if i["level"] == "warn"],
        "generated_at": _now(),
        "cluster": {
            "version": db.server_version(),
            "nodes": db.nodes(),
        },
    }


def _now() -> str:
    from datetime import datetime

    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _fallback_narrative(result: dict[str, Any]) -> str:
    lines = [f"## 巡检结论：健康分 {result['score']} / 100（{ {'ok':'正常','warn':'存在隐患','critical':'存在严重问题'}[result['level']] }）", ""]
    if result["critical_items"]:
        lines.append("### 立刻处理")
        for i in result["critical_items"]:
            lines.append(f"- **{i['name']}**：{i['value']}。{i['advice']}")
        lines.append("")
    if result["warn_items"]:
        lines.append("### 建议优化")
        for i in result["warn_items"]:
            lines.append(f"- **{i['name']}**：{i['value']}。{i['advice']}")
        lines.append("")
    ok_items = [i for i in result["checks"] if i["level"] == "ok"]
    if ok_items:
        lines.append("### 正常项")
        lines.append("、".join(i["name"] for i in ok_items))
        lines.append("")
    lines.append(f"巡检时间 {result['generated_at']}，共执行 {len(result['checks'])} 项检查。")
    return "\n".join(lines)


def report(use_llm: bool = True) -> dict[str, Any]:
    """巡检 + 生成自然语言报告。"""
    result = inspect()
    narrative = None
    source = "rule"

    if use_llm and llm.available():
        brief = []
        for i in result["checks"]:
            brief.append(f"[{i['level']}] {i['name']}：{i['value']}｜{i['detail'][:160]}｜建议：{i['advice'][:160]}")
        prompt = (
            "下面是 OpenTenBase 集群的自动化巡检原始结果，请写一份给运维负责人看的巡检报告。\n"
            "要求：\n"
            "1. 开头一句话结论（健康分 + 是否可放心使用）。\n"
            "2. 按「严重问题 / 隐患 / 正常」三段组织，严重问题必须给出可执行的处置命令或 SQL。\n"
            "3. 不要重复罗列所有数据，只讲有价值的部分，控制在 500 字以内。\n"
            "4. 如果某项是 unknown（无法采集），说明原因即可，不要编造数据。\n\n"
            f"健康分：{result['score']}，等级：{result['level']}\n"
            f"集群版本：{result['cluster']['version']}\n"
            + "\n".join(brief)
        )
        narrative = llm.chat_or_none(llm.BASE_SYSTEM, prompt)
        if narrative:
            source = "llm"

    if not narrative:
        narrative = _fallback_narrative(result)

    return {"ok": True, "result": result, "narrative": narrative, "narrative_source": source}


def diagnose_from_question(question: str) -> dict[str, Any]:
    """把巡检结果 + 知识库一起喂给 LLM，回答用户的针对性问题。"""
    result = inspect()
    hits = knowledge.search(question, top_k=3)
    brief = "\n".join(
        f"[{i['level']}] {i['name']}：{i['value']}｜{i['detail'][:120]}｜{i['advice'][:120]}"
        for i in result["checks"]
    )
    prompt = (
        f"用户问题：{question}\n\n"
        f"当前集群巡检结果（健康分 {result['score']}）：\n{brief}\n\n"
        f"知识库参考：\n{knowledge.context_block(hits, 3000)}\n\n"
        "请基于上面的真实巡检数据和知识库回答用户问题。要求：先给结论，再给具体可执行的命令或 SQL，"
        "控制在 400 字以内；如果数据不足以回答，明确说需要看哪些指标。"
    )
    text = llm.chat_or_none(llm.BASE_SYSTEM, prompt)
    return {
        "ok": True,
        "question": question,
        "answer": text or "（LLM 不可用）请参考巡检结果中的严重项与隐患项。",
        "source": "llm" if text else "rule",
        "health_score": result["score"],
        "knowledge_hits": [{"id": r["case"]["id"], "title": r["case"]["title"], "score": r["score"]} for r in hits],
    }
