"""模块五：SQL 审核（上线前拦截全表扫描、大事务等高风险 SQL）。

两层审核：
1. 静态审核 —— 纯文本分析，不需要连库，能拦下「UPDATE 无 WHERE」这类灾难性语句。
2. 计划审核 —— 对可 EXPLAIN 的语句取执行计划，识别全表扫描、数据重分布、未下推。

安全约束：审核阶段**只执行 EXPLAIN，绝不执行原语句**（EXPLAIN 本身不产生副作用）。
"""
from __future__ import annotations

import re
from typing import Any

from .. import db, knowledge, llm

# 审核策略：可以按团队规范调整阈值
POLICY = {
    "seq_scan_block_bytes": 200 * 1024 * 1024,   # 超过 200MB 的表全表扫 → 阻断
    "seq_scan_warn_bytes": 5 * 1024 * 1024,      # 超过 5MB → 警告
    "in_list_warn": 200,                          # IN 列表超过 200 个值 → 警告
    "select_star_warn": True,
}

_DML_RE = re.compile(r"^\s*(insert|update|delete|merge)\b", re.I)
_DDL_RE = re.compile(r"^\s*(create|alter|drop|truncate|grant|revoke)\b", re.I)
_SELECT_RE = re.compile(r"^\s*(select|with)\b", re.I)
_WHERE_RE = re.compile(r"\bwhere\b", re.I)
_LIMIT_RE = re.compile(r"\blimit\b", re.I)
_ORDER_RE = re.compile(r"\border\s+by\b", re.I)
_FUNC_ON_COL_RE = re.compile(
    r"\b(upper|lower|substr|substring|to_char|to_timestamp|date|cast|coalesce|abs)\s*\(\s*([a-z_][a-z0-9_]*)\s*\)",
    re.I,
)
_CAST_ON_COL_RE = re.compile(r"\b([a-z_][a-z0-9_]*)\s*::\s*([a-z][a-z0-9_]{1,20})", re.I)
_LIKE_LEADING = re.compile(r"like\s+'%", re.I)
_NOT_IN_RE = re.compile(r"\bnot\s+in\s*\(", re.I)
_CARTESIAN_RE = re.compile(r"\bfrom\s+\w+(\s+\w+)?\s*,\s*\w+", re.I)


def _finding(level: str, code: str, title: str, detail: str, advice: str,
             blocking: bool = False) -> dict[str, Any]:
    return {"level": level, "code": code, "title": title, "detail": detail,
            "advice": advice, "blocking": blocking}


# ---------------------------------------------------------------- 静态规则

def static_audit(sql: str) -> list[dict[str, Any]]:
    s = sql.strip().rstrip(";")
    low = s.lower()
    f: list[dict[str, Any]] = []

    if not s:
        return [_finding("block", "empty", "SQL 为空", "", "请输入要审核的 SQL", blocking=True)]

    # 1) UPDATE / DELETE 无 WHERE —— 灾难级
    if _DML_RE.match(s) and not _WHERE_RE.search(s):
        kind = s.split()[0].upper()
        f.append(_finding(
            "block", "dml_without_where", f"{kind} 语句没有 WHERE 条件",
            "将影响全表所有行，等于一次大事务批量改写/删除",
            f"补上 WHERE 限定范围；确认确实要全表操作时改用分批执行（LIMIT + 循环），避免长事务和锁表。",
            blocking=True))

    # 2) SELECT *
    if _SELECT_RE.match(s) and re.search(r"select\s+\*", low):
        f.append(_finding(
            "warn", "select_star", "使用了 SELECT *",
            "会把所有列（包括不需要的大字段）都读出来，增加 IO 和网络传输，"
            "还会让覆盖索引（Index Only Scan）失效",
            "显式列出真正需要的列；只查索引列时可以直接走 Index Only Scan。"))

    # 3) 列上的类型转换
    m = _CAST_ON_COL_RE.search(s)
    if m:
        col, typ = m.group(1), m.group(2)
        f.append(_finding(
            "warn", "cast_on_column", f"在列 {col} 上做了类型转换（::{typ}）",
            f"命中片段：{m.group(0)}",
            f"索引里存的是列的原值，对列做转换会让索引失效退化为全表扫描。"
            f"改成转换常量：{col} = '...'::{typ}，或为表达式单独建表达式索引。"))

    # 4) 列上的函数
    m2 = _FUNC_ON_COL_RE.search(s)
    if m2 and m2.group(2).lower() not in ("select",):
        f.append(_finding(
            "warn", "func_on_column", f"在列 {m2.group(2)} 上套了函数 {m2.group(1)}()",
            f"命中片段：{m2.group(0)}",
            "除非存在完全匹配的表达式索引，否则该列上的普通索引不会被使用。"
            f"可建表达式索引 CREATE INDEX ON 表 ({m2.group(1)}({m2.group(2)}))。"))

    # 5) 前置通配 LIKE
    if _LIKE_LEADING.search(s):
        f.append(_finding(
            "warn", "leading_wildcard", "LIKE 以 % 开头",
            "前置通配符无法利用 B-tree 索引做前缀范围扫描",
            "改成前缀匹配 LIKE 'abc%'（配合 collate \"C\" 索引）；确实需要全文模糊匹配请用 pg_trgm 的 GIN 索引。"))

    # 6) NOT IN
    if _NOT_IN_RE.search(s):
        f.append(_finding(
            "warn", "not_in", "使用了 NOT IN",
            "NOT IN 遇到 NULL 会返回空结果集，且通常无法走索引",
            "改用 NOT EXISTS 或 LEFT JOIN ... IS NULL。"))

    # 7) 超长 IN 列表
    for m3 in re.finditer(r"in\s*\(([^)]*)\)", low):
        cnt = m3.group(1).count(",") + 1
        if cnt > POLICY["in_list_warn"]:
            f.append(_finding(
                "warn", "long_in_list", f"IN 列表有 {cnt} 个值",
                "超长 IN 列表解析开销大，且难以走索引",
                "改成 JOIN 一张临时表，或用 = ANY(ARRAY[...])，或分批查询。"))
            break

    # 8) 隐式笛卡尔积
    if _CARTESIAN_RE.search(s) and _SELECT_RE.match(s):
        f.append(_finding(
            "warn", "cartesian", "FROM 子句里有多表逗号连接",
            "如果没有等值连接条件就是笛卡尔积，行数是两表行数相乘",
            "改用显式 JOIN ... ON，并确认连接条件能走索引。"))

    # 9) ORDER BY 无 LIMIT
    if _SELECT_RE.match(s) and _ORDER_RE.search(s) and not _LIMIT_RE.search(s):
        f.append(_finding(
            "info", "order_without_limit", "ORDER BY 没有 LIMIT",
            "需要对全部结果排序，数据量大时会落盘",
            "确认是否真的需要全量排序；需要时给排序列建索引让 ORDER BY 免排序。"))

    # 10) DELETE / UPDATE 全表（truncate 提醒）
    if re.match(r"^\s*truncate\b", low):
        f.append(_finding(
            "warn", "truncate", "使用了 TRUNCATE",
            "TRUNCATE 会立刻清空全表并持有 ACCESS EXCLUSIVE 锁，且不写 WAL 行日志、不可回滚到中间状态",
            "确认是测试环境或已备份；TRUNCATE 之后记得 ANALYZE，否则统计信息还停留在清空前的状态。"))

    # 11) DDL 在线风险
    if re.match(r"^\s*create\s+(unique\s+)?index\b", low) and "concurrently" not in low:
        f.append(_finding(
            "info", "index_not_concurrent", "建索引没有用 CONCURRENTLY",
            "普通 CREATE INDEX 会持有 SHARE 锁，阻塞该表的写入直到索引建完",
            "在线业务用 CREATE INDEX CONCURRENTLY（注意它不能在事务块里执行）。"))

    return f


# ---------------------------------------------------------------- 计划审核

def plan_audit(sql: str) -> tuple[list[dict[str, Any]], str | None]:
    """只做 EXPLAIN，不执行原语句。"""
    if not (_SELECT_RE.match(sql) or _DML_RE.match(sql) or _DDL_RE.match(sql)):
        return [], None
    try:
        plan = db.explain(sql, analyze=False)
    except Exception as e:  # noqa: BLE001
        return [_finding("info", "explain_failed", "无法获取执行计划",
                         f"{type(e).__name__}: {str(e)[:300]}",
                         "通常是语法错误或对象不存在；请先修正 SQL。")], None

    f: list[dict[str, Any]] = []
    low = plan.lower()
    sizes = {}
    try:
        sizes = {r["relname"]: int(r["total_bytes"]) for r in db.table_size_rows()}
    except Exception:  # noqa: BLE001
        pass

    if "distribute results by" in low:
        f.append(_finding(
            "warn", "redistribute", "存在数据重分布（Distribute results by）",
            "JOIN 键与分片键不一致，两表数据要重新哈希分发",
            "把 JOIN 条件改成分片键对齐，或把维表改成复制表。"))

    if "remote fast query execution" not in low and "remote subquery scan on all" in low:
        f.append(_finding(
            "info", "broadcast", "查询被广播到全部 DN",
            "无法收敛到单节点，各 DN 算局部结果后由 CN 汇总",
            "带上分片键的等值条件可收敛到单节点并完整下推。"))

    for tbl in set(re.findall(r"Seq Scan on (\w+)", plan)):
        b = sizes.get(tbl, 0)
        if b >= POLICY["seq_scan_block_bytes"]:
            f.append(_finding(
                "block", "seq_scan_large", f"大表 {tbl} 全表扫描（{b // 1024 // 1024} MB）",
                f"超过阻断阈值 {POLICY['seq_scan_block_bytes'] // 1024 // 1024} MB",
                f"没有可用的过滤索引。为 {tbl} 建索引，或补上分片键/分区键条件缩小扫描范围。",
                blocking=True))
        elif b >= POLICY["seq_scan_warn_bytes"]:
            f.append(_finding(
                "warn", "seq_scan", f"表 {tbl} 全表扫描（{b // 1024 // 1024} MB）",
                f"超过警告阈值 {POLICY['seq_scan_warn_bytes'] // 1024 // 1024} MB",
                "检查过滤条件是否命中索引；小表全表扫是合理的，大表要尽量避免。"))
    return f, plan


# ---------------------------------------------------------------- 汇总

def audit(sql: str, use_llm: bool = True) -> dict[str, Any]:
    s = (sql or "").strip()
    findings = static_audit(s)
    plan = None
    try:
        pf, plan = plan_audit(s)
        findings.extend(pf)
    except Exception as e:  # noqa: BLE001
        findings.append(_finding("info", "plan_error", "计划审核异常",
                                 f"{type(e).__name__}: {str(e)[:200]}", "可忽略，静态审核已完成。"))

    blocking = [x for x in findings if x["blocking"]]
    warns = [x for x in findings if x["level"] == "warn"]
    if blocking:
        verdict, risk = "block", 90
    elif warns:
        verdict, risk = "warn", 55
    elif findings:
        verdict, risk = "pass_with_notes", 20
    else:
        verdict, risk = "pass", 0

    result = {
        "ok": True, "sql": s, "verdict": verdict, "risk_score": risk,
        "blocking_count": len(blocking), "warn_count": len(warns),
        "findings": findings, "plan": plan,
        "summary": {
            "block": f"拦截：发现 {len(blocking)} 条阻断级问题",
            "warn": f"警告：发现 {len(warns)} 条风险，建议修改后再上线",
            "pass_with_notes": "通过（有提示项）",
            "pass": "通过：未发现风险",
        }[verdict],
    }

    narrative, source = None, "rule"
    if use_llm and findings and llm.available():
        hits = knowledge.search(s + " " + " ".join(x["title"] for x in findings), top_k=2)
        prompt = (
            f"请审核下面这条 OpenTenBase SQL，给出上线建议。\n\nSQL：\n{s}\n\n"
            f"执行计划：\n{plan or '(未取到)'}\n\n"
            f"规则引擎结论：{result['summary']}\n"
            + "\n".join(f"- [{x['level']}] {x['title']}：{x['detail']}" for x in findings)
            + f"\n\n知识库参考：\n{knowledge.context_block(hits, 2000)}\n\n"
            "输出要求：1) 一句话给结论（能否上线）；2) 必须修改的问题及改法（可执行 SQL）；"
            "3) 建议优化的问题；4) 300 字以内。不要编造索引名或表结构。"
        )
        narrative = llm.chat_or_none(llm.BASE_SYSTEM, prompt)
        if narrative:
            source = "llm"

    if not narrative:
        lines = [f"### 审核结论：{result['summary']}", ""]
        for x in findings:
            tag = {"block": "阻断", "warn": "警告", "info": "提示"}[x["level"]]
            lines.append(f"- **[{tag}] {x['title']}**")
            lines.append(f"  - 问题：{x['detail']}")
            lines.append(f"  - 建议：{x['advice']}")
        narrative = "\n".join(lines)

    result["narrative"] = narrative
    result["narrative_source"] = source
    return result
