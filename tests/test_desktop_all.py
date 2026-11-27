"""桌面版全模块测试：把 5 个功能页在真实 UI 上都跑一遍。

之前只测了 SQL 审核，这个测试覆盖：
    健康巡检 / 会话诊断 / 慢查询 / SQL 审核 / 智能问答
外加：
    - 开关按钮点击后文案是否真的翻转
    - 关掉大模型后规则引擎兜底是否可用
    - 全程不允许出现未捕获异常（拦截 stderr 里的 Traceback）
"""
from __future__ import annotations

import io
import sys
import time
import tkinter as tk
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for p in (ROOT, ROOT.parent / ".pywheels", ROOT.parent / ".pylibs"):
    sys.path.insert(0, str(p))
sys.stdout.reconfigure(encoding="utf-8")

import desktop  # noqa: E402

ok = True
errbuf = io.StringIO()
_real_stderr = sys.stderr


def check(name, cond, detail=""):
    global ok
    if not cond:
        ok = False
    print(f"  [{'PASS' if cond else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""))


def pump(app, seconds, until=None):
    """跑事件循环，可选提前结束条件。"""
    end = time.time() + seconds
    while time.time() < end:
        app.update()
        if until and until():
            break
        time.sleep(0.03)


def wait_output(app, widget, seconds=45, must="") -> str:
    """等输出区出现内容（可选等某个关键词）。"""
    end = time.time() + seconds
    text = ""
    while time.time() < end:
        app.update()
        text = widget.get("1.0", "end")
        if len(text.strip()) > 40 and (not must or must in text):
            return text
        time.sleep(0.05)
    return widget.get("1.0", "end")


def all_widgets(w, acc=None):
    acc = [] if acc is None else acc
    for c in w.winfo_children():
        acc.append(c)
        all_widgets(c, acc)
    return acc


print("=" * 76)
print("准备：启动窗口并等自检完成")
print("=" * 76)
sys.stderr = errbuf
app = desktop.App()
app.attributes("-topmost", True)
pump(app, 8, until=lambda: "检测中" not in app.lbl_cluster.cget("text"))
check("启动自检完成", "检测中" not in app.lbl_cluster.cget("text"),
      app.lbl_cluster.cget("text"))

print()
print("=" * 76)
print("模块二：健康巡检（真实执行）")
print("=" * 76)
app.show("health")
app.do_health()
txt = wait_output(app, app.out_health, 90, must="检查项明细")
check("巡检结果已渲染", "健康分" in txt, txt.strip().splitlines()[0][:50] if txt.strip() else "(空)")
check("包含 AI 报告段", "巡检报告" in txt)
check("包含 12 项明细", txt.count("权重") >= 10, f"明细行 {txt.count('权重')} 条")
check("健康分有具体数字", any(c.isdigit() for c in txt[:40]))

print()
print("=" * 76)
print("模块三：会话诊断（真实执行）")
print("=" * 76)
app.show("session")
app.do_session()
txt = wait_output(app, app.out_session, 90, must="索引体检")
check("会话诊断已渲染", "会话诊断" in txt, txt.strip().splitlines()[0][:50] if txt.strip() else "(空)")
check("包含阻塞/空闲事务统计", "空闲事务" in txt)
check("包含索引体检段", "索引总数" in txt)
check("包含 AI 处置建议", "处置建议" in txt)

print()
print("=" * 76)
print("模块四：慢查询诊断（真实执行 EXPLAIN ANALYZE）")
print("=" * 76)
app.show("slow")
app.txt_slow.delete("1.0", "end")
app.txt_slow.insert("1.0", "SELECT count(*) FROM order_item WHERE upper(info) LIKE '%ABC%'")
app.do_slow()
txt = wait_output(app, app.out_slow, 120, must="执行计划")
check("慢查询诊断已渲染", "实际耗时" in txt, txt.strip().splitlines()[0][:50] if txt.strip() else "(空)")
check("包含规则判读", "规则引擎判读" in txt)
check("识别出全表扫描", "全表扫描" in txt)
check("包含执行计划", "Seq Scan" in txt)
check("包含 AI 优化建议", "优化建议" in txt)

print()
print("=" * 76)
print("模块五：SQL 审核（三个样例）")
print("=" * 76)
app.show("audit")
for sql, want in [("UPDATE orders SET status = 'paid';", "拦截"),
                  ("SELECT * FROM order_item WHERE tel::text = '1';", "警告"),
                  ("SELECT order_id FROM orders WHERE buyer_id = 12345;", "通过")]:
    app._fill_audit(sql)
    app.do_audit()
    txt = wait_output(app, app.out_audit, 60, must="审核结论")
    check(f"审核「{want}」← {sql[:38]}", want in txt, txt.strip().splitlines()[0][:40] if txt.strip() else "(空)")

print()
print("=" * 76)
print("模块一：智能问答（真实检索 + 大模型）")
print("=" * 76)
app.show("qa")
app.txt_qa.delete("1.0", "end")
app.txt_qa.insert("1.0", "ERROR: (42P10) Unique index of distributed table must contain the distribution column")
app.do_qa()
txt = wait_output(app, app.out_qa, 120, must="回答")
check("问答结果已渲染", "智能问答" in txt, txt.strip().splitlines()[0][:50] if txt.strip() else "(空)")
check("命中知识库", "知识库命中" in txt and "k002" in txt)
check("识别报错码", "42P10" in txt)
check("生成了回答", "回答" in txt and len(txt) > 300)

print()
print("=" * 76)
print("开关按钮：点击后文案必须翻转")
print("=" * 76)
btns = [w for w in all_widgets(app) if isinstance(w, tk.Button)
        and ("开" in str(w.cget("text")) or "关" in str(w.cget("text")))]
check("找到开关按钮", len(btns) >= 4, f"{len(btns)} 个")
if btns:
    b = btns[0]
    before = b.cget("text")
    b.invoke()
    pump(app, 0.3)
    after = b.cget("text")
    check("点击后状态翻转", before != after and ("开" in after or "关" in after),
          f"{before} → {after}")
    b.invoke()   # 还原
    pump(app, 0.2)
    check("再点一次恢复原状态", b.cget("text") == before, b.cget("text"))

print()
print("=" * 76)
print("降级路径：关掉大模型，规则引擎应能兜底")
print("=" * 76)
app.show("audit")
app.var_audit_llm.set(False)
app._fill_audit("DELETE FROM order_item;")
app.do_audit()
txt = wait_output(app, app.out_audit, 60, must="审核结论")
check("无大模型时审核仍可用", "拦截" in txt and "规则引擎" in txt, "来源为规则引擎")

print()
print("=" * 76)
print("未捕获异常检查")
print("=" * 76)
sys.stderr = _real_stderr
err = errbuf.getvalue()
tb = err.count("Traceback")
check("全程无未捕获异常", tb == 0, f"发现 {tb} 处 Traceback" if tb else "0 处")
if tb:
    print("    -------- stderr 摘录 --------")
    for line in err.splitlines()[:40]:
        print("    " + line)

app.destroy()
print()
print("=" * 76)
print("结论：" + ("全部通过" if ok else "存在失败项"))
print("=" * 76)
sys.exit(0 if ok else 1)
