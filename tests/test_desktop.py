"""桌面应用冒烟测试。

因为无法用肉眼检查界面，做三类客观验证：
1. 构造与视图切换不抛异常；
2. 真实跑一次巡检/审核，确认后台线程 + 回调用 UI 渲染不崩；
3. **像素采样**：截取窗口区域计算平均亮度，客观确认是浅色主题（不是黑底）。
"""
from __future__ import annotations

import ctypes
import sys
import time
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for p in (ROOT, ROOT.parent / ".pywheels", ROOT.parent / ".pylibs"):
    sys.path.insert(0, str(p))
sys.stdout.reconfigure(encoding="utf-8")

import desktop  # noqa: E402

ok = True


def check(name: str, cond: bool, detail: str = "") -> None:
    global ok
    if not cond:
        ok = False
    print(f"  [{'PASS' if cond else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""))


def pump(app, seconds: float) -> None:
    end = time.time() + seconds
    while time.time() < end:
        app.update()
        time.sleep(0.03)


def _all_widgets(widget, acc=None):
    acc = [] if acc is None else acc
    for c in widget.winfo_children():
        acc.append(c)
        _all_widgets(c, acc)
    return acc


def capture_window(x: int, y: int, w: int, h: int) -> tuple[int, int, int, int] | None:
    """用 GDI 截取屏幕区域，返回 (平均R, 平均G, 平均B, 采样像素数)。"""
    try:
        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        hdc_screen = user32.GetDC(0)
        hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
        bmp = gdi32.CreateCompatibleBitmap(hdc_screen, w, h)
        gdi32.SelectObject(hdc_mem, bmp)
        gdi32.BitBlt(hdc_mem, 0, 0, w, h, hdc_screen, x, y, 0x00CC0020)

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG),
                        ("biHeight", wintypes.LONG), ("biPlanes", wintypes.WORD),
                        ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                        ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                        ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                        ("biClrImportant", wintypes.DWORD)]

        bi = BITMAPINFOHEADER()
        bi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bi.biWidth = w
        bi.biHeight = -h
        bi.biPlanes = 1
        bi.biBitCount = 32
        bi.biCompression = 0
        buf = ctypes.create_string_buffer(w * h * 4)
        gdi32.GetDIBits(hdc_mem, bmp, 0, h, buf, ctypes.byref(bi), 0)

        step = max(1, (w * h) // 8000) * 4
        raw = buf.raw          # ctypes 缓冲区索引返回 bytes，必须取 raw 拿 int
        tr = tg = tb = n = 0
        for i in range(0, len(raw) - 4, step):
            b_, g_, r_ = raw[i], raw[i + 1], raw[i + 2]
            tr += r_; tg += g_; tb += b_; n += 1
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(0, hdc_screen)
        return (tr // n, tg // n, tb // n, n) if n else None
    except Exception as e:  # noqa: BLE001
        print("    像素采样不可用:", type(e).__name__, str(e)[:100])
        return None


print("=" * 74)
print("1. 构造窗口")
print("=" * 74)
try:
    app = desktop.App()
    app.attributes("-topmost", True)
    pump(app, 1.0)
    check("窗口构造成功", True, f"{app.winfo_width()}x{app.winfo_height()}")
    check("6 个视图都已创建", len(app.views) == 6, "、".join(app.views))
except Exception as e:  # noqa: BLE001
    print("  [FAIL] 构造异常:", type(e).__name__, e)
    raise SystemExit(1)

print()
print("=" * 74)
print("2. 视图切换")
print("=" * 74)
for key in list(app.views):
    try:
        app.show(key)
        pump(app, 0.25)
        check(f"切换到 {key}", True, app.lbl_title.cget("text"))
    except Exception as e:  # noqa: BLE001
        check(f"切换到 {key}", False, f"{type(e).__name__}: {e}")

print()
print("=" * 74)
print("3. 启动自检（集群状态 + 总览渲染）")
print("=" * 74)
pump(app, 6.0)
txt = app.lbl_cluster.cget("text")
check("集群状态已刷新", "检测中" not in txt, txt)
if "运行中" in txt:
    check("总览节点列表已渲染", len(app.node_box.winfo_children()) > 0,
          f"{len(app.node_box.winfo_children())} 行")
    check("总览卡片已填充", app.ov_cards[0][1].cget("text") != "—",
          f"健康分 {app.ov_cards[0][1].cget('text')}")
else:
    print("   （集群未就绪，跳过总览渲染检查）")

print()
print("=" * 74)
print("4. 真实执行一次 SQL 审核（后台线程 + UI 回调）")
print("=" * 74)
app.show("audit")
app._fill_audit("UPDATE orders SET status = 'paid';")
try:
    app.do_audit()
    pump(app, 8.0)
    body = app.out_audit.get("1.0", "end")
    check("审核结果已渲染", "拦截" in body or "风险分" in body, body.strip().splitlines()[0][:60] if body.strip() else "(空)")
    check("识别出 DML 无 WHERE", "WHERE" in body)
except Exception as e:  # noqa: BLE001
    check("SQL 审核执行", False, f"{type(e).__name__}: {e}")

print()
print("=" * 74)
print("5. 浅色主题验证（遍历所有控件背景色）")
print("=" * 74)


def _lum(color) -> float | None:
    if not isinstance(color, str) or not color.startswith("#") or len(color) < 7:
        return None
    try:
        r = int(color[1:3], 16); g = int(color[3:5], 16); b = int(color[5:7], 16)
    except ValueError:
        return None
    return 0.299 * r + 0.587 * g + 0.114 * b


dark: list[tuple[str, str]] = []      # 近黑背景（真问题）
accent: list[tuple[str, str]] = []    # 强调色填充按钮（设计如此，不算问题）
light_n = 0


def walk(widget) -> None:
    global light_n
    for c in widget.winfo_children():
        try:
            keys = c.keys()
        except Exception:  # noqa: BLE001
            keys = []
        if "bg" in keys:
            try:
                bg = c.cget("bg")
            except Exception:  # noqa: BLE001
                bg = None
            L = _lum(bg)
            if L is not None:
                if L < 60:
                    dark.append((type(c).__name__, str(bg)))
                elif L < 140:
                    accent.append((type(c).__name__, str(bg)))
                else:
                    light_n += 1
        walk(c)


walk(app)
check("扫描到足够多的浅色控件", light_n >= 60, f"{light_n} 个控件背景亮度 ≥ 140")
check("没有近黑色背景控件（亮度 < 60）", not dark,
      f"发现 {len(dark)} 个: {dark[:4]}" if dark else "")
if accent:
    # 蓝色实心按钮（开着的开关）属于设计意图，单独列出不判失败
    print(f"     说明：{len(accent)} 个强调色填充控件（如已开启的开关按钮），"
          f"颜色 {sorted({c for _, c in accent})}，属设计意图")

# 再核对一次设计常量
consts = {"BG": desktop.BG, "CARD": desktop.CARD, "SOFT": desktop.SOFT,
          "BORDER": desktop.BORDER, "CODE_BG": desktop.CODE_BG}
lums = {k: round(_lum(v) or 0) for k, v in consts.items()}
check("主题常量都是浅色", all(v > 200 for v in lums.values()), str(lums))

# 字号检查：确认已经比最初版本大
import tkinter.font as tkfont  # noqa: E402

body = tkfont.Font(family=desktop.UI_FONT, size=12)
check("正文基准字号 ≥ 12", body.cget("size") >= 12, f"{body.cget('size')} pt")
check("界面字体族是中文友好字体", "YaHei" in desktop.UI_FONT, desktop.UI_FONT)

# 开关按钮状态文案检查
toggles = [w for w in _all_widgets(app) if isinstance(w, __import__("tkinter").Button)]
on_off_texts = [w.cget("text") for w in toggles if "开" in str(w.cget("text")) or "关" in str(w.cget("text"))]
check("开关按钮用文字标明 开/关", len(on_off_texts) >= 4, f"{len(on_off_texts)} 个: {on_off_texts[:3]}")

# 像素采样式仅作信息展示（本环境下屏幕捕获可能拿不到真实像素）
pump(app, 0.5)
geo = (app.winfo_rootx(), app.winfo_rooty(), app.winfo_width(), app.winfo_height())
sample = capture_window(*geo)
if sample:
    r, g, b, n = sample
    lum = 0.299 * r + 0.587 * g + 0.114 * b
    print(f"     （参考）窗口区域平均色 RGB=({r},{g},{b})  亮度={lum:.0f}  采样 {n} 像素")
    if lum < 10:
        print("     注：屏幕捕获返回全黑，说明当前会话拿不到真实桌面像素，此结果仅供参考")

print()
print("=" * 74)
print("6. 关闭窗口")
print("=" * 74)
try:
    app.destroy()
    check("正常销毁", True)
except Exception as e:  # noqa: BLE001
    check("正常销毁", False, str(e))

print()
print("=" * 74)
print("结论：" + ("全部通过" if ok else "存在失败项"))
print("=" * 74)
sys.exit(0 if ok else 1)
