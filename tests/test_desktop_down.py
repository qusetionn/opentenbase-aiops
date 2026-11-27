"""验证「集群未启动」这一真实故障场景的自动恢复。

复现你遇到的情况：
    启动虚拟机 → 直接开平台 → 11003 Connection refused → 提示"后端未连接"

期望：
    1. 平台能识别出集群未就绪，并显示可操作的提示条（不是干巴巴的报错）；
    2. 点「启动集群」能把 0/4 拉起到 4/4 并自动刷新界面。
测完会把集群留在运行状态。
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for p in (ROOT, ROOT.parent / ".pywheels", ROOT.parent / ".pylibs"):
    sys.path.insert(0, str(p))
sys.stdout.reconfigure(encoding="utf-8")

import desktop  # noqa: E402
from app import cluster_ctl  # noqa: E402

ok = True


def check(name, cond, detail=""):
    global ok
    if not cond:
        ok = False
    print(f"  [{'PASS' if cond else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""))


def pump(app, seconds):
    end = time.time() + seconds
    while time.time() < end:
        app.update()
        time.sleep(0.03)


print("=" * 74)
print("步骤 1：停掉集群，复现故障现场")
print("=" * 74)
r = cluster_ctl.stop()
print("  opentenbase_ctl stop ->", "ok" if r["ok"] else r.get("error"))
time.sleep(3)
st = cluster_ctl.status()
check("集群已停止", st.get("running", 0) == 0, f"{st.get('running')}/{st.get('total')}")

# 确认此时数据库连接真的会失败（这就是你看到的报错）
try:
    import psycopg2

    c = psycopg2.connect(host="192.168.126.129", port=11003, user="opentenbase",
                         password="123456", dbname="postgres", connect_timeout=5)
    c.close()
    check("直连应当失败", False, "居然连上了")
except Exception as e:  # noqa: BLE001
    check("直连如预期失败", "refused" in str(e).lower() or "could not connect" in str(e).lower(),
          str(e).splitlines()[0][:90])

print()
print("=" * 74)
print("步骤 2：启动平台，看是否正确提示")
print("=" * 74)
app = desktop.App()
app.attributes("-topmost", True)
pump(app, 8.0)   # 等 boot_check 完成

txt = app.lbl_cluster.cget("text")
check("侧栏显示集群未就绪", "未就绪" in txt or "0/" in txt, txt)
banner_visible = bool(app.banner.winfo_ismapped())
check("显示故障提示条", banner_visible)
btn_visible = bool(app.btn_start_cluster.winfo_ismapped())
check("提示条上有「启动集群」按钮", btn_visible)
banner_text = app.banner_txt.cget("text")
check("提示文案说明了原因", "启动虚拟机" in banner_text and "opentenbase_ctl" in banner_text,
      banner_text.splitlines()[0][:60])
print("    提示文案：")
for line in banner_text.splitlines():
    print("      " + line)

print()
print("=" * 74)
print("步骤 3：点「启动集群」，看是否自动恢复")
print("=" * 74)
app._do_start_cluster()
pump(app, 55.0)   # 启动 + 轮询状态

st = cluster_ctl.status()
check("集群已恢复 4/4", st.get("all_up"), f"{st.get('running')}/{st.get('total')}")
txt = app.lbl_cluster.cget("text")
check("侧栏状态已刷新为运行中", "运行中" in txt, txt)
check("故障提示条已自动隐藏", not app.banner.winfo_ismapped())
check("总览卡片已填充健康分", app.ov_cards[0][1].cget("text") != "—",
      f"健康分 {app.ov_cards[0][1].cget('text')}")
check("总览节点列表已渲染", len(app.node_box.winfo_children()) > 0,
      f"{len(app.node_box.winfo_children())} 行")

print()
print("=" * 74)
app.destroy()
print("结论：" + ("全部通过" if ok else "存在失败项"))
print("=" * 74)
sys.exit(0 if ok else 1)
