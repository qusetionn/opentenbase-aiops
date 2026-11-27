"""数据库访问层：连接池、查询封装、节点探测。

设计要点
- 所有只读诊断都走本模块，统一加 statement_timeout，避免把平台自己拖死。
- CN 用连接池；DN 直连（诊断频率低，且需要看到 DN 本地计划）。
- 结果统一成 list[dict]，方便直接 JSON 化给前端。
"""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path
from typing import Any, Iterable

_ROOT = Path(__file__).resolve().parent.parent
for extra in (_ROOT / ".pywheels", _ROOT.parent / ".pywheels"):
    if extra.exists() and str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

import psycopg2  # noqa: E402
import psycopg2.extensions  # noqa: E402
import psycopg2.extras  # noqa: E402
from psycopg2 import pool as pgpool  # noqa: E402

from . import config  # noqa: E402

_lock = threading.Lock()
_cn_pool: pgpool.ThreadedConnectionPool | None = None


def _dsn(node: dict[str, Any]) -> dict[str, Any]:
    cl = config.cluster()
    cn = cl["cn"]
    return dict(
        host=node.get("host", cn["host"]),
        port=int(node["port"]),
        user=cn["user"],
        password=cn["password"],
        dbname=cn.get("dbname", "postgres"),
        connect_timeout=10,
        application_name="opentenbase-aiops",
    )


def get_cn_pool() -> pgpool.ThreadedConnectionPool:
    global _cn_pool
    with _lock:
        if _cn_pool is None:
            cl = config.cluster()
            _cn_pool = pgpool.ThreadedConnectionPool(
                minconn=1, maxconn=8, **_dsn(cl["cn"])
            )
        return _cn_pool


class DBError(RuntimeError):
    pass


def query(
    sql: str,
    params: Iterable[Any] | None = None,
    node: str = "cn",
    timeout_ms: int | None = None,
    max_rows: int = 5000,
) -> list[dict[str, Any]]:
    """执行只读查询，返回 list[dict]。"""
    cl = config.cluster()
    timeout_ms = timeout_ms or cl.get("statement_timeout_ms", 30000)

    if node == "cn":
        p = get_cn_pool()
        conn = p.getconn()
        try:
            _apply_session(conn, timeout_ms)
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(sql, params)
                rows = [dict(r) for r in cur.fetchmany(max_rows)] if cur.description else []
            # 读完立刻结束事务：否则连接会停在 idle in transaction，
            # 平台自己就会变成被巡检发现的那个"空闲事务"。
            conn.rollback()
            return rows
        except Exception:
            try:
                conn.rollback()
            except Exception:  # noqa: BLE001
                pass
            raise
        finally:
            p.putconn(conn)

    target = _dn_by_name(node)
    conn = psycopg2.connect(**_dsn(target))
    try:
        _apply_session(conn, timeout_ms)
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(sql, params)
            if cur.description is None:
                return []
            return [dict(r) for r in cur.fetchmany(max_rows)]
    finally:
        conn.close()


def _apply_session(conn, timeout_ms: int) -> None:
    if conn.get_transaction_status() != psycopg2.extensions.TRANSACTION_STATUS_IDLE:
        conn.rollback()
    with conn.cursor() as cur:
        cur.execute("SET statement_timeout = %s", (timeout_ms,))
        cur.execute("SET idle_in_transaction_session_timeout = '60s'")
    conn.commit()


def _dn_by_name(name: str) -> dict[str, Any]:
    for dn in config.cluster()["dns"]:
        if dn["name"] == name:
            return dn
    raise DBError(f"未知节点: {name}")


def one(sql: str, params: Iterable[Any] | None = None, **kw) -> dict[str, Any] | None:
    rows = query(sql, params, **kw)
    return rows[0] if rows else None


def scalar(sql: str, params: Iterable[Any] | None = None, **kw) -> Any:
    r = one(sql, params, **kw)
    if not r:
        return None
    return next(iter(r.values()))


def execute(sql: str, params: Iterable[Any] | None = None, node: str = "cn") -> None:
    """执行有副作用的语句（ALTER SYSTEM / pg_reload_conf / pg_terminate_backend 等）。

    注意：这类语句（尤其 ALTER SYSTEM）**不能在事务块里执行**，
    而 psycopg2 默认 autocommit=False，第一条 execute 就会隐式开启事务。
    所以这里必须临时切成 autocommit，否则会报
    `ActiveSqlTransaction: ALTER SYSTEM cannot run inside a transaction block`。
    """
    cl = config.cluster()
    if node == "cn":
        p = get_cn_pool()
        conn = p.getconn()
        prev_autocommit = conn.autocommit
        try:
            conn.rollback()
            conn.autocommit = True
            with conn.cursor() as cur:
                cur.execute("SET statement_timeout = %s", (cl.get("statement_timeout_ms", 30000),))
                cur.execute(sql, params)
        finally:
            try:
                conn.autocommit = prev_autocommit
            except Exception:  # noqa: BLE001
                pass
            p.putconn(conn)
        return

    target = _dn_by_name(node)
    conn = psycopg2.connect(**_dsn(target))
    try:
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(sql, params)
    finally:
        conn.close()


def explain(sql: str, analyze: bool = False, node: str = "cn", timeout_ms: int = 60000) -> str:
    """取执行计划文本。不加 ANALYZE 时绝不执行原语句。"""
    opts = "ANALYZE, BUFFERS, FORMAT TEXT" if analyze else "COSTS, VERBOSE, FORMAT TEXT"
    stmt = f"EXPLAIN ({opts}) {sql}"
    rows = query(stmt, node=node, timeout_ms=timeout_ms, max_rows=4000)
    return "\n".join(str(next(iter(r.values()))) for r in rows)


def ping(node: str = "cn") -> dict[str, Any]:
    t0 = time.time()
    try:
        v = scalar("select 1", node=node)
        return {"node": node, "ok": v == 1, "latency_ms": round((time.time() - t0) * 1000, 1)}
    except Exception as e:  # noqa: BLE001
        return {"node": node, "ok": False, "latency_ms": round((time.time() - t0) * 1000, 1),
                "error": str(e).strip()[:300]}


# ---------------------------------------------------------------- 便捷查询

def server_version() -> str:
    return scalar("select version()") or "unknown"


def nodes() -> list[dict[str, Any]]:
    return query(
        "select node_name, node_type, node_port, node_host, node_forward_port,"
        " nodeis_primary, nodeis_preferred from pgxc_node order by node_type, node_name"
    )


def settings(names: Iterable[str]) -> dict[str, str]:
    rows = query(
        "select name, setting, unit from pg_settings where name = any(%s)",
        (list(names),),
    )
    return {r["name"]: f"{r['setting']}{r['unit'] or ''}" for r in rows}


def table_size_rows() -> list[dict[str, Any]]:
    """表体积 + 估算行数（用 pg_class.reltuples，因为部分环境 pg_stat_user_tables 为空）。"""
    return query(
        """
        select c.relname,
               c.reltuples::bigint              as est_rows,
               c.relpages::bigint               as pages,
               pg_total_relation_size(c.oid)    as total_bytes,
               pg_relation_size(c.oid)          as heap_bytes,
               coalesce(s.n_live_tup, 0)        as live_tup,
               coalesce(s.n_dead_tup, 0)        as dead_tup,
               s.last_analyze,
               s.last_autoanalyze,
               s.seq_scan, s.idx_scan
          from pg_class c
          left join pg_stat_user_tables s on s.relid = c.oid
         where c.relkind = 'r'
           and c.relnamespace = 'public'::regnamespace
         order by pg_total_relation_size(c.oid) desc
        """
    )


def dn_row_counts(table_name: str) -> dict[str, int]:
    """各 DN 上某张表的实际行数，用于发现数据倾斜。"""
    out: dict[str, int] = {}
    for dn in config.cluster()["dns"]:
        try:
            out[dn["name"]] = int(
                scalar(f'select count(*) from "{table_name}"', node=dn["name"]) or 0
            )
        except Exception:  # noqa: BLE001
            out[dn["name"]] = -1
    return out


def close() -> None:
    global _cn_pool
    with _lock:
        if _cn_pool is not None:
            _cn_pool.closeall()
            _cn_pool = None
