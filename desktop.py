"""OpenTenBase AIOps 平台 · 桌面应用版（tkinter）

设计取舍：
- 用 tkinter 而不是 pywebview / Electron：tkinter 是 Python 标准库，零依赖、双击即用，
  不需要浏览器运行时，也方便打包成 exe。
- 桌面应用直接调用 app.modules 里的函数，不经过 HTTP —— 省掉一层进程和端口，
  启动更快、部署更简单（原来的 FastAPI 版本保留在 app/main.py，可选）。
- 浅色主题，左侧导航 + 右侧内容区，所有耗时操作都放后台线程，界面不冻结。
"""
from __future__ import annotations

import queue
import sys
import threading
import tkinter as tk
import traceback
from pathlib import Path
from tkinter import font as tkfont
from tkinter import ttk

ROOT = Path(__file__).resolve().parent
for _p in (ROOT, ROOT.parent / ".pywheels", ROOT.parent / ".pylibs"):
    if _p.exists() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

# ---------------------------------------------------------------- 配色（浅色）
BG       = "#f4f6f9"
CARD     = "#ffffff"
BORDER   = "#dfe4ec"
TEXT     = "#1f2933"
MUTED    = "#6b7280"
ACCENT   = "#2563eb"
ACCENT_D = "#1d4ed8"
OK       = "#15803d"
WARN     = "#b45309"
CRIT     = "#b91c1c"
CODE_BG  = "#f1f5f9"
SOFT     = "#eef2f8"

UI_FONT  = "Microsoft YaHei UI"
MONO     = "Consolas"


def enable_dpi() -> None:
    """Windows 高分屏下避免文字发虚。"""
    try:
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------- 文本输出组件
class TextOut(tk.Text):
    """带标签样式的只读富文本区。"""

    def __init__(self, master, **kw):
        super().__init__(
            master,
            wrap="word",
            bg=CARD,
            fg=TEXT,
            relief="flat",
            borderwidth=0,
            padx=16,
            pady=12,
            font=(UI_FONT, 12),
            spacing1=2,
            spacing3=3,
            insertbackground=TEXT,
            selectbackground="#cfe0ff",
            **kw,
        )
        self._configure_tags()
        self.configure(state="disabled")

    def _configure_tags(self) -> None:
        self.tag_configure("h1", font=(UI_FONT, 18, "bold"), foreground="#0f172a",
                           spacing1=10, spacing3=6)
        self.tag_configure("h2", font=(UI_FONT, 14, "bold"), foreground="#0f172a",
                           spacing1=12, spacing3=4)
        self.tag_configure("h3", font=(UI_FONT, 12, "bold"), foreground="#1f2933",
                           spacing1=8, spacing3=3)
        self.tag_configure("p", font=(UI_FONT, 12), foreground=TEXT, spacing3=3)
        self.tag_configure("dim", font=(UI_FONT, 10), foreground=MUTED)
        self.tag_configure("bold", font=(UI_FONT, 12, "bold"), foreground="#0f172a")
        self.tag_configure("bullet", font=(UI_FONT, 12), lmargin1=18, lmargin2=30,
                           foreground=TEXT)
        self.tag_configure("code", font=(MONO, 11), background=CODE_BG, foreground="#0f4c81")
        self.tag_configure("codeblock", font=(MONO, 11), background=CODE_BG,
                           foreground="#334155", lmargin1=12, lmargin2=12,
                           spacing1=6, spacing3=6)
        self.tag_configure("ok", foreground=OK, font=(UI_FONT, 12, "bold"))
        self.tag_configure("warn", foreground=WARN, font=(UI_FONT, 12, "bold"))
        self.tag_configure("crit", foreground=CRIT, font=(UI_FONT, 12, "bold"))
        self.tag_configure("accent", foreground=ACCENT, font=(UI_FONT, 12, "bold"))
        self.tag_configure("mono", font=(MONO, 11), foreground="#334155")

    # ---- 基础写入 ----
    def clear(self) -> None:
        self.configure(state="normal")
        self.delete("1.0", "end")
        self.configure(state="disabled")

    def _ins(self, text: str, *tags: str) -> None:
        self.configure(state="normal")
        self.insert("end", text, tags or ("p",))
        self.configure(state="disabled")

    def title(self, text: str) -> None:
        self._ins(text + "\n", "h1")

    def h(self, text: str) -> None:
        self._ins(text + "\n", "h2")

    def line(self, text: str = "", tag: str = "p") -> None:
        self._ins(text + "\n", tag)

    def bullet(self, text: str, tag: str = "bullet") -> None:
        self._ins("• " + text + "\n", tag)

    def blank(self) -> None:
        self._ins("\n", "p")

    def rule(self) -> None:
        self._ins("─" * 68 + "\n", "dim")

    def code(self, code: str) -> None:
        self._ins(code.rstrip() + "\n", "codeblock")

    # ---- Markdown 渲染（够用即可）----
    def md(self, text: str) -> None:
        if not text:
            return
        in_code = False
        buf: list[str] = []
        for raw in str(text).replace("\r", "").split("\n"):
            if raw.strip().startswith("```"):
                if in_code:
                    self.code("\n".join(buf))
                    buf.clear()
                    in_code = False
                else:
                    in_code = True
                continue
            if in_code:
                buf.append(raw)
                continue

            line = raw.rstrip()
            if not line.strip():
                self.blank()
                continue
            if line.startswith("#### "):
                self._ins(line[5:] + "\n", "h3")
            elif line.startswith("### "):
                self._ins(line[4:] + "\n", "h3")
            elif line.startswith("## "):
                self._ins(line[3:] + "\n", "h2")
            elif line.startswith("# "):
                self._ins(line[2:] + "\n", "h2")
            elif line.startswith("---"):
                self.rule()
            elif line.lstrip().startswith(("- ", "* ")):
                self._inline(line.lstrip()[2:], prefix="• ", tag="bullet")
            elif line.lstrip()[:1].isdigit() and ". " in line.lstrip()[:4]:
                num, _, rest = line.lstrip().partition(". ")
                self._inline(rest, prefix=f"{num}. ", tag="bullet")
            else:
                self._inline(line, tag="p")
        if buf:
            self.code("\n".join(buf))

    def _inline(self, text: str, prefix: str = "", tag: str = "p") -> None:
        """处理 **粗体** 和 `行内代码`。"""
        self.configure(state="normal")
        if prefix:
            self.insert("end", prefix, tag)
        parts = text.split("**")
        for i, part in enumerate(parts):
            bold = i % 2 == 1
            for j, seg in enumerate(part.split("`")):
                if not seg:
                    continue
                if j % 2 == 1:
                    self.insert("end", seg, "code")
                else:
                    self.insert("end", seg, ("bold", tag) if bold else tag)
        self.insert("end", "\n")
        self.configure(state="disabled")

    def scroll_top(self) -> None:
        self.see("1.0")


# ---------------------------------------------------------------- 主窗口
class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("OpenTenBase AIOps 平台")
        self.geometry("1340x900")
        self.minsize(1120, 740)
        self.configure(bg=BG)

        self._styles()
        self._cluster_state: dict = {}
        self._llm_ok = False
        self._busy = 0

        # tkinter 不是线程安全的：工作线程里**不能**调 after()/控件方法。
        # 标准做法是工作线程把回调塞进队列，主线程定时轮询执行。
        self._ui_q: queue.Queue = queue.Queue()
        self._drain_loop()

        self._build_sidebar()
        self._build_content()
        self.show("overview")
        self.after(120, self._boot_check)

    # ---------- 样式 ----------
    def _styles(self) -> None:
        st = ttk.Style(self)
        try:
            st.theme_use("clam")
        except tk.TclError:
            pass
        st.configure(".", background=BG, foreground=TEXT, font=(UI_FONT, 12))
        st.configure("TFrame", background=BG)
        st.configure("Card.TFrame", background=CARD, relief="flat")
        st.configure("Side.TFrame", background=CARD, relief="flat")
        st.configure("TLabel", background=BG, foreground=TEXT, font=(UI_FONT, 12))
        st.configure("Card.TLabel", background=CARD, foreground=TEXT, font=(UI_FONT, 12))
        st.configure("Title.TLabel", background=BG, foreground="#0f172a",
                     font=(UI_FONT, 20, "bold"))
        st.configure("Sub.TLabel", background=BG, foreground=MUTED, font=(UI_FONT, 10))
        st.configure("Brand.TLabel", background=CARD, foreground="#0f172a",
                     font=(UI_FONT, 14, "bold"))
        st.configure("BrandSub.TLabel", background=CARD, foreground=MUTED, font=(UI_FONT, 9))

        st.configure("Nav.TButton", background=CARD, foreground="#374151",
                     borderwidth=0, relief="flat", anchor="w", padding=(16, 10),
                     font=(UI_FONT, 12))
        st.map("Nav.TButton",
               background=[("active", SOFT)],
               foreground=[("active", ACCENT_D)])
        st.configure("NavOn.TButton", background=SOFT, foreground=ACCENT_D,
                     borderwidth=0, relief="flat", anchor="w", padding=(16, 10),
                     font=(UI_FONT, 12, "bold"))
        st.map("NavOn.TButton", background=[("active", SOFT)])

        st.configure("Accent.TButton", background=ACCENT, foreground="#ffffff",
                     borderwidth=0, relief="flat", padding=(18, 8),
                     font=(UI_FONT, 12, "bold"))
        st.map("Accent.TButton",
               background=[("disabled", "#a9bde6"), ("active", ACCENT_D)],
               foreground=[("disabled", "#eef2ff")])

        st.configure("Ghost.TButton", background="#eef2f8", foreground="#374151",
                     borderwidth=0, relief="flat", padding=(12, 7), font=(UI_FONT, 10))
        st.map("Ghost.TButton", background=[("active", "#dfe6f3")])

        st.configure("TCheckbutton", background=BG, foreground="#374151",
                     font=(UI_FONT, 10))
        st.map("TCheckbutton", background=[("active", BG)])

    # ---------- 侧栏 ----------
    def _build_sidebar(self) -> None:
        side = ttk.Frame(self, style="Side.TFrame", width=196)
        side.pack(side="left", fill="y")
        side.pack_propagate(False)

        head = ttk.Frame(side, style="Side.TFrame")
        head.pack(fill="x", pady=(18, 14), padx=(16, 12))
        ttk.Label(head, text="OpenTenBase", style="Brand.TLabel").pack(anchor="w")
        ttk.Label(head, text="AIOps 运维平台", style="BrandSub.TLabel").pack(anchor="w")

        tk.Frame(side, bg=BORDER, height=1).pack(fill="x", padx=12)

        self._nav_btns: dict[str, ttk.Button] = {}
        items = [
            ("overview", "总览"),
            ("health", "智能监控 · 巡检"),
            ("session", "会话异常诊断"),
            ("slow", "慢查询诊断"),
            ("audit", "SQL 审核"),
            ("qa", "智能问答"),
        ]
        nav = ttk.Frame(side, style="Side.TFrame")
        nav.pack(fill="x", padx=6, pady=8)
        for key, label in items:
            b = ttk.Button(nav, text="  " + label, style="Nav.TButton",
                           command=lambda k=key: self.show(k))
            b.pack(fill="x", pady=1)
            self._nav_btns[key] = b

        foot = ttk.Frame(side, style="Side.TFrame")
        foot.pack(side="bottom", fill="x", padx=14, pady=14)
        tk.Frame(side, bg=BORDER, height=1).pack(side="bottom", fill="x", padx=12)
        self.lbl_cluster = tk.Label(foot, text="● 集群检测中…", bg=CARD, fg=MUTED,
                                    font=(UI_FONT, 9), anchor="w")
        self.lbl_cluster.pack(fill="x")
        self.lbl_llm = tk.Label(foot, text="● 大模型检测中…", bg=CARD, fg=MUTED,
                                font=(UI_FONT, 9), anchor="w")
        self.lbl_llm.pack(fill="x", pady=(3, 0))
        self.lbl_ver = tk.Label(foot, text="v1.0", bg=CARD, fg="#9aa5b4",
                                font=(UI_FONT, 9), anchor="w")
        self.lbl_ver.pack(fill="x", pady=(6, 0))

    # ---------- 内容区 ----------
    def _build_content(self) -> None:
        wrap = ttk.Frame(self)
        wrap.pack(side="left", fill="both", expand=True, padx=(20, 20), pady=(16, 14))

        head = ttk.Frame(wrap)
        head.pack(fill="x", pady=(0, 10))
        self.lbl_title = ttk.Label(head, text="", style="Title.TLabel")
        self.lbl_title.pack(anchor="w")
        self.lbl_desc = ttk.Label(head, text="", style="Sub.TLabel")
        self.lbl_desc.pack(anchor="w", pady=(2, 0))

        # 集群掉线提示条
        self.banner = tk.Frame(wrap, bg="#fef2f2", highlightthickness=1,
                               highlightbackground="#fecaca")
        self.banner_txt = tk.Label(self.banner, text="", bg="#fef2f2", fg=CRIT,
                                   font=(UI_FONT, 10), justify="left", anchor="w",
                                   wraplength=880)
        self.banner_txt.pack(side="left", padx=12, pady=8, fill="x", expand=True)
        self.btn_start_cluster = ttk.Button(self.banner, text="启动集群",
                                            style="Accent.TButton",
                                            command=self._do_start_cluster)

        self.body = ttk.Frame(wrap)
        self.body.pack(fill="both", expand=True)

        self.views: dict[str, ttk.Frame] = {}
        for key in ("overview", "health", "session", "slow", "audit", "qa"):
            f = ttk.Frame(self.body)
            self.views[key] = f

        self._build_overview()
        self._build_health()
        self._build_session()
        self._build_slow()
        self._build_audit()
        self._build_qa()

        bar = ttk.Frame(wrap)
        bar.pack(fill="x", pady=(8, 0))
        self.lbl_status = ttk.Label(bar, text="就绪", style="Sub.TLabel")
        self.lbl_status.pack(side="left")
        self.prog = ttk.Progressbar(bar, mode="indeterminate", length=120)
        self.prog.pack(side="right")

    # ---------- 通用：卡片 / 工具条 / 输出区 ----------
    def _card(self, parent, **pack_kw) -> ttk.Frame:
        outer = tk.Frame(parent, bg=BORDER)
        outer.pack(**pack_kw)
        inner = tk.Frame(outer, bg=CARD)
        inner.pack(fill="both", expand=True, padx=1, pady=1)
        return inner

    def _toolbar(self, parent) -> ttk.Frame:
        f = ttk.Frame(parent)
        f.pack(fill="x", pady=(0, 8))
        return f

    def _output(self, parent) -> TextOut:
        outer = tk.Frame(parent, bg=BORDER)
        outer.pack(fill="both", expand=True)
        sb = tk.Scrollbar(outer, orient="vertical", width=12)
        sb.pack(side="right", fill="y")
        out = TextOut(outer, yscrollcommand=sb.set)
        out.pack(side="left", fill="both", expand=True, padx=1, pady=1)
        sb.configure(command=out.yview)
        return out

    def _toggle(self, parent, text: str, var, padx=(14, 0)):
        """开关按钮。

        不用 ttk.Checkbutton 的原因：clam 主题下它的指示器是一个小方框，
        选中状态画出来像一个叉号，用户分不清到底是选还是没选。
        这里直接用文字 + 配色表达状态：蓝底「开」= 已启用，灰底「关」= 未启用。
        """
        btn = tk.Button(parent, font=(UI_FONT, 10), relief="flat", bd=0,
                        padx=13, pady=6, cursor="hand2", takefocus=0)

        def refresh():
            on = bool(var.get())
            btn.configure(
                text=("● " if on else "○ ") + text + "：" + ("开" if on else "关"),
                bg=ACCENT if on else "#e6ebf4",
                fg="#ffffff" if on else "#4b5563",
                activebackground=ACCENT_D if on else "#d8e0ee",
                activeforeground="#ffffff" if on else "#111827",
            )

        def flip():
            var.set(not var.get())
            refresh()

        btn.configure(command=flip)
        refresh()
        btn.pack(side="left", padx=padx)
        return btn

    def _set_busy(self, busy: bool, text: str = "就绪") -> None:
        if busy:
            self._busy += 1
            self.prog.start(12)
            self.lbl_status.configure(text=text)
        else:
            self._busy = max(0, self._busy - 1)
            if self._busy == 0:
                self.prog.stop()
                self.prog.configure(value=0)
                self.lbl_status.configure(text=text)

    def _drain_loop(self) -> None:
        """主线程轮询：执行工作线程投递过来的 UI 回调。"""
        try:
            while True:
                fn = self._ui_q.get_nowait()
                try:
                    fn()
                except Exception:  # noqa: BLE001
                    traceback.print_exc()
        except queue.Empty:
            pass
        self.after(40, self._drain_loop)

    def run_async(self, fn, on_done, label: str = "处理中…") -> None:
        """后台线程执行，完成后把回调投递到 UI 队列，由主线程执行。"""
        self._set_busy(True, label)

        def worker():
            try:
                res = fn()
                err = None
            except Exception as e:  # noqa: BLE001
                res, err = None, f"{type(e).__name__}: {str(e)}"
                if "--trace" in sys.argv:
                    traceback.print_exc()

            def finish():
                self._set_busy(False)
                try:
                    on_done(res, err)
                except Exception:  # noqa: BLE001
                    traceback.print_exc()

            # 关键：工作线程只入队，绝不直接碰 tkinter
            self._ui_q.put(finish)

        threading.Thread(target=worker, daemon=True).start()

    # ================= 总览 =================
    def _build_overview(self) -> None:
        v = self.views["overview"]

        cards = ttk.Frame(v)
        cards.pack(fill="x", pady=(0, 12))
        self.ov_cards: list[tuple[tk.Label, tk.Label, tk.Label]] = []
        for i in range(4):
            outer = tk.Frame(cards, bg=BORDER)
            outer.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 10, 0))
            cards.columnconfigure(i, weight=1)
            inner = tk.Frame(outer, bg=CARD)
            inner.pack(fill="both", expand=True, padx=1, pady=1)
            k = tk.Label(inner, text="", bg=CARD, fg=MUTED, font=(UI_FONT, 9), anchor="w")
            k.pack(anchor="w", padx=14, pady=(12, 0))
            val = tk.Label(inner, text="—", bg=CARD, fg="#0f172a",
                           font=(UI_FONT, 28, "bold"), anchor="w")
            val.pack(anchor="w", padx=14)
            m = tk.Label(inner, text="", bg=CARD, fg=MUTED, font=(UI_FONT, 9),
                         anchor="w", justify="left")
            m.pack(anchor="w", padx=14, pady=(0, 12))
            self.ov_cards.append((k, val, m))

        node_card = self._card(v, fill="x", pady=(0, 10))
        tk.Label(node_card, text="集群节点", bg=CARD, fg="#0f172a",
                 font=(UI_FONT, 12, "bold")).pack(anchor="w", padx=14, pady=(12, 6))
        self.node_box = tk.Frame(node_card, bg=CARD)
        self.node_box.pack(fill="x", padx=14, pady=(0, 12))

        cap_card = self._card(v, fill="both", expand=True)
        tk.Label(cap_card, text="能力矩阵", bg=CARD, fg="#0f172a",
                 font=(UI_FONT, 12, "bold")).pack(anchor="w", padx=14, pady=(12, 6))
        cap = tk.Frame(cap_card, bg=CARD)
        cap.pack(fill="both", expand=True, padx=14, pady=(0, 12))
        caps = [
            ("智能问答", "30 条真实运维案例知识库，错误码精确匹配 + TF-IDF 检索"),
            ("健康巡检", "12 项检查加权评分，严重项一票否决，AI 生成巡检报告"),
            ("会话诊断", "逐节点采集 pg_locks 还原阻塞链，检测空闲事务与冗余索引"),
            ("慢查询诊断", "EXPLAIN (ANALYZE, BUFFERS) + 7 条规则判读 + AI 建议"),
            ("SQL 审核", "静态规则 + 计划审核双层，DML 无 WHERE 直接拦截"),
            ("AI 能力", "DeepSeek 大模型；不可用时自动降级为规则引擎"),
        ]
        for i, (t, d) in enumerate(caps):
            r, c = divmod(i, 2)
            cell = tk.Frame(cap, bg=SOFT)
            cell.grid(row=r, column=c, sticky="nsew", padx=(0 if c == 0 else 8, 0),
                      pady=(0 if r == 0 else 8, 0))
            cap.columnconfigure(c, weight=1)
            tk.Label(cell, text=t, bg=SOFT, fg="#0f172a", font=(UI_FONT, 10, "bold"),
                     anchor="w").pack(anchor="w", padx=10, pady=(8, 0))
            tk.Label(cell, text=d, bg=SOFT, fg=MUTED, font=(UI_FONT, 9), anchor="w",
                     justify="left", wraplength=430).pack(anchor="w", padx=10, pady=(1, 8))

    def _render_overview(self, meta: dict) -> None:
        cl = meta.get("cluster", {})
        nodes = cl.get("nodes", [])
        pings = cl.get("ping", {})
        up = sum(1 for v in pings.values() if v.get("ok"))
        llm = meta.get("llm", {})
        kb = meta.get("knowledge", {})

        # 健康分单独取（可能较慢，放在巡检里；这里只显示总数）
        ver = cl.get("version", "").split(" on ")[0].replace("PostgreSQL ", "PG ") or "—"
        values = [
            ("健康分", "—", "计算中…"),
            ("集群节点", str(len(nodes)), f"{up}/3 连通 · {ver}"),
            ("知识库案例", str(kb.get("count", 0)), f"{len(kb.get('categories', []))} 个分类"),
            ("大模型", "就绪" if llm.get("enabled") else "未启用",
             llm.get("model") or "走规则引擎"),
        ]
        # self.ov_cards 里存的是 (标签对象, 值标签, 说明标签)，values 里是字符串，
        # 解包顺序不能反，否则会拿字符串去调 .configure()。
        for idx, ((kl, vl, ml), (k, val, m)) in enumerate(zip(self.ov_cards, values)):
            kl.configure(text=k)
            if idx == 0:
                # 健康分需要真跑一遍巡检，由 _auto_health 回填，这里只放标题
                continue
            vl.configure(text=val)
            ml.configure(text=m)

        for w in self.node_box.winfo_children():
            w.destroy()
        for n in nodes:
            row = tk.Frame(self.node_box, bg=SOFT)
            row.pack(fill="x", pady=2)
            t = {"C": "协调节点 CN", "D": "数据节点 DN", "G": "全局事务管理 GTM"}.get(
                n.get("node_type"), n.get("node_type"))
            tk.Label(row, text=n.get("node_name", ""), bg=SOFT, fg="#0f172a",
                     font=(UI_FONT, 10, "bold"), width=9, anchor="w").pack(side="left", padx=(10, 6), pady=6)
            tk.Label(row, text=t, bg=SOFT, fg=MUTED, font=(UI_FONT, 9), width=15,
                     anchor="w").pack(side="left")
            tk.Label(row, text=f"{n.get('node_host')}:{n.get('node_port')}", bg=SOFT,
                     fg="#374151", font=(MONO, 11), anchor="w").pack(side="left")
            fwd = n.get("node_forward_port") or 0
            good = fwd > 0 or n.get("node_type") == "G"
            tk.Label(row, text=("forward " + str(fwd)) if good else "forward=0 未注册",
                     bg=SOFT, fg=(OK if good else CRIT), font=(UI_FONT, 9),
                     anchor="e").pack(side="right", padx=10)

    # ================= 健康巡检 =================
    def _build_health(self) -> None:
        v = self.views["health"]
        tb = self._toolbar(v)
        self.btn_health = ttk.Button(tb, text="开始巡检", style="Accent.TButton",
                                     command=self.do_health)
        self.btn_health.pack(side="left")
        self.var_health_llm = tk.BooleanVar(value=True)
        self._toggle(tb, "用大模型生成报告", self.var_health_llm)
        ttk.Label(tb, text="存在严重项时总分一票否决（上限 59.9）",
                  style="Sub.TLabel").pack(side="right")
        self.out_health = self._output(v)

    def do_health(self) -> None:
        from app.modules import health

        use_llm = self.var_health_llm.get()
        out = self.out_health
        out.clear()
        out.line("正在采集 12 项检查指标…", "dim")

        def job():
            return health.report(use_llm=use_llm)

        def done(res, err):
            out.clear()
            if err:
                out.title("巡检失败")
                out.line(err, "crit")
                return
            r = res["result"]
            lv_tag = {"ok": "ok", "warn": "warn", "critical": "crit"}.get(r["level"], "p")
            lv_txt = {"ok": "正常", "warn": "存在隐患", "critical": "存在严重问题"}.get(r["level"], r["level"])
            out.title(f"健康分 {r['score']} / 100　{lv_txt}")
            if r.get("capped"):
                out.line(f"（加权原始分 {r['raw_score']}，因存在严重项已一票否决）", "dim")
            c = r["counts"]
            out.line(f"正常 {c['ok']} · 隐患 {c['warn']} · 严重 {c['critical']} · 未知 {c['unknown']}"
                     f"　　巡检时间 {r['generated_at']}", "dim")
            out.blank()

            if r["critical_items"] or r["warn_items"]:
                out.h("需要处理")
                for i in r["critical_items"] + r["warn_items"]:
                    tag = "crit" if i["level"] == "critical" else "warn"
                    taglbl = "严重" if i["level"] == "critical" else "隐患"
                    out.line(f"[{taglbl}] {i['name']}　{i['value']}", tag)
                    if i.get("detail"):
                        out.line("        " + i["detail"], "dim")
                    if i.get("advice"):
                        out.line("        → " + i["advice"], "p")
                out.blank()

            out.h(f"AI 巡检报告（{'大模型生成' if res['narrative_source'] == 'llm' else '规则引擎生成'}）")
            out.md(res["narrative"])
            out.blank()

            out.h("检查项明细")
            for i in r["checks"]:
                tag = {"ok": "ok", "warn": "warn", "critical": "crit"}.get(i["level"], "dim")
                mark = {"ok": "✔", "warn": "!", "critical": "✘"}.get(i["level"], "?")
                out.line(f"{mark} {i['name']}　{i['value']}　（权重 {i['weight']}，得分 {i['score']}）", tag)
                if i.get("detail"):
                    out.line("    " + i["detail"], "dim")
            out.scroll_top()

        self.run_async(job, done, "巡检中…")

    # ================= 会话诊断 =================
    def _build_session(self) -> None:
        v = self.views["session"]
        tb = self._toolbar(v)
        self.btn_session = ttk.Button(tb, text="开始诊断", style="Accent.TButton",
                                      command=self.do_session)
        self.btn_session.pack(side="left")
        self.var_session_llm = tk.BooleanVar(value=True)
        self._toggle(tb, "AI 处置建议", self.var_session_llm)
        ttk.Label(tb, text="锁表逐节点采集（CN 上看不到 DN 的行锁）",
                  style="Sub.TLabel").pack(side="right")
        self.out_session = self._output(v)

    def do_session(self) -> None:
        from app.modules import session_diag

        use_llm = self.var_session_llm.get()
        out = self.out_session
        out.clear()
        out.line("正在逐节点采集 pg_locks / pg_stat_activity…", "dim")

        def job():
            return session_diag.diagnose(None) if use_llm else _no_llm_diagnose(session_diag)

        def done(res, err):
            out.clear()
            if err:
                out.title("诊断失败")
                out.line(err, "crit")
                return
            pairs = res.get("blocking_pairs") or []
            tree = res.get("blocking_tree") or []
            iit = res.get("idle_transactions") or []
            dl = res.get("deadlocks") or {}
            iw = res.get("index_waste") or {}

            out.title("会话诊断")
            sev = res.get("severity")
            sev_tag = {"ok": "ok", "warn": "warn", "critical": "crit"}.get(sev, "p")
            out.line(f"结论：{'存在阻塞或风险' if sev != 'ok' else '会话状态正常'}"
                     f"　（阻塞 {len(pairs)} 条 · 空闲事务 {len(iit)} 条 · 死锁日志 {dl.get('count', 0)} 条）",
                     sev_tag)
            out.blank()

            if tree:
                out.h("阻塞链")
                self._render_tree(out, tree, 0)
                out.blank()

            if pairs:
                out.h("阻塞详情")
                for p in pairs:
                    out.line(f"[{p.get('node')}] pid {p['blocking_pid']}（{p['blocking_state']}）"
                             f" 阻塞 pid {p['blocked_pid']}", "crit")
                    out.line(f"    等待对象：{p['locked_object']}　已等待 {p['wait_s']}s", "p")
                    out.line(f"    阻塞源语句：{str(p.get('blocking_query'))[:110]}", "dim")
                out.blank()

            out.h(f"AI 处置建议（{'大模型' if res.get('narrative_source') == 'llm' else '规则引擎'}）")
            out.md(res.get("narrative") or "")
            out.blank()

            if iit:
                out.h("空闲事务")
                for x in iit[:10]:
                    out.line(f"[{x.get('node')}] pid {x['pid']}　已空闲 {x['idle_s']}s"
                             f"　事务 {x.get('xact_s')}s", "warn")
                out.line("提示：一个分布式事务会在 CN 和各 DN 上各出现一条，逻辑事务数可能更少。", "dim")
                out.blank()

            if dl.get("items"):
                out.h("历史死锁")
                for x in dl["items"][:6]:
                    out.line(f"{x.get('time','')}　{str(x.get('message',''))[:150]}", "warn")
                out.blank()

            if iw:
                out.h("索引体检")
                out.line(f"索引总数 {iw.get('total_indexes', 0)}　重复 {iw.get('duplicate_count', 0)} 组"
                         f"　未使用 {iw.get('unused_count', 0)} 个"
                         f"（{iw.get('unused_bytes', 0) // 1024} kB）", "p")
                for g in (iw.get("duplicates") or [])[:5]:
                    out.line(f"重复：{g['table']} {g['columns']} → {[i['name'] for i in g['indexes']]}",
                             "warn")
                for u in (iw.get("unused") or [])[:8]:
                    out.line(f"未使用：{u['table']}.{u['index']}　{u['bytes'] // 1024} kB", "dim")
            out.scroll_top()

        self.run_async(job, done, "诊断中…")

    def _render_tree(self, out: TextOut, nodes: list, depth: int) -> None:
        for n in nodes:
            pad = "    " * depth
            out.line(f"{pad}🔒 pid {n['pid']}　阻塞源", "crit")
            for w in n.get("waits") or []:
                out.line(f"{pad}　└▶ pid {w['pid']}　等 {w['lock']}　{w['object']}　{w['wait_s']}s",
                         "warn")
                nxt = w.get("next") or {}
                if nxt.get("waits"):
                    self._render_tree(out, [nxt], depth + 2)

    # ================= 慢查询 =================
    def _build_slow(self) -> None:
        v = self.views["slow"]
        card = self._card(v, fill="x", pady=(0, 10))
        tk.Label(card, text="待分析的 SQL", bg=CARD, fg="#0f172a",
                 font=(UI_FONT, 12, "bold")).pack(anchor="w", padx=14, pady=(12, 6))
        self.txt_slow = tk.Text(card, height=4, wrap="word", bg="#fbfcfe", fg=TEXT,
                                relief="solid", borderwidth=1, font=(MONO, 11),
                                padx=8, pady=6, highlightthickness=0)
        self.txt_slow.pack(fill="x", padx=14)
        self.txt_slow.insert("1.0", "SELECT count(*) FROM order_item WHERE upper(info) LIKE '%ABC%'")
        tb = tk.Frame(card, bg=CARD)
        tb.pack(fill="x", padx=14, pady=(8, 12))
        ttk.Button(tb, text="诊断", style="Accent.TButton",
                   command=self.do_slow).pack(side="left")
        self.var_slow_analyze = tk.BooleanVar(value=True)
        self._toggle(tb, "执行 EXPLAIN ANALYZE", self.var_slow_analyze)
        self.var_slow_llm = tk.BooleanVar(value=True)
        self._toggle(tb, "AI 优化建议", self.var_slow_llm)
        self.out_slow = self._output(v)

    def do_slow(self) -> None:
        from app.modules import slow_query

        sql = self.txt_slow.get("1.0", "end").strip().rstrip(";")
        if not sql:
            return
        out = self.out_slow
        out.clear()
        out.line("正在取执行计划并分析…", "dim")
        analyze = self.var_slow_analyze.get()
        use_llm = self.var_slow_llm.get()
        self._last_slow_sql = sql

        def job():
            return slow_query.diagnose(sql, analyze, use_llm)

        def done(res, err):
            out.clear()
            if err:
                out.title("诊断失败")
                out.line(err, "crit")
                return
            if not res.get("ok"):
                out.title("诊断失败")
                out.line(str(res.get("error")), "crit")
                return
            out.title("慢查询诊断")
            out.line(f"SQL：{sql[:150]}", "mono")
            out.line(f"实际耗时 {res.get('execution_ms', '未测量')} ms　"
                     f"严重程度 {res.get('severity')}　"
                     f"建议来源 {'大模型' if res.get('narrative_source') == 'llm' else '规则引擎'}",
                     {"high": "crit", "mid": "warn"}.get(res.get("severity"), "ok"))
            out.blank()

            out.h("规则引擎判读")
            for f in res["findings"]:
                tag = {"high": "crit", "mid": "warn"}.get(f["level"], "ok")
                out.line(f"[{f['level']}] {f['title']}", tag)
                out.line(f"    证据：{f['evidence']}", "dim")
                out.line(f"    建议：{f['advice']}", "p")
            out.blank()

            out.h(f"AI 优化建议（{'大模型' if res.get('narrative_source') == 'llm' else '规则引擎'}）")
            out.md(res.get("narrative") or "")
            out.blank()

            plan = res.get("plan_analyze") or res.get("plan") or ""
            if plan:
                out.h("执行计划")
                out.code(plan[:6000])
            if res.get("errors"):
                out.blank()
                for e in res["errors"]:
                    out.line(e, "warn")
            out.scroll_top()

        self.run_async(job, done, "分析中…")

    # ================= SQL 审核 =================
    def _build_audit(self) -> None:
        v = self.views["audit"]
        card = self._card(v, fill="x", pady=(0, 10))
        tk.Label(card, text="待审核的 SQL", bg=CARD, fg="#0f172a",
                 font=(UI_FONT, 12, "bold")).pack(anchor="w", padx=14, pady=(12, 6))
        self.txt_audit = tk.Text(card, height=4, wrap="word", bg="#fbfcfe", fg=TEXT,
                                 relief="solid", borderwidth=1, font=(MONO, 11),
                                 padx=8, pady=6, highlightthickness=0)
        self.txt_audit.pack(fill="x", padx=14)
        self.txt_audit.insert("1.0", "UPDATE orders SET status = 'paid';")
        tb = tk.Frame(card, bg=CARD)
        tb.pack(fill="x", padx=14, pady=(8, 12))
        ttk.Button(tb, text="审核", style="Accent.TButton",
                   command=self.do_audit).pack(side="left")
        self.var_audit_llm = tk.BooleanVar(value=True)
        self._toggle(tb, "AI 审核意见", self.var_audit_llm)
        ttk.Label(tb, text="样例：", style="Sub.TLabel").pack(side="left", padx=(16, 6))
        for label, sample in [
            ("灾难级", "UPDATE orders SET status = 'paid';"),
            ("索引失效", "SELECT * FROM order_item WHERE tel::text = '13911046246';"),
            ("合格", "SELECT order_id, amount FROM orders WHERE buyer_id = 12345;"),
        ]:
            ttk.Button(tb, text=label, style="Ghost.TButton",
                       command=lambda s=sample: self._fill_audit(s)).pack(side="left", padx=2)
        self.out_audit = self._output(v)

    def _fill_audit(self, sql: str) -> None:
        self.txt_audit.delete("1.0", "end")
        self.txt_audit.insert("1.0", sql)

    def do_audit(self) -> None:
        from app.modules import sql_audit

        sql = self.txt_audit.get("1.0", "end").strip().rstrip(";")
        if not sql:
            return
        out = self.out_audit
        out.clear()
        out.line("审核中…", "dim")
        use_llm = self.var_audit_llm.get()

        def job():
            return sql_audit.audit(sql, use_llm)

        def done(res, err):
            out.clear()
            if err:
                out.title("审核失败")
                out.line(err, "crit")
                return
            label = {"block": "🚫 拦截", "warn": "⚠ 警告",
                     "pass": "✔ 通过", "pass_with_notes": "ℹ 通过（有提示）"}.get(res["verdict"])
            tag = {"block": "crit", "warn": "warn"}.get(res["verdict"], "ok")
            out.title(f"审核结论：{label}")
            out.line(f"风险分 {res['risk_score']}　阻断 {res['blocking_count']} 条"
                     f"　警告 {res['warn_count']} 条", tag)
            out.line(f"SQL：{sql[:150]}", "mono")
            out.blank()

            out.h("审核发现")
            if not res["findings"]:
                out.line("未发现风险。", "ok")
            for f in res["findings"]:
                ftag = {"block": "crit", "warn": "warn"}.get(f["level"], "dim")
                mark = {"block": "✘ 阻断", "warn": "! 警告", "info": "· 提示"}[f["level"]]
                out.line(f"{mark}　{f['title']}", ftag)
                out.line(f"    问题：{f['detail']}", "p")
                out.line(f"    建议：{f['advice']}", "dim")
            out.blank()

            out.h(f"AI 审核意见（{'大模型' if res.get('narrative_source') == 'llm' else '规则引擎'}）")
            out.md(res.get("narrative") or "")
            if res.get("plan"):
                out.blank()
                out.h("执行计划")
                out.code(res["plan"][:4000])
            out.scroll_top()

        self.run_async(job, done, "审核中…")

    # ================= 智能问答 =================
    def _build_qa(self) -> None:
        v = self.views["qa"]
        card = self._card(v, fill="x", pady=(0, 10))
        tk.Label(card, text="问题（可直接粘贴报错日志）", bg=CARD, fg="#0f172a",
                 font=(UI_FONT, 12, "bold")).pack(anchor="w", padx=14, pady=(12, 6))
        self.txt_qa = tk.Text(card, height=5, wrap="word", bg="#fbfcfe", fg=TEXT,
                              relief="solid", borderwidth=1, font=(UI_FONT, 10),
                              padx=8, pady=6, highlightthickness=0)
        self.txt_qa.pack(fill="x", padx=14)
        self.txt_qa.insert(
            "1.0",
            "ERROR: (42P10) Unique index of distributed table must contain the distribution column")
        tb = tk.Frame(card, bg=CARD)
        tb.pack(fill="x", padx=14, pady=(8, 12))
        ttk.Button(tb, text="提问", style="Accent.TButton",
                   command=self.do_qa).pack(side="left")
        self.var_qa_llm = tk.BooleanVar(value=True)
        self._toggle(tb, "用大模型回答", self.var_qa_llm)
        ttk.Button(tb, text="清空历史", style="Ghost.TButton",
                   command=lambda: self.out_qa.clear()).pack(side="right")
        self.out_qa = self._output(v)

    def do_qa(self) -> None:
        from app.modules import qa

        text = self.txt_qa.get("1.0", "end").strip()
        if not text:
            return
        out = self.out_qa
        out.clear()
        out.line("检索知识库并生成回答…", "dim")
        use_llm = self.var_qa_llm.get()
        is_log = "\n" in text or "ERROR" in text.upper() or "FATAL" in text.upper()

        def job():
            return qa.ask_log(text, use_llm) if is_log else qa.ask(text, 4, use_llm)

        def done(res, err):
            out.clear()
            if not res or not res.get("ok"):
                out.title("提问失败")
                out.line((res or {}).get("error") or err or "未知错误", "crit")
                return
            out.title("智能问答")
            out.line(f"问：{' '.join(text.split())[:120]}", "mono")
            out.blank()

            srcs = res.get("sources") or []
            if srcs:
                out.h(f"知识库命中（置信度 {res.get('retrieval_confidence')}）")
                for s in srcs:
                    hit = "　★报错码精确命中" if s.get("code_hit") else ""
                    out.line(f"· {s['id']}　{s['title']}　得分 {s['score']}{hit}", "accent")
                codes = res.get("detected_codes") or []
                if codes:
                    out.line("识别到的错误码：" + "、".join(codes), "dim")
                out.blank()

            out.h(f"回答（{'大模型' if res.get('source') == 'llm' else '规则引擎'}）")
            out.md(res.get("answer") or "")
            out.scroll_top()

        self.run_async(job, done, "思考中…")

    # ================= 视图切换 =================
    TITLES = {
        "overview": ("总览", "基于真实集群数据：健康状况、节点连通性、AI 能力状态"),
        "health": ("智能监控 · 集群健康巡检", "12 项检查加权评分；存在严重项时总分一票否决"),
        "session": ("会话异常诊断", "锁阻塞链、空闲事务、死锁日志、冗余索引"),
        "slow": ("慢查询自动诊断", "EXPLAIN (ANALYZE, BUFFERS) + 规则判读 + AI 优化建议"),
        "audit": ("SQL 审核", "上线前拦截：DML 无 WHERE、全表扫描、索引列上的类型转换"),
        "qa": ("智能问答助手", "30 条真实运维案例知识库，错误码精确匹配 + 语义检索"),
    }

    def show(self, key: str) -> None:
        for k, f in self.views.items():
            f.pack_forget()
        self.views[key].pack(fill="both", expand=True)
        for k, b in self._nav_btns.items():
            b.configure(style="NavOn.TButton" if k == key else "Nav.TButton")
        t, d = self.TITLES[key]
        self.lbl_title.configure(text=t)
        self.lbl_desc.configure(text=d)

    # ================= 启动自检 =================
    def _boot_check(self) -> None:
        from app import llm
        from app.modules import health

        self._llm_ok = llm.available()
        self.lbl_llm.configure(
            text=f"● 大模型 {llm.stats().get('model') or ''}" if self._llm_ok
            else "● 大模型未启用（规则引擎）",
            fg=OK if self._llm_ok else WARN)
        self.lbl_ver.configure(text="v1.0　tkinter 桌面版")

        def job():
            from app import cluster_ctl, db

            st = cluster_ctl.status()
            meta = {
                "cluster": {
                    "version": db.server_version() if st.get("all_up") else "",
                    "nodes": [], "ping": {},
                },
                "llm": llm.stats(),
                "knowledge": {},
            }
            if st.get("all_up"):
                from app import knowledge

                meta["cluster"]["nodes"] = db.nodes()
                meta["cluster"]["ping"] = {n: db.ping(n) for n in ["cn", "dn0001", "dn0002"]}
                meta["knowledge"] = knowledge.meta()
            return {"status": st, "meta": meta}

        def done(res, err):
            if err:
                self._banner(f"检测失败：{err}", show_btn=False)
                return
            st = res["status"]
            if st.get("all_up"):
                self._hide_banner()
                self.lbl_cluster.configure(
                    text=f"● 集群 {st['running']}/{st['total']} 运行中", fg=OK)
                self._render_overview(res["meta"])
                # 顺手跑一次巡检，让总览有健康分
                self.after(200, self._auto_health)
            else:
                self.lbl_cluster.configure(
                    text=f"● 集群 {st.get('running', 0)}/{st.get('total', 0)} 未就绪", fg=CRIT)
                self._banner(
                    f"集群未启动（{st.get('running', 0)}/{st.get('total', 0)} 运行中）。\n"
                    "启动虚拟机只会开启 Linux，OpenTenBase 进程需要单独启动 —— "
                    "请点右侧「启动集群」，或在虚拟机里执行：\n"
                    "cd /data/opentenbase/install && ./opentenbase_bin_v5.0/bin/opentenbase_ctl start -c opentenbase_config.ini",
                    show_btn=True)

        self.run_async(job, done, "检查环境…")

    def _auto_health(self) -> None:
        from app.modules import health

        def job():
            return health.inspect()

        def done(res, err):
            if err or not res:
                return
            try:
                _, val, m = self.ov_cards[0]
                val.configure(text=f"{res['score']}",
                              fg=OK if res["level"] == "ok" else (WARN if res["level"] == "warn" else CRIT))
                m.configure(text=f"{len(res['checks'])} 项检查 · {res['generated_at'][11:]}")
            except Exception:  # noqa: BLE001
                pass

        self.run_async(job, done, "计算健康分…")

    def _banner(self, text: str, show_btn: bool) -> None:
        self.banner_txt.configure(text=text)
        self.banner.pack(fill="x", pady=(0, 10), before=self.body)
        if show_btn:
            self.btn_start_cluster.pack(side="right", padx=10, pady=8)
        else:
            self.btn_start_cluster.pack_forget()

    def _hide_banner(self) -> None:
        self.banner.pack_forget()

    def _do_start_cluster(self) -> None:
        from app import cluster_ctl

        self.btn_start_cluster.configure(state="disabled", text="启动中…")

        def job():
            return cluster_ctl.start()

        def done(res, err):
            self.btn_start_cluster.configure(state="normal", text="启动集群")
            if err or not res or not res.get("ok"):
                self._banner("启动失败：" + (err or (res or {}).get("error") or "未知原因"),
                             show_btn=True)
                return
            self._boot_check()

        self.run_async(job, done, "启动集群中（约 20 秒）…")


def _no_llm_diagnose(session_diag):
    """不调 LLM 的会话诊断（复用 diagnose 但强制走规则引擎）。"""
    from app import llm as _llm

    old = _llm.available
    try:
        _llm.available = lambda: False  # type: ignore[assignment]
        return session_diag.diagnose(None)
    finally:
        _llm.available = old  # type: ignore[assignment]


def main() -> None:
    enable_dpi()
    app = App()
    app.mainloop()


if __name__ == "__main__":
    main()
