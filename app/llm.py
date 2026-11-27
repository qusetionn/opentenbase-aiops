"""LLM 适配层（OpenAI 兼容协议，默认 DeepSeek）。

设计原则
1. 可插拔：任何 OpenAI 兼容服务（DeepSeek / OpenAI / vLLM / Ollama）改 base_url+model 即可。
2. 永不阻塞主流程：LLM 不可用时返回 None，各模块自动退到内置规则引擎，
   demo 在断网或 401 的情况下依然完整可演示。
3. 可观测：记录调用次数、耗时、token 消耗，前端能展示"这次诊断花了多少 token"。
"""
from __future__ import annotations

import json
import threading
import time
from typing import Any

import requests

from . import config

_lock = threading.Lock()
_stats = {
    "calls": 0,
    "failures": 0,
    "prompt_tokens": 0,
    "completion_tokens": 0,
    "total_ms": 0,
    "last_error": None,
}


class LLMError(RuntimeError):
    pass


def available() -> bool:
    c = config.llm_cfg()
    return bool(c.get("enabled")) and bool(c.get("api_key")) and bool(c.get("base_url"))


def _record(ok: bool, usage: dict | None, ms: int, err: str | None = None) -> None:
    with _lock:
        _stats["calls"] += 1
        _stats["total_ms"] += ms
        if not ok:
            _stats["failures"] += 1
            _stats["last_error"] = err
        if usage:
            _stats["prompt_tokens"] += int(usage.get("prompt_tokens") or 0)
            _stats["completion_tokens"] += int(usage.get("completion_tokens") or 0)


def stats() -> dict[str, Any]:
    with _lock:
        s = dict(_stats)
    s["enabled"] = available()
    s["model"] = config.llm_cfg().get("model")
    return s


def chat(
    system: str,
    user: str,
    temperature: float | None = None,
    max_tokens: int | None = None,
    timeout: int | None = None,
) -> str:
    """单轮对话。失败抛 LLMError。"""
    c = config.llm_cfg()
    if not available():
        raise LLMError("LLM 未启用或未配置 api_key")

    url = c["base_url"].rstrip("/") + "/chat/completions"
    payload = {
        "model": c.get("model", "deepseek-chat"),
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "temperature": c.get("temperature", 0.2) if temperature is None else temperature,
        "max_tokens": c.get("max_tokens", 1400) if max_tokens is None else max_tokens,
        "stream": False,
    }
    t0 = time.time()
    try:
        r = requests.post(
            url,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {c['api_key']}",
            },
            data=json.dumps(payload).encode("utf-8"),
            timeout=timeout or c.get("timeout_s", 90),
        )
        ms = int((time.time() - t0) * 1000)
        if r.status_code != 200:
            body = r.text[:400]
            _record(False, None, ms, f"HTTP {r.status_code}: {body}")
            raise LLMError(f"LLM 返回 HTTP {r.status_code}: {body}")
        j = r.json()
        text = (j["choices"][0]["message"]["content"] or "").strip()
        _record(True, j.get("usage"), ms)
        return text
    except LLMError:
        raise
    except Exception as e:  # noqa: BLE001
        ms = int((time.time() - t0) * 1000)
        _record(False, None, ms, str(e)[:300])
        raise LLMError(f"LLM 调用失败: {type(e).__name__}: {str(e)[:300]}") from e


def chat_or_none(system: str, user: str, **kw) -> str | None:
    """失败不抛异常，返回 None，调用方走规则引擎兜底。"""
    try:
        return chat(system, user, **kw)
    except LLMError:
        return None


def analyze_image(image_b64: str, mime: str, prompt: str) -> str | None:
    """多模态：错误截图诊断。需要配置 vision 段（OpenAI 兼容视觉模型）。"""
    v = config.vision_cfg()
    if not (v.get("enabled") and v.get("base_url") and v.get("api_key") and v.get("model")):
        return None
    url = v["base_url"].rstrip("/") + "/chat/completions"
    payload = {
        "model": v["model"],
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{image_b64}"}},
                ],
            }
        ],
        "max_tokens": 800,
    }
    t0 = time.time()
    try:
        r = requests.post(
            url,
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {v['api_key']}"},
            data=json.dumps(payload).encode("utf-8"),
            timeout=90,
        )
        ms = int((time.time() - t0) * 1000)
        if r.status_code != 200:
            _record(False, None, ms, f"vision HTTP {r.status_code}: {r.text[:300]}")
            return None
        j = r.json()
        _record(True, j.get("usage"), ms)
        return (j["choices"][0]["message"]["content"] or "").strip()
    except Exception as e:  # noqa: BLE001
        _record(False, None, int((time.time() - t0) * 1000), str(e)[:300])
        return None


# ------------------------------------------------------------- 公共 system prompt

BASE_SYSTEM = """你是 OpenTenBase 数据库运维专家（PostgreSQL 10 / Postgres-XL 10 内核）。
OpenTenBase 的关键特性你必须始终考虑：
- 架构：1 个 GTM(全局事务管理) + 1 个 CN(协调节点) + 多个 DN(数据节点)，CN 不存业务数据。
- 分布方式：`DISTRIBUTE BY SHARD(col)` 哈希分片 / `DISTRIBUTE BY REPLICATION` 复制表。
- 分片表的唯一索引/主键**必须包含分布列**，否则报 42P10。
- CREATE INDEX CONCURRENTLY 不能放在事务块里（25001）。
- VACUUM 不跨节点传播，必须在每个 DN 上单独执行。
- 执行计划关键看三点：执行形态（Remote Fast Query Execution = 完整下推 /
  Remote Subquery Scan on all = 各节点算局部）、Node/s 节点数、有无 `Distribute results by`（数据重分布，最贵）。
- 分片键等值过滤能收敛到单节点；范围过滤只能减少扫描行数，节点数不变。

【系统表与对象名，必须准确，不要张冠李戴】
- 节点信息：`pgxc_node`（字段 node_name / node_type / node_port / node_forward_port）
- 分布信息：`pgxc_class`（字段 pcrelid / pclocatortype / pchashbuckets / nodeoids），
  `pclocatortype` 为 'S' 表示哈希分片、'R' 表示复制表。
- **不要使用 `pg_dist_partition`、`pg_dist_node`、`create_distributed_table()` 等 Citus 专有对象，
  这些在 OpenTenBase 上不存在。**
- 查看表结构用 `\\d+ 表名`，索引定义用 `pg_get_indexdef(indexrelid)`。
- 副本状态用 `pg_stat_replication`；OpenTenBase 的节点连通性要看 `pgxc_node` + 各节点端口是否可连。

【索引相关必须准确，这几条最容易错】
- `text_pattern_ops` / `varchar_pattern_ops` **只能**用于**前缀匹配** `LIKE 'abc%'`。
- `LIKE '%abc%'` 或 `LIKE '%abc'` 是**前置通配符**，B-tree 和 `*_pattern_ops` 都无能为力，
  只能用 `pg_trgm` 的 GIN 索引（`CREATE EXTENSION pg_trgm; CREATE INDEX ... USING gin (列 gin_trgm_ops);`），
  或者引入全文检索（tsvector）。**不要对前置通配对建议 `text_pattern_ops`。**
- 在索引列上做 `upper()`/`substr()`/`::类型` 会让该列上的普通索引失效，
  必须建**表达式索引**（`CREATE INDEX ... ON t (upper(col))`）才能命中。
- `CREATE INDEX CONCURRENTLY` 不能放在事务块里执行。

回答要求：
1. 用中文，结构化分点，先给结论再给步骤。
2. 给出的 SQL 必须能在 OpenTenBase v5.0（PG10 内核）上真实执行；不确定能否执行时明确标注。
3. 不要编造参数名、系统表字段、报错码或索引名。
4. 不确定的地方明确说"需要确认"，不要猜。
"""
