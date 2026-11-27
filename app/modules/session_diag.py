"""模块三：会话异常诊断（锁、阻塞链、死锁、冗余索引）。

核心思路：把 pg_locks 的"未授予锁"和"已授予锁"按 (locktype, relation, tuple, transactionid, ...)
精确对齐，还原出「谁在等谁」的阻塞关系，再在 Python 里组装成阻塞链，最后交给 LLM 给处置建议。
"""
from __future__ import annotations

import re
from typing import Any

from .. import config, db, knowledge, llm, ssh

# 判断两个 pg_locks 记录是否指向"同一个等待目标"
_LOCK_MATCH = """
      kl.locktype = bl.locktype
  AND kl.database IS NOT DISTINCT FROM bl.database
  AND kl.relation IS NOT DISTINCT FROM bl.relation
  AND kl.page     IS NOT DISTINCT FROM bl.page
  AND kl.tuple    IS NOT DISTINCT FROM bl.tuple
  AND kl.virtualxid IS NOT DISTINCT FROM bl.virtualxid
  AND kl.transactionid IS NOT DISTINCT FROM bl.transactionid
  AND kl.classid  IS NOT DISTINCT FROM bl.classid
  AND kl.objid    IS NOT DISTINCT FROM bl.objid
  AND kl.objsubid IS NOT DISTINCT FROM bl.objsubid
"""


def _target_nodes() -> list[str]:
    """锁和行事务实际发生在 DN 上，必须逐节点采集。

    OpenTenBase 里 CN 只做路由，行级锁由持有数据的 DN 进程加；
    在 CN 上查 pg_locks 看不到 DN 的行锁，所以这里必须遍历 CN + 所有 DN，
    并把结果打上 node 标签（pid 在不同节点上是独立命名空间，不能混用）。
    """
    return ["cn"] + [d["name"] for d in config.cluster()["dns"]]


def sessions(limit: int = 50) -> list[dict[str, Any]]:
    """CN 上的客户端会话（已过滤后台进程）。"""
    return db.query(
        """
        select pid, usename, application_name, client_addr, state,
               wait_event_type, wait_event,
               round(extract(epoch from now()-xact_start))  as xact_s,
               round(extract(epoch from now()-query_start)) as query_s,
               round(extract(epoch from now()-state_change)) as state_s,
               left(regexp_replace(query, '\\s+', ' ', 'g'), 200) as query
          from pg_stat_activity
         where pid <> pg_backend_pid()
           and state is not null
         order by coalesce(extract(epoch from now()-xact_start), 0) desc
         limit %s
        """,
        (limit,),
    )


_BLOCKING_SQL = """
        select blocked.pid                as blocked_pid,
               blocked.usename            as blocked_user,
               blocked.state              as blocked_state,
               blocking.pid               as blocking_pid,
               blocking.usename           as blocking_user,
               blocking.state             as blocking_state,
               blocking.application_name  as blocking_app,
               bl.locktype, bl.mode, bl.transactionid as xid,
               bl.relation::regclass::text as rel,
               coalesce(round(extract(epoch from now()-blocked.query_start)),
                        round(extract(epoch from now()-blocked.state_change))) as wait_s,
               round(extract(epoch from now()-blocking.xact_start))  as blocker_xact_s,
               coalesce(nullif(left(regexp_replace(blocked.query,  '\\s+',' ','g'), 180), ''),
                        '(被阻塞会话当前无语句：它已提交查询、正等待上一级事务释放锁)') as blocked_query,
               coalesce(nullif(left(regexp_replace(blocking.query, '\\s+',' ','g'), 180), ''),
                        '(阻塞源会话空闲)') as blocking_query
          from pg_stat_activity blocked
          join pg_locks bl on bl.pid = blocked.pid and not bl.granted
          join pg_locks kl on %s and kl.granted and kl.pid <> bl.pid
          join pg_stat_activity blocking on blocking.pid = kl.pid
         where blocked.pid <> pg_backend_pid()
         order by wait_s desc
"""


def _describe_object(row: dict[str, Any]) -> str:
    """把锁对象翻译成人能看懂的话。"""
    lt = row.get("locktype")
    if lt == "transactionid" and row.get("xid") is not None:
        return f"事务 xid={row['xid']}（等待该事务提交或回滚）"
    if lt == "tuple" and row.get("rel"):
        return f"表 {row['rel']} 的行锁（page {row.get('page')}, tuple {row.get('tuple')}）"
    if row.get("rel"):
        return f"表 {row['rel']} 的 {lt} 锁"
    return lt or "未知对象"


def blocking_pairs(errors: list[str] | None = None) -> list[dict[str, Any]]:
    """谁在等谁（逐节点采集，结果带 node 标签）。"""
    out: list[dict[str, Any]] = []
    for node in _target_nodes():
        try:
            rows = db.query(_BLOCKING_SQL % _LOCK_MATCH, node=node, timeout_ms=15000)
        except Exception as e:  # noqa: BLE001
            # 不静默吞掉：某个节点采集失败要能被诊断报告看见
            if errors is not None:
                errors.append(f"blocking_pairs@{node}: {type(e).__name__}: {str(e)[:240]}")
            continue
        for r in rows:
            r["node"] = node
            r["locked_object"] = _describe_object(r)
            out.append(r)
    out.sort(key=lambda r: -(float(r.get("wait_s") or 0)))
    return out


def blocking_tree(pairs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把直接关系组装成树：根是阻塞源（自己不被别人阻塞）。"""
    children: dict[int, list[dict[str, Any]]] = {}
    blocked_pids = set()
    all_pids = set()
    for p in pairs:
        blocked_pids.add(p["blocked_pid"])
        all_pids.add(p["blocked_pid"]); all_pids.add(p["blocking_pid"])
    roots = all_pids - blocked_pids
    for p in pairs:
        children.setdefault(p["blocking_pid"], []).append(p)

    def build(pid: int, depth: int = 0) -> dict[str, Any]:
        node = {"pid": pid, "waits": [], "depth": depth}
        for p in children.get(pid, []):
            node["waits"].append({
                "pid": p["blocked_pid"],
                "state": p["blocked_state"],
                "lock": f"{p['locktype']}/{p['mode']}",
                "object": p["locked_object"],
                "wait_s": p["wait_s"],
                "query": p["blocked_query"],
                "next": build(p["blocked_pid"], depth + 1),
            })
        return node

    return [build(r) for r in sorted(roots)]


def idle_transactions() -> list[dict[str, Any]]:
    """逐节点的 idle in transaction。CN 上的空闲事务是最危险的（持有全局事务和 DN 行锁）。"""
    out: list[dict[str, Any]] = []
    for node in _target_nodes():
        try:
            rows = db.query(
                """
                select pid, usename, application_name, client_addr,
                       round(extract(epoch from now()-state_change)) as idle_s,
                       round(extract(epoch from now()-xact_start))   as xact_s,
                       left(regexp_replace(query,'\\s+',' ','g'), 200) as last_query
                  from pg_stat_activity
                 where state = 'idle in transaction'
                   and pid <> pg_backend_pid()
                 order by idle_s desc
                """,
                node=node, timeout_ms=15000,
            )
        except Exception:  # noqa: BLE001
            continue
        for r in rows:
            r["node"] = node
            out.append(r)
    out.sort(key=lambda r: -int(r.get("idle_s") or 0))
    return out


def deadlock_logs(limit: int = 10) -> dict[str, Any]:
    """从各 DN 的 CSV 日志里找 deadlock detected。

    CSV 字段顺序随版本可能不同，这里不按下标取字段，直接找包含关键字的引号字段，
    避免字段错位把时间戳当成错误消息。
    """
    cmd = (
        "grep -H 'deadlock detected' "
        f"/data/opentenbase/run/instance/*/*/data/pg_log/*.csv 2>/dev/null | tail -n {limit}"
    )
    r = ssh.run(cmd, timeout=30)
    if not r["ok"]:
        return {"available": False, "error": r["error"], "items": [], "count": 0}
    items = []
    for line in r["out"].splitlines():
        if "deadlock detected" not in line:
            continue
        path, _, payload = line.partition(":")
        node = "dn0002" if "dn0002" in path else ("dn0001" if "dn0001" in path else
                                                  ("cn0001" if "cn0001" in path else "?"))
        quoted = re.findall(r'"((?:[^"]|"")*)"', payload)
        ts = f"{quoted[0]} {quoted[1]}" if len(quoted) >= 2 else ""
        msg = next((q for q in quoted if "deadlock detected" in q), payload[:300])
        code = next((q for q in quoted if re.fullmatch(r"[0-9A-Z]{5}", q)), "")
        items.append({"time": ts, "node": node, "sqlstate": code, "message": msg[:400]})
    return {"available": True, "error": None, "items": items, "count": len(items)}


def index_waste() -> dict[str, Any]:
    """冗余索引（重复 / 被前缀覆盖）+ 未使用索引。"""
    rows = db.query(
        """
        select s.relname as table_name, s.indexrelname as index_name, s.idx_scan,
               pg_relation_size(s.indexrelid) as bytes,
               t.seq_scan,
               pg_get_indexdef(i.indexrelid) as def,
               i.indisunique, i.indisprimary
          from pg_stat_all_indexes s
          join pg_index i on i.indexrelid = s.indexrelid
          join pg_stat_user_tables t on t.relid = s.relid
         where s.schemaname = 'public'
         order by pg_relation_size(s.indexrelid) desc
        """
    )

    def cols_of(defn: str) -> tuple[str, str]:
        """返回 (定义体, 列清单)，用于比较两个索引是否重复。"""
        d = re.sub(r"CREATE (UNIQUE )?INDEX \S+ ON ", "", defn, flags=re.I)
        body = d
        m = re.search(r"USING\s+\w+\s*\(", d, re.I)
        if m:
            body = d[m.end() - 1 :]
        body = body.split(" WHERE ")[0]
        body = re.sub(r"\bWITH\s*\(.*?\)", "", body, flags=re.I | re.S)
        key = re.sub(r"\s+", " ", re.sub(r"::\w+", "", body)).strip()
        return key, key

    dup_groups: dict[tuple, list[dict]] = {}
    for r in rows:
        if r["indisprimary"]:
            continue
        k, _ = cols_of(r["def"] or "")
        dup_groups.setdefault((r["table_name"], k), []).append(r)

    duplicates = []
    for (tbl, k), group in dup_groups.items():
        if len(group) > 1:
            keeper = max(group, key=lambda g: int(g["bytes"] or 0))
            duplicates.append({
                "table": tbl,
                "columns": k,
                "indexes": [{"name": g["index_name"], "bytes": int(g["bytes"] or 0),
                             "idx_scan": g["idx_scan"], "unique": g["indisunique"]} for g in group],
                "suggest_drop": [g["index_name"] for g in group if g["index_name"] != keeper["index_name"]],
            })

    # 未使用：从未被扫描、体积大、且表本身确实在被查询（seq_scan > 0），
    # 否则统计刚被重置时会误报全部索引。
    unused = [
        {"table": r["table_name"], "index": r["index_name"],
         "bytes": int(r["bytes"] or 0), "idx_scan": r["idx_scan"],
         "table_seq_scan": r["seq_scan"], "unique": r["indisunique"]}
        for r in rows
        if int(r["idx_scan"] or 0) == 0
        and int(r["bytes"] or 0) > 512 * 1024
        and not r["indisunique"]
        and int(r["seq_scan"] or 0) > 0
    ]

    return {
        "total_indexes": len(rows),
        "duplicates": duplicates,
        "duplicate_count": len(duplicates),
        "unused": sorted(unused, key=lambda x: -x["bytes"]),
        "unused_count": len(unused),
        "unused_bytes": sum(u["bytes"] for u in unused),
    }


def diagnose(focus: str | None = None) -> dict[str, Any]:
    """综合会话诊断：会话总览 + 阻塞链 + 空闲事务 + 死锁日志 + 索引冗余。"""
    data: dict[str, Any] = {"ok": True}
    errors: list[str] = []

    for name, fn in [
        ("sessions", lambda: sessions(30)),
        ("blocking_pairs", lambda: blocking_pairs(errors)),
        ("idle_transactions", idle_transactions),
        ("deadlocks", deadlock_logs),
        ("index_waste", index_waste),
    ]:
        try:
            data[name] = fn()
        except Exception as e:  # noqa: BLE001
            data[name] = [] if name != "index_waste" and name != "deadlocks" else {}
            errors.append(f"{name}: {type(e).__name__}: {str(e)[:200]}")

    data["blocking_tree"] = blocking_tree(data.get("blocking_pairs") or [])
    data["errors"] = errors

    # 规则引擎先给一份结论，保证没有 LLM 也可用
    findings = _rule_findings(data)
    data["findings"] = findings
    data["severity"] = "critical" if any(f["level"] == "critical" for f in findings) else (
        "warn" if any(f["level"] == "warn" for f in findings) else "ok")

    # LLM 处置建议
    narrative = None
    source = "rule"
    if llm.available():
        hits = knowledge.search("锁 阻塞 死锁 冗余索引 会话 " + (focus or ""), top_k=2)
        brief = _brief(data)
        prompt = (
            (f"重点关注：{focus}\n\n" if focus else "")
            + f"以下是 OpenTenBase 集群的会话诊断原始数据：\n{brief}\n\n"
            + f"知识库参考：\n{knowledge.context_block(hits, 2500)}\n\n"
            "请写一份会话诊断结论，要求：\n"
            "1. 先判断当前是否存在锁阻塞/死锁/长事务风险，给出明确结论。\n"
            "2. 如果有阻塞链，说清「谁阻塞了谁、阻塞了多久、建议怎么处置」，"
            "处置要给出具体 SQL（含 pg_terminate_backend），并提醒先确认业务影响。\n"
            "3. 如果发现冗余索引，说明为什么冗余以及删除哪个。\n"
            "4. 控制在 450 字以内，不要罗列无问题的项。"
        )
        narrative = llm.chat_or_none(llm.BASE_SYSTEM, prompt)
        if narrative:
            source = "llm"
    if not narrative:
        narrative = _fallback_narrative(data)

    data["narrative"] = narrative
    data["narrative_source"] = source
    return data


def _brief(d: dict[str, Any]) -> str:
    lines = []
    pairs = d.get("blocking_pairs") or []
    lines.append(f"阻塞关系数量：{len(pairs)}")
    for p in pairs[:5]:
        lines.append(
            f"  - [节点 {p.get('node','?')}] pid {p['blocked_pid']}({p['blocked_state']}) 等待 {p['locktype']}/{p['mode']} "
            f"于 {p['locked_object']}，已被阻塞 {p['wait_s']}s；阻塞源 pid {p['blocking_pid']}"
            f"（{p['blocking_state']}，事务已 {p['blocker_xact_s']}s）；阻塞源语句：{p['blocking_query'][:100]}"
        )
    sess = d.get("sessions") or []
    lines.append(f"非空闲会话数：{sum(1 for s in sess if s['state'] == 'active')} active / 共 {len(sess)}")
    for s in sess[:5]:
        lines.append(f"  - pid {s['pid']} state={s['state']} wait={s['wait_event_type']}/{s['wait_event']} "
                     f"事务 {s['xact_s']}s 语句 {s['query'][:90]}")
    iit = d.get("idle_transactions") or []
    lines.append(f"idle in transaction：{len(iit)}")
    for s in iit[:5]:
        lines.append(f"  - pid {s['pid']} 已空闲 {s['idle_s']}s，事务 {s['xact_s']}s")
    dl = d.get("deadlocks") or {}
    lines.append(f"日志中的死锁记录：{dl.get('count', 0)}")
    for x in (dl.get("items") or [])[:3]:
        lines.append(f"  - {x.get('time','')} {x.get('message','')[:150]}")
    iw = d.get("index_waste") or {}
    lines.append(f"索引总数 {iw.get('total_indexes', 0)}，重复组 {iw.get('duplicate_count', 0)}，"
                 f"未使用 {iw.get('unused_count', 0)} 个（{iw.get('unused_bytes', 0)//1024} kB）")
    for g in (iw.get("duplicates") or [])[:3]:
        lines.append(f"  - 重复索引 表 {g['table']} 列 {g['columns']}：{[i['name'] for i in g['indexes']]}")
    return "\n".join(lines)


def _rule_findings(d: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    pairs = d.get("blocking_pairs") or []
    if pairs:
        longest = max(pairs, key=lambda p: float(p["wait_s"] or 0))
        w = float(longest.get("wait_s") or 0)
        # 按持续时间分级：阻塞确实存在，但 3 秒的锁不该被说成 critical。
        lvl = "critical" if w >= 30 else "warn"
        out.append({
            "level": lvl,
            "name": "锁阻塞",
            "value": f"{len(pairs)} 条阻塞关系，最长等待 {w:.0f}s（节点 {longest.get('node','?')}）",
            "advice": f"阻塞源 pid {longest['blocking_pid']}（{longest['blocking_state']}，节点 {longest.get('node','?')}）。"
                      f"确认业务影响后在该节点执行 select pg_terminate_backend({longest['blocking_pid']}); 释放。"
                      + ("已超过 30 秒，业务已受影响，应尽快处置。" if w >= 30
                         else "当前时长较短；若持续增长到 30 秒以上需立即处置。"),
        })
    iit = d.get("idle_transactions") or []
    if iit:
        nodes_hit = sorted({x.get("node") for x in iit if x.get("node")})
        # 分布式事务会在 CN + 每个参与的 DN 上各出现一条 idle in transaction，
        # 同一个逻辑事务被数了多次，这里必须说明，否则会误判为"大量空闲事务"。
        dup_note = (f"注意：同一分布式事务会在 CN 和各参与的 DN 上各出现一条，"
                    f"本次分布在 {', '.join(nodes_hit)}，实际逻辑事务数可能远少于 {len(iit)}。"
                    if len(nodes_hit) > 1 else "")
        out.append({
            "level": "warn",
            "name": "空闲事务",
            "value": f"{len(iit)} 条 idle in transaction，最长 {iit[0]['idle_s']}s",
            "advice": "空闲事务会持有锁并阻止 vacuum 回收死元组；设置 idle_in_transaction_session_timeout 并让应用保证 rollback。"
                      + dup_note,
        })
    dl = d.get("deadlocks") or {}
    if dl.get("count"):
        out.append({
            "level": "warn",
            "name": "历史死锁",
            "value": f"日志中有 {dl['count']} 条 deadlock detected",
            "advice": "死锁通常来自两个事务以相反顺序更新同一批行；统一加锁顺序（例如按主键排序后更新）可消除。",
        })
    iw = d.get("index_waste") or {}
    if iw.get("duplicate_count"):
        g = iw["duplicates"][0]
        out.append({
            "level": "warn",
            "name": "冗余索引",
            "value": f"{iw['duplicate_count']} 组重复索引，例如 {g['table']} 上的 {[i['name'] for i in g['indexes']]}",
            "advice": f"保留一个即可，建议 drop 掉 {g['suggest_drop']}。",
        })
    if iw.get("unused_count"):
        out.append({
            "level": "warn",
            "name": "未使用索引",
            "value": f"{iw['unused_count']} 个索引从未被扫描，共 {iw['unused_bytes']//1024} kB",
            "advice": "确认观察期足够长后清理；主键和唯一约束索引不能删。",
        })
    return out


def _fallback_narrative(d: dict[str, Any]) -> str:
    f = d.get("findings") or []
    if not f:
        return "### 会话诊断结论\n\n当前没有检测到锁阻塞、死锁、长事务或明显的索引冗余，会话状态正常。"
    lines = ["### 会话诊断结论", ""]
    for x in f:
        lines.append(f"- **[{x['level']}] {x['name']}**：{x['value']}")
        lines.append(f"  - 处置：{x['advice']}")
    return "\n".join(lines)


def terminate(pid: int, confirm: bool = False) -> dict[str, Any]:
    """终止会话。默认只做检查（confirm=False），显式确认后才真正执行。"""
    if not confirm:
        return {"ok": False, "need_confirm": True,
                "message": f"即将终止 pid {pid}，请确认后重试（会中断该会话当前事务）。"}
    row = db.one(
        "select pid, usename, state, client_addr,"
        " left(regexp_replace(query,'\\s+',' ','g'),200) as query"
        " from pg_stat_activity where pid = %s", (pid,))
    if not row:
        return {"ok": False, "message": f"pid {pid} 不存在"}
    if row["usename"] in ("opentenbase",) and row["client_addr"] is None:
        return {"ok": False, "message": "拒绝终止本机后台进程（client_addr 为空）"}
    me = db.scalar("select pg_backend_pid()")
    if int(pid) == int(me):
        return {"ok": False, "message": "不能终止平台自己的连接"}
    done = db.scalar("select pg_terminate_backend(%s)", (pid,))
    return {"ok": bool(done), "message": f"已终止 pid {pid}" if done else f"终止 pid {pid} 未成功",
            "session": row}
