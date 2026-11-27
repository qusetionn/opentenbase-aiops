"""测试模块二：健康巡检。"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT.parent / ".pywheels"))
sys.path.insert(0, str(ROOT.parent / ".pylibs"))
sys.stdout.reconfigure(encoding="utf-8")

from app.modules import health  # noqa: E402

print("=" * 80)
print("健康巡检（结构化结果）")
print("=" * 80)
r = health.inspect()
print(f"健康分: {r['score']}  等级: {r['level']}  统计: {r['counts']}")
print("-" * 80)
for i in r["checks"]:
    flag = {"ok": "OK  ", "warn": "WARN", "critical": "CRIT", "unknown": "?   "}[i["level"]]
    print(f"[{flag}] {i['name']:<22} {i['value']}")
    if i["detail"]:
        print(f"         {i['detail'][:150]}")
print("-" * 80)
print("集群版本:", r["cluster"]["version"])
print("节点:", [f"{n['node_name']}({n['node_type']})" for n in r["cluster"]["nodes"]])

print()
print("=" * 80)
print("AI 巡检报告（不带 LLM，规则模板）")
print("=" * 80)
print(health.report(use_llm=False)["narrative"])
