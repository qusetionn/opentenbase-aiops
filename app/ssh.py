"""SSH 辅助层：用于拿磁盘、内存、日志这类数据库外部信息。

设计：连接失败一律返回 None / 结构化错误，绝不让巡检因为 SSH 不通而整体失败。
"""
from __future__ import annotations

import sys
import threading
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parent.parent
for extra in (_ROOT / ".pywheels", _ROOT.parent / ".pywheels"):
    if extra.exists() and str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

from . import config  # noqa: E402

_lock = threading.Lock()
_unavailable_reason: str | None = None


def _paramiko():
    try:
        import paramiko  # noqa: PLC0415

        return paramiko
    except Exception:  # noqa: BLE001
        return None


def run(cmd: str, timeout: int = 30) -> dict[str, Any]:
    """执行远程命令，返回 {ok, out, error}。"""
    global _unavailable_reason
    pk = _paramiko()
    if pk is None:
        return {"ok": False, "out": "", "error": "paramiko 未安装，SSH 能力不可用"}

    s = config.cluster().get("ssh") or {}
    if not s:
        return {"ok": False, "out": "", "error": "未配置 ssh 段"}

    try:
        c = pk.SSHClient()
        c.set_missing_host_key_policy(pk.AutoAddPolicy())
        c.connect(
            s["host"], int(s.get("port", 22)), s["user"], s["password"],
            timeout=12, banner_timeout=25, auth_timeout=25,
            allow_agent=False, look_for_keys=False,
        )
        try:
            _i, o, e = c.exec_command(cmd, timeout=timeout)
            out = o.read().decode("utf-8", "replace") + e.read().decode("utf-8", "replace")
            return {"ok": True, "out": out.rstrip(), "error": None}
        finally:
            c.close()
    except Exception as ex:  # noqa: BLE001
        msg = f"{type(ex).__name__}: {str(ex)[:200]}"
        with _lock:
            _unavailable_reason = msg
        return {"ok": False, "out": "", "error": msg}


def disk() -> dict[str, Any] | None:
    r = run("df -Pk /data / 2>/dev/null | tail -n +2")
    if not r["ok"] or not r["out"]:
        return None
    rows = []
    seen_fs: set[str] = set()
    for line in r["out"].splitlines():
        parts = line.split()
        if len(parts) < 6:
            continue
        # /data 和 / 常在同一文件系统上，按设备去重，避免重复报同一个分区
        if parts[0] in seen_fs:
            continue
        seen_fs.add(parts[0])
        rows.append({
            "filesystem": parts[0],
            "size_kb": int(parts[1]),
            "used_kb": int(parts[2]),
            "avail_kb": int(parts[3]),
            "use_pct": int(parts[4].rstrip("%")),
            "mount": parts[5],
        })
    return {"rows": rows} if rows else None


def memory() -> dict[str, Any] | None:
    r = run("free -m; echo '---'; nproc; echo '---'; uptime")
    if not r["ok"] or not r["out"]:
        return None
    text = r["out"]
    out: dict[str, Any] = {"raw": text}
    for line in text.splitlines():
        if line.startswith("Mem:"):
            p = line.split()
            out["mem_total_mb"] = int(p[1]); out["mem_used_mb"] = int(p[2])
            out["mem_avail_mb"] = int(p[6]) if len(p) > 6 else int(p[3])
        elif line.startswith("Swap:"):
            p = line.split()
            out["swap_total_mb"] = int(p[1]); out["swap_used_mb"] = int(p[2])
        elif line.startswith("---"):
            continue
        elif line.strip().isdigit():
            out["cpu"] = int(line.strip())
        elif "load average" in line:
            out["load"] = line.split("load average:")[-1].strip()
    return out


def pg_log_dir() -> str | None:
    s = config.cluster().get("ssh") or {}
    base = s.get("install_dir", "/data/opentenbase/install")
    return f"{base}/../run/instance"
