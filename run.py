"""OpenTenBase AIOps 平台启动入口。

用法：
    python run.py             # 用 config.json 里的 host/port
    python run.py 8770        # 指定端口
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
for extra in (ROOT / ".pywheels", ROOT.parent / ".pywheels", ROOT.parent / ".pylibs"):
    if extra.exists() and str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

import uvicorn  # noqa: E402

from app import config  # noqa: E402


def main() -> None:
    ac = config.app_cfg()
    host = ac.get("host", "127.0.0.1")
    port = int(sys.argv[1]) if len(sys.argv) > 1 else int(ac.get("port", 8770))
    print("=" * 64)
    print(" OpenTenBase AIOps 平台")
    print(f" 访问地址: http://{host}:{port}")
    print(f" 集群 CN : {config.cluster()['cn']['host']}:{config.cluster()['cn']['port']}")
    print(f" LLM     : {'启用 ' + config.llm_cfg().get('model', '') if config.llm_cfg().get('enabled') else '未启用（走规则引擎）'}")
    print("=" * 64)
    uvicorn.run("app.main:app", host=host, port=port, log_level="warning")


if __name__ == "__main__":
    main()
