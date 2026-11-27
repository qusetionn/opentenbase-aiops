"""配置加载。

优先级（后者覆盖前者）：
    config.json  →  config.local.json  →  环境变量

config.json 是可以提交到仓库的模板（密钥字段留空）；
config.local.json 放真实密钥，已在 .gitignore 里忽略；
环境变量优先级最高，便于不落盘运行。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config.json"
LOCAL_PATH = ROOT / "config.local.json"

_cached: dict[str, Any] | None = None


def _deep_update(base: dict, patch: dict) -> dict:
    for k, v in patch.items():
        if k.startswith("_"):
            continue
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _deep_update(base[k], v)
        else:
            base[k] = v
    return base


def load() -> dict[str, Any]:
    global _cached
    if _cached is not None:
        return _cached
    # 用 utf-8-sig 读：Windows 下用 PowerShell 的 Set-Content -Encoding UTF8
    # 写出来的文件会带 BOM，普通 utf-8 解析会直接报
    # "Unexpected UTF-8 BOM (decode using utf-8-sig)"。
    with CONFIG_PATH.open(encoding="utf-8-sig") as f:
        cfg = json.load(f)

    # 本地覆盖：真实密钥放这里，不提交
    if LOCAL_PATH.exists():
        try:
            with LOCAL_PATH.open(encoding="utf-8-sig") as f:
                _deep_update(cfg, json.load(f))
        except Exception:  # noqa: BLE001
            pass

    # 环境变量覆盖（便于不落盘运行）
    env = {
        "AIOPS_LLM_KEY": ("llm", "api_key"),
        "AIOPS_LLM_BASE": ("llm", "base_url"),
        "AIOPS_LLM_MODEL": ("llm", "model"),
        "AIOPS_LLM_ENABLED": ("llm", "enabled"),
        "AIOPS_DB_PASSWORD": ("cluster", "cn", "password"),
        "AIOPS_APP_PORT": ("app", "port"),
    }
    for var, path in env.items():
        val = os.environ.get(var)
        if val is None:
            continue
        node = cfg
        for key in path[:-1]:
            node = node.setdefault(key, {})
        if path[-1] == "enabled":
            val = val.lower() in ("1", "true", "yes", "on")
        elif path[-1] == "port":
            try:
                val = int(val)
            except ValueError:
                pass
        node[path[-1]] = val

    _cached = cfg
    return cfg


def reload() -> dict[str, Any]:
    """清缓存并重新加载（改完 config.local.json 后可热生效）。"""
    global _cached
    _cached = None
    return load()


def get(section: str) -> dict[str, Any]:
    return load()[section]


def cluster() -> dict[str, Any]:
    return load()["cluster"]


def llm_cfg() -> dict[str, Any]:
    return load()["llm"]


def app_cfg() -> dict[str, Any]:
    return load()["app"]


def vision_cfg() -> dict[str, Any]:
    return load().get("vision", {}) or {}


def data_dir() -> Path:
    d = ROOT / "data"
    d.mkdir(exist_ok=True)
    return d


def history_path() -> Path:
    p = ROOT / app_cfg().get("history_db", "data/aiops_history.db")
    p.parent.mkdir(parents=True, exist_ok=True)
    return p
