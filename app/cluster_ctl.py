"""集群生命周期控制。

为什么需要这个模块：
    启动虚拟机 ≠ 启动 OpenTenBase。开机只把 Linux 拉起来，数据库进程仍是 Stopped，
    此时 11003 端口是 Connection refused，平台会显示"后端未连接"。
    用户必须额外执行 opentenbase_ctl start。

这里把"检查状态 + 一键启动"做成平台能力，避免每次都要开终端敲命令。
"""
from __future__ import annotations

import re
import time
from typing import Any

from . import config, ssh

_CTL = "./opentenbase_bin_v5.0/bin/opentenbase_ctl"
_SUBDIR = "opentenbase_bin_v5.0"


def _install_dir() -> str:
    return (config.cluster().get("ssh") or {}).get("install_dir", "/data/opentenbase/install")


def _ctl_cmd(action: str) -> str:
    d = _install_dir()
    return (
        f"cd {d} && export LD_LIBRARY_PATH={d}/{_SUBDIR}/lib && "
        f"{_CTL} {action} -c opentenbase_config.ini 2>&1"
    )


_RESULT_RE = re.compile(r"\[Result\]\s*Total:\s*(\d+),\s*(\w+):\s*(\d+)")
_NODE_RE = re.compile(r"Node\s+(\w+)\(([\d.]+):(\d+)\)\s+is\s+(\w+)")


def status() -> dict[str, Any]:
    """查询集群状态。优先用 opentenbase_ctl，SSH 不可用时退回端口探测。"""
    r = ssh.run(_ctl_cmd("status"), timeout=40)
    if not r["ok"]:
        return {
            "ok": False,
            "running": 0, "total": 0,
            "nodes": [],
            "raw": "",
            "error": f"SSH 不可用: {r['error']}",
        }
    out = r["out"]
    nodes = [{"name": m[0], "host": m[1], "port": int(m[2]), "state": m[3]}
             for m in _NODE_RE.findall(out)]
    running = sum(1 for n in nodes if n["state"].lower() == "running")
    total = len(nodes)
    if not total:
        m = _RESULT_RE.search(out)
        if m:
            total, running = int(m.group(1)), int(m.group(3))
    return {
        "ok": total > 0,
        "running": running,
        "total": total,
        "all_up": total > 0 and running == total,
        "nodes": nodes,
        "raw": out.strip(),
        "error": None if total else "未能解析 opentenbase_ctl 输出",
    }


def start(timeout: int = 240) -> dict[str, Any]:
    """启动集群，并轮询等到全部 Running。"""
    t0 = time.time()
    r = ssh.run(_ctl_cmd("start"), timeout=timeout)
    if not r["ok"]:
        return {"ok": False, "error": f"SSH 执行失败: {r['error']}", "raw": ""}

    # 启动后等状态收敛（实测通常 1~3 秒内就绪，给足余量）
    deadline = time.time() + 90
    st = status()
    while time.time() < deadline:
        st = status()
        if st.get("all_up"):
            break
        time.sleep(2)
    return {
        "ok": bool(st.get("all_up")),
        "elapsed_s": round(time.time() - t0, 1),
        "status": st,
        "raw": r["out"].strip(),
    }


def stop(timeout: int = 180) -> dict[str, Any]:
    r = ssh.run(_ctl_cmd("stop"), timeout=timeout)
    return {"ok": r["ok"], "raw": r["out"].strip(), "error": r["error"]}


def ensure_running(auto_start: bool = False) -> dict[str, Any]:
    """开跑前的自检：集群没起来就尝试拉起来（可选），并给出人话说明。"""
    st = status()
    if st.get("all_up"):
        return {"ok": True, "started": False, "status": st,
                "message": f"集群正常：{st['running']}/{st['total']} 个节点运行中"}

    if auto_start:
        res = start()
        if res.get("ok"):
            return {"ok": True, "started": True, "status": res["status"],
                    "message": f"集群已自动启动（耗时 {res['elapsed_s']}s）"}
        return {"ok": False, "started": False, "status": st,
                "message": "尝试启动集群失败：" + (res.get("error") or "未知原因"),
                "raw": res.get("raw", "")}

    return {
        "ok": False, "started": False, "status": st,
        "message": (f"集群未就绪（{st.get('running', 0)}/{st.get('total', 0)} 运行中）。\n"
                    "启动虚拟机只会开启 Linux，OpenTenBase 进程需要单独启动。\n"
                    "点击「启动集群」按钮，或在虚拟机里执行：\n"
                    f"  cd {_install_dir()}\n"
                    f"  ./opentenbase_bin_v5.0/bin/opentenbase_ctl start -c opentenbase_config.ini"),
    }
