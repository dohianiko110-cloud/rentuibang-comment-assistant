import io
import os
import queue
import shutil
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

import tkinter as tk
from tkinter import messagebox, ttk

from rlb.config import ROOT, load_config, prepare_dirs
from rlb.store import CATEGORY_LABEL, Store
from rlb.util import extract_work_id, today_str
from rlb.runner import run_to_limit
from rlb.reporting import daily_counts, today_rows, set_reported

APP_TITLE = "任推邦评论助手 · B站 / 知乎"
PLATFORMS = [("B站", "bilibili"), ("知乎", "zhihu"), ("B站 + 知乎", "all")]
PLATFORM_LABEL = {"bilibili": "B站", "zhihu": "知乎", "all": "B站 + 知乎"}

# Color palette (modern light dashboard + dark log console)
C_BG = "#f1f5f9"
C_CARD = "#ffffff"
C_CARD_ALT = "#f8fafc"
C_BORDER = "#e2e8f0"
C_HEADER = "#0f172a"
C_HEADER_SUB = "#94a3b8"
C_TEXT = "#0f172a"
C_TEXT_MUTED = "#64748b"
C_PRIMARY = "#2563eb"
C_PRIMARY_HOVER = "#1d4ed8"
C_DANGER = "#dc2626"
C_DANGER_HOVER = "#b91c1c"
C_BILI = "#fb7299"
C_ZHIHU = "#0066ff"
C_INDIGO = "#6366f1"
C_LOG_BG = "#0f172a"
C_LOG_FG = "#e2e8f0"
C_FOOTER = "#e2e8f0"


def enable_dpi():
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            try:
                import ctypes

                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass


def ensure_user_config():
    target = ROOT / "config.json"
    if target.exists():
        return target
    mp = getattr(sys, "_MEIPASS", None)
    if mp and (Path(mp) / "config.json").exists():
        shutil.copyfile(Path(mp) / "config.json", target)
    return target


def build_category_choices(cfg=None):
    """Build [(display_label, category_key), ...] dynamically from config.json."""
    cfg = cfg or load_config()
    choices = [("全部类别（优先补充已命中类别）", None)]
    seen = set()
    for plat in ("bilibili", "zhihu"):
        cats = (cfg.get(plat) or {}).get("categories") or {}
        for key, item in cats.items():
            if key in seen:
                continue
            seen.add(key)
            cn = CATEGORY_LABEL.get(key, key)
            kw = (item or {}).get("keyword") or ""
            label = f"{cn}" + (f"（{kw}）" if kw else "")
            choices.append((label, key))
    return choices


def classify_log_line(line):
    """Return a Tkinter Text tag name for colorizing a single log line."""
    s = (line or "").strip()
    if not s:
        return "normal"
    if s.startswith("====") and "====" in s[4:]:
        return "header"
    if "[warn]" in s or "警告" in s:
        return "warn"
    if (
        s.startswith("[!]")
        or "[异常]" in s
        or "[待核对]" in s
        or "已暂停本次" in s
        or "Traceback" in s
        or "失败" in s
        or "Error:" in s
        or "Exception:" in s
    ):
        return "error"
    if "已核对评论并入库" in s or "✅" in s or "环境自检通过" in s or "已发布并入库" in s or "登录状态: OK" in s:
        return "success"
    if (
        s.startswith("命中:")
        or s.startswith("筛选依据")
        or s.startswith("模板:")
        or s.startswith("拟评论:")
        or s.startswith("回复对象:")
    ):
        return "hit"
    if s.startswith("skip:") or "跳过" in s:
        return "skip"
    return "normal"


class QueueWriter:
    def __init__(self, q):
        self.q = q

    def write(self, s):
        if s:
            self.q.put(str(s))

    def flush(self):
        pass

    def isatty(self):
        return False


def _make_app_icon():
    """Create a small crisp PhotoImage icon in memory without external files."""
    try:
        from PIL import Image, ImageDraw, ImageTk

        im = Image.new("RGBA", (48, 48), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        d.rounded_rectangle([2, 2, 45, 45], radius=12, fill=(37, 99, 235, 255))
        d.rounded_rectangle([10, 12, 38, 30], radius=6, fill=(255, 255, 255, 245))
        d.polygon([(18, 29), (26, 29), (16, 37)], fill=(255, 255, 255, 245))
        d.rectangle([15, 17, 33, 20], fill=(37, 99, 235, 255))
        d.rectangle([15, 23, 27, 26], fill=(99, 102, 241, 255))
        return ImageTk.PhotoImage(im)
    except Exception:
        return None


# ---------------------------------------------------------------------- tasks
def _make_bot(platform, cfg, store, dry_run=False):
    if platform == "bilibili":
        from rlb.bilibili import BilibiliBot

        return BilibiliBot(cfg, store, dry_run=dry_run)
    from rlb.zhihu import ZhihuBot

    return ZhihuBot(cfg, store, dry_run=dry_run)


def task_login(platform, emit, stop_event=None):
    cfg = load_config()
    prepare_dirs(cfg)
    store = Store.from_config(cfg)
    try:
        bot = _make_bot(platform, cfg, store)
        bot.stop_event = stop_event
        with bot:
            ok = bot.ensure_login(interactive=True)
        emit(f"[{platform}] 登录状态: {'OK，Cookie 已保存在本地 profile' if ok else '未完成'}\n")
    finally:
        store.close()


def task_run(platform, category, limit, dry_run, stop_event, emit):
    cfg = load_config()
    prepare_dirs(cfg)
    store = Store.from_config(cfg)
    platforms = ["bilibili", "zhihu"] if platform == "all" else [platform]
    total = 0
    try:
        for plat in platforms:
            if stop_event.is_set():
                break
            bot = _make_bot(plat, cfg, store, dry_run)
            bot.stop_event = stop_event
            with bot:
                if not bot.ensure_login(interactive=True):
                    emit(f"[{plat}] 未登录，跳过。请先点击对应平台的「登录」按钮。\n")
                    continue
                cats = list(bot.categories().keys())
                if category:
                    cats = [c for c in cats if c == category]
                posted = len(run_to_limit(bot, cats, limit))
                total += posted
                if dry_run:
                    emit(f"[{plat}] 干跑共命中 {bot.preview_count} 条，未发布。需要发布时请取消勾选干跑模式。\n")
                else:
                    emit(f"[{plat}] 本次完成 {posted} 条\n")
        if not dry_run:
            for p in store.export_manifests(today_str(), platforms=platforms):
                emit(f"当日回填清单: {p}\n")
    finally:
        store.close()
    if dry_run:
        emit("干跑结束（未发布、未入库）。\n")
    elif total:
        emit(f"任务结束，共新增 {total} 条。记得当天到任推邦完成回填。\n")
    else:
        emit("任务结束，没有新增可回填记录。\n")


def task_status(emit):
    cfg = load_config()
    store = Store.from_config(cfg)
    try:
        per_day = cfg["limits"].get("per_day_per_platform", 10)
        day = today_str()
        emit(f"日期: {day}    每日上限: 每平台 {per_day} 条\n")
        for plat in ("bilibili", "zhihu"):
            used = store.count_today(plat, day)
            total = store.count_total(plat)
            emit(f"  {plat:<9} 今日 {used}/{per_day}    历史累计 {total}\n")
        for plat in ("bilibili", "zhihu"):
            waiting = store.pending_evidence(plat)
            if waiting:
                emit(f"  [待核对] {PLATFORM_LABEL[plat]} {len(waiting)} 条未取得有效截图，已防重，点击「截图补验」只检查页面。\n")
        reporting = today_rows(store, day)
        emit(f"  今日可回填 {len(reporting)} 条，已手动标记 {sum(r['reported'] for r in reporting)} 条。请当天到任推邦提交。\n")
        rows = store.recent_records(10)
        if rows:
            emit("\n最近 10 条:\n")
            for r in reversed(rows):
                emit(
                    f"  [{r['day']}] {r['platform']} {r['category']} {r['work_id']} "
                    f"{r['status']} comment_id={r['comment_id']} {r['work_url']}\n"
                )
        paths = store.export_manifests(day)
        if paths:
            for path in paths:
                emit(f"\n当日回填清单: {path}\n")
        else:
            emit("\n当日暂无评论记录，尚未生成回填清单。\n")
    finally:
        store.close()


def task_recheck(emit, stop_event):
    cfg = load_config()
    store = Store.from_config(cfg)
    try:
        for plat in ("zhihu", "bilibili"):
            records = store.pending_evidence(plat)
            label = PLATFORM_LABEL[plat]
            if not records:
                emit(f"{label}没有待补验记录。\n")
                continue
            if stop_event.is_set():
                break
            with _make_bot(plat, cfg, store, dry_run=True) as bot:
                bot.stop_event = stop_event
                if not bot.ensure_login(interactive=False):
                    emit(f"请先登录{label}，再点击「截图补验」。\n")
                    continue
                done = 0
                for record in records:
                    if stop_event.is_set():
                        break
                    try:
                        done += int(bool(bot.recheck_evidence(record)))
                    except Exception as exc:
                        emit(f"[待核对] {record['work_url']} 补验异常 {exc}\n")
                emit(f"{label}补验已确认 {done} 条，仍待核对 {len(records) - done} 条。没有发布新评论。\n")
    finally:
        store.close()


def task_selfcheck(emit):
    cfg = load_config()
    prepare_dirs(cfg)
    emit(f"程序目录: {ROOT}\n")
    emit(
        f"Python: {sys.version.split()[0]}    模式: {'打包exe' if getattr(sys, 'frozen', False) else '源码'}\n"
    )
    try:
        import PIL

        emit(f"Pillow: {PIL.__version__}\n")
    except Exception as e:
        emit(f"Pillow: 不可用 ({e})\n")
    cats = cfg.get("bilibili", {}).get("categories", {})
    emit(f"配置品牌: {cfg.get('brand')}    类别: {', '.join(cats.keys()) or '空'}\n")
    from rlb.relevance import assess, asks_about_promotion, assess_work

    if (assess("c2_team", "开源游戏引擎与 AI 代理").action != "skip"
            or assess("c1_wangtui", "网盘使用教程").action != "question"
            or not asks_about_promotion("这个工具如何变现？")
            or asks_about_promotion("怎么下载？求链接")):
        raise RuntimeError("作品主题或提问识别自检失败")
    emit("筛选自检通过：排除无关作品，普通教程仅匹配推广或变现提问。\n")
    from rlb.selection import card_fields, card_priority
    from rlb.util import now_ts

    cutoff = now_ts() - 14 * 86400
    def rank(text, date):
        data = card_fields({"heading": text, "date": date})
        return card_priority(data, "c1_wangtui", {}, [], cutoff)

    if rank("游戏结算", "昨天") is not None or not rank("网盘拉新", "昨天") < rank("网盘拉新", "30天前"):
        raise RuntimeError("搜索结果预筛或日期排序自检失败")
    emit("搜索自检通过：先核对标题，近期相关作品优先。\n")
    if (assess("c2_team", "拉新工作室").action != "skip"
            or assess("c2_team", "拉新工作室日均20单").action != "post"
            or assess("c3_cheat", "网盘拉新扣量").action != "complaint"
            or assess("c4_tool", "AI工具教程").action != "question"):
        raise RuntimeError("四类筛选自检失败")
    if assess_work("zhihu", "c2_team", "拉新项目的推广渠道有哪些？").action != "post":
        raise RuntimeError("知乎直接评论自检失败")
    emit("四类筛选自检通过，知乎作品直接评论规则正常。\n")
    emit("正在启动 Chromium 做实际测试…\n")
    from rlb.browser import BrowserSession

    tmp_profile = Path(tempfile.mkdtemp(prefix="selfcheck_", dir=str(cfg["paths"]["log_dir"])))
    try:
        with BrowserSession(tmp_profile, headless=True) as ctx:
            page = ctx.new_page()
            page.goto("about:blank")
            from rlb.zhihu import ZhihuBot
            check = ZhihuBot(cfg, None, dry_run=True)
            page.set_content("""
                <button onclick="window.wrong=true">添加评论</button>
                <div class="AnswerItem" name="111">
                  <button onclick="this.nextElementSibling.hidden=false">1 条评论</button>
                  <div class="Comments-container" hidden>
                    <div data-id="222"><div class="CommentContent">评论定位测试</div></div>
                  </div>
                </div>""")
            thread = check._open_comments(page, "https://www.zhihu.com/question/10/answer/111")
            loc = check._comment_in_thread(thread, {"comment_id": "222", "comment_text": "评论定位测试"})
            if loc is None or page.evaluate("!!window.wrong"):
                raise RuntimeError("知乎回答评论区定位失败")
            emit("知乎取证自检通过：已区别问题和回答，评论 ID 与全文匹配。\n")
            wd = page.evaluate("() => navigator.webdriver")
            emit(f"浏览器启动: OK (navigator.webdriver={wd})\n")
            page.close()
    finally:
        shutil.rmtree(tmp_profile, ignore_errors=True)
    emit("环境自检通过 ✅\n")


# ---------------------------------------------------------------------- app
class App:
    def __init__(self, root, q=None):
        self.root = root
        self.queue = q or queue.Queue()
        self.busy = False
        self._closing = False
        self.stop_event = threading.Event()
        self.task_buttons = []
        self._cat_map = {}
        self._icon_ref = None
        ensure_user_config()
        self._setup_window()
        self._setup_style()
        self._build_ui()
        self._reload_config_controls()
        self.queue.put(self._welcome_text())
        self.root.after(80, self._drain_queue)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._refresh_counts()
        self.root.after(4000, self._refresh_while_running)

    def _welcome_text(self):
        return (
            "使用指南：1) 首次先点上方卡片「登录 B站」「登录 知乎」扫码  "
            "2) 建议先勾选「干跑」试跑确认命中规则  "
            "3) 取消干跑点击「▶ 正式发布」，取证截图会自动用红框圈出你的评论\n"
            "知乎明确的拉新项目直接评论作品，不转类、不查主页。普通 AI 工具和网盘教程只回复推广或变现提问。\n"
            "提示：B站与知乎分别导出「回填清单_B站_日期.xlsx」（姓名：冰岛）与「回填清单_知乎_日期.xlsx」（姓名：谭斌），"
            "可在 config.json 修改 reporter_name；运行日志同步保存至 output/logs/。\n"
        )

    def _setup_window(self):
        self.root.title(APP_TITLE)
        self.root.geometry("1120x810")
        self.root.minsize(980, 700)
        self.root.configure(bg=C_BG)
        icon = _make_app_icon()
        if icon is not None:
            self._icon_ref = icon
            try:
                self.root.iconphoto(True, icon)
            except Exception:
                pass

    def _setup_style(self):
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure("TFrame", background=C_BG)
        style.configure(
            "TLabel", background=C_BG, font=("Microsoft YaHei UI", 10), foreground=C_TEXT
        )
        style.configure(
            "TButton",
            font=("Microsoft YaHei UI", 9),
            padding=(12, 6),
            background="#f8fafc",
            foreground=C_TEXT,
            borderwidth=1,
        )
        style.map("TButton", background=[("active", "#e2e8f0"), ("disabled", "#f1f5f9")])

        style.configure(
            "Accent.TButton",
            font=("Microsoft YaHei UI", 10, "bold"),
            foreground="#ffffff",
            background=C_PRIMARY,
            padding=(18, 7),
            borderwidth=0,
        )
        style.map(
            "Accent.TButton",
            background=[("active", C_PRIMARY_HOVER), ("disabled", "#93c5fd")],
            foreground=[("disabled", "#ffffff")],
        )

        style.configure(
            "Danger.TButton",
            font=("Microsoft YaHei UI", 10, "bold"),
            foreground="#ffffff",
            background=C_DANGER,
            padding=(14, 7),
            borderwidth=0,
        )
        style.map(
            "Danger.TButton",
            background=[("active", C_DANGER_HOVER), ("disabled", "#cbd5e1")],
            foreground=[("disabled", "#64748b")],
        )

        style.configure(
            "Card.TButton",
            font=("Microsoft YaHei UI", 9),
            padding=(10, 5),
            background="#f1f5f9",
            foreground="#1e293b",
        )
        style.map("Card.TButton", background=[("active", "#e2e8f0")])

        style.configure("Small.TButton", font=("Microsoft YaHei UI", 9), padding=(8, 4))
        style.configure("TCheckbutton", background=C_CARD, font=("Microsoft YaHei UI", 10))
        style.configure("TCombobox", font=("Microsoft YaHei UI", 10), padding=4)
        style.configure("TSpinbox", font=("Microsoft YaHei UI", 10), padding=4)

    def _draw_progress_bar(self, canvas, used, per_day, color):
        canvas.delete("all")
        w = max(160, canvas.winfo_width() or 240)
        h = 10
        canvas.create_rectangle(0, 0, w, h, fill="#e2e8f0", outline="")
        ratio = min(1.0, max(0.0, float(used) / max(1, int(per_day))))
        fill_w = int(round(w * ratio))
        if fill_w > 0:
            canvas.create_rectangle(0, 0, fill_w, h, fill=color, outline="")

    def _make_kpi_card(self, parent, title, accent_color, btn_text, btn_cmd):
        outer = tk.Frame(parent, bg=C_CARD, highlightbackground=C_BORDER, highlightthickness=1)
        tk.Frame(outer, bg=accent_color, height=4).pack(fill="x")
        inner = tk.Frame(outer, bg=C_CARD, padx=14, pady=10)
        inner.pack(fill="both", expand=True)

        top = tk.Frame(inner, bg=C_CARD)
        top.pack(fill="x")
        tk.Label(
            top, text=title, bg=C_CARD, fg=C_TEXT, font=("Microsoft YaHei UI", 11, "bold")
        ).pack(side="left")
        btn = ttk.Button(top, text=btn_text, style="Card.TButton", command=btn_cmd)
        btn.pack(side="right")

        mid = tk.Frame(inner, bg=C_CARD)
        mid.pack(fill="x", pady=(8, 6))
        num_var = tk.StringVar(value="0 / 10")
        tot_var = tk.StringVar(value="历史累计 0")
        tk.Label(
            mid,
            textvariable=num_var,
            bg=C_CARD,
            fg=C_TEXT,
            font=("Microsoft YaHei UI", 18, "bold"),
        ).pack(side="left")
        tk.Label(
            mid,
            textvariable=tot_var,
            bg=C_CARD,
            fg=C_TEXT_MUTED,
            font=("Microsoft YaHei UI", 9),
        ).pack(side="right", anchor="s", pady=(0, 3))

        bar = tk.Canvas(inner, height=10, bg="#e2e8f0", highlightthickness=0)
        bar.pack(fill="x")
        return outer, num_var, tot_var, bar, btn

    def _build_ui(self):
        # ---------------- Header ----------------
        header = tk.Frame(self.root, bg=C_HEADER, height=72)
        header.pack(fill="x")
        header.pack_propagate(False)
        tk.Frame(self.root, bg="#3b82f6", height=2).pack(fill="x")

        left_h = tk.Frame(header, bg=C_HEADER)
        left_h.pack(side="left", padx=20, pady=12)

        badge = tk.Canvas(left_h, width=38, height=38, bg=C_HEADER, highlightthickness=0)
        badge.pack(side="left", padx=(0, 12))
        badge.create_rectangle(2, 2, 36, 36, fill="#2563eb", outline="#60a5fa", width=1)
        badge.create_text(19, 19, text="任", fill="#ffffff", font=("Microsoft YaHei UI", 15, "bold"))

        titles = tk.Frame(left_h, bg=C_HEADER)
        titles.pack(side="left")
        tk.Label(
            titles,
            text="任推邦评论助手",
            bg=C_HEADER,
            fg="#ffffff",
            font=("Microsoft YaHei UI", 15, "bold"),
        ).pack(anchor="w")
        tk.Label(
            titles,
            text="B站 / 知乎   ·   核对作品和回复对象   →   验证截图   →   当天回填",
            bg=C_HEADER,
            fg=C_HEADER_SUB,
            font=("Microsoft YaHei UI", 9),
        ).pack(anchor="w")

        right_h = tk.Frame(header, bg=C_HEADER)
        right_h.pack(side="right", padx=20)
        mode_text = "桌面版" if getattr(sys, "frozen", False) else "源码版"
        tk.Label(
            right_h,
            text=mode_text,
            bg="#1e293b",
            fg="#cbd5e1",
            font=("Microsoft YaHei UI", 9),
            padx=10,
            pady=4,
        ).pack(side="right", padx=(8, 0))

        self.pill_var = tk.StringVar(value="● 就绪")
        self.pill_label = tk.Label(
            right_h,
            textvariable=self.pill_var,
            bg="#064e3b",
            fg="#6ee7b7",
            font=("Microsoft YaHei UI", 9, "bold"),
            padx=12,
            pady=4,
        )
        self.pill_label.pack(side="right")

        # ---------------- Footer status bar ----------------
        bar = tk.Frame(self.root, bg=C_FOOTER, height=30)
        bar.pack(side="bottom", fill="x")
        bar.pack_propagate(False)
        self.status_var = tk.StringVar(value="就绪 · 配置更改将在下次任务生效")
        self.counts_var = tk.StringVar(value=f"日期 {today_str()}")
        tk.Label(
            bar,
            textvariable=self.status_var,
            bg=C_FOOTER,
            fg="#334155",
            font=("Microsoft YaHei UI", 9),
        ).pack(side="left", padx=16)
        tk.Label(
            bar,
            textvariable=self.counts_var,
            bg=C_FOOTER,
            fg="#475569",
            font=("Microsoft YaHei UI", 9),
        ).pack(side="right", padx=16)

        # ---------------- Main body ----------------
        body = tk.Frame(self.root, bg=C_BG)
        body.pack(fill="both", expand=True, padx=16, pady=12)

        # Row 1: 3-column KPI & quick tools
        kpi_row = tk.Frame(body, bg=C_BG)
        kpi_row.pack(fill="x", pady=(0, 10))
        kpi_row.columnconfigure(0, weight=1, uniform="kpi")
        kpi_row.columnconfigure(1, weight=1, uniform="kpi")
        kpi_row.columnconfigure(2, weight=1, uniform="kpi")

        b_card, self.bili_num_var, self.bili_tot_var, self.bili_bar, self.btn_login_bili = (
            self._make_kpi_card(
                kpi_row,
                "B站 · 今日进度",
                C_BILI,
                "登录 B站",
                lambda: self._on_login("bilibili"),
            )
        )
        b_card.grid(row=0, column=0, sticky="nsew", padx=(0, 8))

        z_card, self.zhihu_num_var, self.zhihu_tot_var, self.zhihu_bar, self.btn_login_zhihu = (
            self._make_kpi_card(
                kpi_row,
                "知乎 · 今日进度",
                C_ZHIHU,
                "登录 知乎",
                lambda: self._on_login("zhihu"),
            )
        )
        z_card.grid(row=0, column=1, sticky="nsew", padx=4)

        # Quick tools card
        t_card = tk.Frame(kpi_row, bg=C_CARD, highlightbackground=C_BORDER, highlightthickness=1)
        tk.Frame(t_card, bg=C_INDIGO, height=4).pack(fill="x")
        t_inner = tk.Frame(t_card, bg=C_CARD, padx=14, pady=10)
        t_inner.pack(fill="both", expand=True)
        tk.Label(
            t_inner,
            text="快捷工具",
            bg=C_CARD,
            fg=C_TEXT,
            font=("Microsoft YaHei UI", 11, "bold"),
        ).pack(anchor="w", pady=(0, 8))
        grid = tk.Frame(t_inner, bg=C_CARD)
        grid.pack(fill="both", expand=True)
        grid.columnconfigure(0, weight=1, uniform="tool")
        grid.columnconfigure(1, weight=1, uniform="tool")
        tools = [
            ("取证截图", lambda: self._open_path(load_config()["paths"]["evidence_dir"])),
            ("回填清单", lambda: self._open_path(load_config()["paths"]["manifest_dir"])),
            ("配置文件", lambda: self._open_path(ensure_user_config(), is_file=True)),
            ("跳过名单", self._on_block_dialog),
        ]
        for idx, (label, cmd) in enumerate(tools):
            r, c = divmod(idx, 2)
            ttk.Button(grid, text=label, style="Card.TButton", command=cmd).grid(
                row=r,
                column=c,
                sticky="ew",
                padx=(0 if c == 0 else 4, 4 if c == 0 else 0),
                pady=(0 if r == 0 else 4, 4 if r == 0 else 0),
            )
        t_card.grid(row=0, column=2, sticky="nsew", padx=(8, 0))

        # Row 2: Task control card
        ctrl_card = tk.Frame(body, bg=C_CARD, highlightbackground=C_BORDER, highlightthickness=1)
        ctrl_card.pack(fill="x", pady=(0, 10))

        row1 = tk.Frame(ctrl_card, bg=C_CARD)
        row1.pack(fill="x", padx=14, pady=(12, 8))

        def lbl(parent, text):
            return tk.Label(
                parent, text=text, bg=C_CARD, fg="#334155", font=("Microsoft YaHei UI", 10)
            )

        lbl(row1, "目标平台").pack(side="left")
        self.platform_var = tk.StringVar(value="B站")
        self.platform_box = ttk.Combobox(
            row1,
            textvariable=self.platform_var,
            values=[p[0] for p in PLATFORMS],
            state="readonly",
            width=11,
        )
        self.platform_box.pack(side="left", padx=(6, 16))

        lbl(row1, "推广场景").pack(side="left")
        self.cat_var = tk.StringVar(value="")
        self.cat_box = ttk.Combobox(
            row1,
            textvariable=self.cat_var,
            values=[],
            state="readonly",
            width=28,
        )
        self.cat_box.pack(side="left", padx=(6, 16))

        lbl(row1, "本次上限").pack(side="left")
        self.limit_var = tk.StringVar(value="3")
        self.limit_spin = ttk.Spinbox(
            row1, from_=1, to=10, textvariable=self.limit_var, width=4, state="normal"
        )
        self.limit_spin.pack(side="left", padx=(6, 16))

        self.btn_fill = ttk.Button(row1, text="按今日余量", style="Small.TButton", command=self._fill_remaining)
        self.btn_fill.pack(side="left", padx=(0, 14))
        self.dry_var = tk.BooleanVar(value=False)
        self.dry_chk = ttk.Checkbutton(
            row1, text="干跑预览（不发布）", variable=self.dry_var
        )
        self.dry_chk.pack(side="left")

        self.rule_var = tk.StringVar()
        self.cat_var.trace_add("write", lambda *_: self._set_rule_hint())
        tk.Label(ctrl_card, textvariable=self.rule_var, bg="#eff6ff", fg="#1e40af", anchor="w",
                 font=("Microsoft YaHei UI", 9), padx=10, pady=6).pack(fill="x", padx=14)

        row2 = tk.Frame(ctrl_card, bg=C_CARD)
        row2.pack(fill="x", padx=14, pady=(10, 12))
        self.btn_run = ttk.Button(
            row2, text="▶ 正式发布", style="Accent.TButton", command=self._on_run
        )
        self.dry_var.trace_add("write", lambda *_: self.btn_run.configure(
            text="▶ 干跑预览（不发布）" if self.dry_var.get() else "▶ 正式发布"
        ))
        self.btn_stop = ttk.Button(
            row2, text="■ 停止任务", style="Danger.TButton", command=self._on_stop, state="disabled"
        )
        self.btn_status = ttk.Button(row2, text="今日状态", command=self._on_status)
        self.btn_recheck = ttk.Button(
            row2, text="截图补验",
            command=lambda: self._start_task("截图补验 · 只查不发",
                                             lambda emit: task_recheck(emit, self.stop_event))
        )
        self.btn_report = ttk.Button(row2, text="今日回填", command=self._report_dialog)
        self.btn_check = ttk.Button(row2, text="环境自检", command=self._on_selfcheck)
        self.btn_dir = ttk.Button(
            row2, text="程序目录", command=lambda: self._open_path(ROOT)
        )
        for b in (self.btn_run, self.btn_stop, self.btn_status, self.btn_recheck, self.btn_report, self.btn_check):
            b.pack(side="left", padx=(0, 8))
        self.btn_dir.pack(side="right")

        self.task_buttons = [
            self.btn_login_bili,
            self.btn_login_zhihu,
            self.btn_run,
            self.btn_status,
            self.btn_recheck,
            self.btn_report, self.btn_fill,
            self.btn_check,
        ]

        # Row 3: Colored Log Console
        log_card = tk.Frame(body, bg=C_CARD, highlightbackground=C_BORDER, highlightthickness=1)
        log_card.pack(fill="both", expand=True)

        log_top = tk.Frame(log_card, bg=C_CARD)
        log_top.pack(fill="x", padx=14, pady=(9, 6))
        tk.Label(
            log_top,
            text="实时运行日志",
            bg=C_CARD,
            fg=C_TEXT,
            font=("Microsoft YaHei UI", 10, "bold"),
        ).pack(side="left")
        tk.Label(
            log_top,
            text="自动归档至 output/logs/",
            bg=C_CARD,
            fg=C_TEXT_MUTED,
            font=("Microsoft YaHei UI", 9),
        ).pack(side="left", padx=(10, 0))
        ttk.Button(
            log_top, text="清空日志", style="Small.TButton", command=self._on_clear_log
        ).pack(side="right")
        ttk.Button(
            log_top,
            text="打开日志目录",
            style="Small.TButton",
            command=lambda: self._open_path(load_config()["paths"]["log_dir"]),
        ).pack(side="right", padx=(0, 6))

        text_wrap = tk.Frame(log_card, bg=C_LOG_BG)
        text_wrap.pack(fill="both", expand=True, padx=12, pady=(0, 12))
        self.log_text = tk.Text(
            text_wrap,
            bg=C_LOG_BG,
            fg=C_LOG_FG,
            insertbackground="#ffffff",
            font=("Microsoft YaHei UI", 10),
            relief="flat",
            padx=12,
            pady=10,
            spacing1=2,
            spacing3=2,
            wrap="word",
            state="disabled",
        )
        self.log_text.tag_configure("normal", foreground="#e2e8f0")
        self.log_text.tag_configure("header", foreground="#38bdf8", font=("Microsoft YaHei UI", 10, "bold"))
        self.log_text.tag_configure("success", foreground="#34d399", font=("Microsoft YaHei UI", 10, "bold"))
        self.log_text.tag_configure("hit", foreground="#fbbf24")
        self.log_text.tag_configure("warn", foreground="#fb923c")
        self.log_text.tag_configure("skip", foreground="#94a3b8")
        self.log_text.tag_configure("error", foreground="#f87171", font=("Microsoft YaHei UI", 10, "bold"))

        scroll = ttk.Scrollbar(text_wrap, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.log_text.pack(side="left", fill="both", expand=True)

    # ------------------------------------------------------------ config sync
    def _reload_config_controls(self):
        try:
            cfg = load_config()
            choices = build_category_choices(cfg)
            self._cat_map = dict(choices)
            labels = [lbl for lbl, _ in choices]
            self.cat_box.configure(values=labels)
            if self.cat_var.get() not in self._cat_map and labels:
                self.cat_var.set(labels[0])
            per_day = max(1, min(10, int(cfg.get("limits", {}).get("per_day_per_platform", 10))))
            self.limit_spin.configure(to=per_day)
        except Exception:
            pass

    # ------------------------------------------------------------ logging/queue
    def _emit(self, s):
        self.queue.put(str(s))

    def _write_log_file(self, text):
        try:
            cfg = load_config()
            log_dir = Path(cfg["paths"]["log_dir"])
            log_dir.mkdir(parents=True, exist_ok=True)
            p = log_dir / f"gui_{today_str()}.log"
            with p.open("a", encoding="utf-8") as f:
                f.write(text)
        except Exception:
            pass

    def _drain_queue(self):
        if self._closing:
            return
        chunks = []
        while True:
            try:
                chunks.append(self.queue.get_nowait())
            except queue.Empty:
                break
        if chunks:
            full = "".join(chunks)
            self._append_log(full)
            self._write_log_file(full)
        try:
            if not self._closing and self.root.winfo_exists():
                self.root.after(80, self._drain_queue)
        except tk.TclError:
            pass

    def _append_log(self, text):
        if self._closing:
            return
        self.log_text.configure(state="normal")
        for line in text.splitlines(keepends=True):
            tag = classify_log_line(line)
            self.log_text.insert("end", line, tag)
        try:
            lines = int(self.log_text.index("end-1c").split(".")[0])
            if lines > 6000:
                self.log_text.delete("1.0", "1500.0")
        except Exception:
            pass
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    # ------------------------------------------------------------ state helpers
    def _set_pill(self, text, bg, fg):
        self.pill_var.set(text)
        self.pill_label.configure(bg=bg, fg=fg)

    def _set_busy(self, busy):
        self.busy = busy
        for b in self.task_buttons:
            b.configure(state="disabled" if busy else "normal")
        self.btn_stop.configure(state="normal" if busy else "disabled")
        for w in (self.platform_box, self.cat_box):
            w.configure(state="disabled" if busy else "readonly")
        self.limit_spin.configure(state="disabled" if busy else "normal")
        self.dry_chk.configure(state="disabled" if busy else "normal")
        if busy:
            self._set_pill("● 运行中", "#1e3a8a", "#93c5fd")
        else:
            self._set_pill("● 就绪", "#064e3b", "#6ee7b7")

    def _refresh_while_running(self):
        if self._closing:
            return
        if self.busy or self._shown_day != today_str():
            self._refresh_counts()
        self.root.after(4000, self._refresh_while_running)

    def _refresh_counts(self):
        self._shown_day = today_str()
        try:
            cfg = load_config()
            store = Store.from_config(cfg)
            try:
                per = max(1, min(10, int(cfg["limits"].get("per_day_per_platform", 10))))
                b_today, bp, br = daily_counts(store, "bilibili", self._shown_day, per)
                z_today, zp, zr = daily_counts(store, "zhihu", self._shown_day, per)
                rows = today_rows(store, self._shown_day)
                marked = sum(r["reported"] for r in rows)
            finally:
                store.close()
            self.bili_num_var.set(f"{b_today} / {per}")
            self.bili_tot_var.set(f"待核对 {bp}  ·  可新增 {br}")
            self.zhihu_num_var.set(f"{z_today} / {per}")
            self.zhihu_tot_var.set(f"待核对 {zp}  ·  可新增 {zr}")
            self.btn_report.configure(text=f"今日回填 {marked}/{len(rows)}")
            self.root.after(
                20,
                lambda: (
                    self._draw_progress_bar(self.bili_bar, b_today, per, C_BILI),
                    self._draw_progress_bar(self.zhihu_bar, z_today, per, C_ZHIHU),
                ),
            )
            self.counts_var.set(f"{today_str()}  ·  已确认 {b_today + z_today} 条  ·  待标记回填 {len(rows) - marked} 条")
        except Exception:
            pass

    def _start_task(self, title, work):
        if self.busy:
            self._append_log("当前有任务在运行，请等待完成或点「停止任务」。\n")
            return
        self._reload_config_controls()
        self.stop_event.clear()
        self._set_busy(True)
        self.status_var.set(f"运行中：{title}")
        self.queue.put(f"\n===== {title} · {time.strftime('%H:%M:%S')} =====\n")

        def runner():
            try:
                work(self._emit)
            except Exception:
                self._emit("\n[异常]\n" + traceback.format_exc())
            finally:
                try:
                    if not self._closing and self.root.winfo_exists():
                        self.root.after(0, self._task_done)
                except Exception:
                    pass

        threading.Thread(target=runner, daemon=True).start()

    def _task_done(self):
        if self._closing:
            return
        self._set_busy(False)
        self.status_var.set("就绪 · 配置更改将在下次任务生效")
        self._refresh_counts()

    # ------------------------------------------------------------ handlers
    def _set_rule_hint(self):
        hints = {
            "c1_wangtui": "网推渠道型    知乎对明确的拉新作品直接评论，B站核对作者主页。普通教程只回复推广或变现提问。",
            "c2_team": "团队痕迹型    知乎对拉新项目和渠道问题直接评论，不转类、不查主页。只有明确的团队作品使用团队话术。",
            "c3_cheat": "被坑经历型    作品涉及扣量、拖欠结算或跑路。只回复有实际经历的投诉者，跳过作者。",
            "c4_tool": "工具求取型    只回复明确询问推广、拉新或变现的人。单纯求分享、下载和使用咨询都跳过。",
        }
        self.rule_var.set(hints.get(self._cat_map.get(self.cat_var.get()),
            "近 14 天发布，或截图能看到近 7 天已有评论。普通教程只回复明确的推广或变现提问。请当天完成回填。"))

    def _fill_remaining(self):
        cfg = load_config()
        per = max(1, min(10, int(cfg["limits"].get("per_day_per_platform", 10))))
        selected = dict(PLATFORMS)[self.platform_var.get()]
        plats = ["zhihu", "bilibili"] if selected == "all" else [selected]
        store = Store.from_config(cfg)
        try:
            left = {p: daily_counts(store, p, today_str(), per)[2] for p in plats}
        finally:
            store.close()
        if max(left.values()):
            self.limit_var.set(str(max(left.values())))
        self._refresh_counts()
        self._append_log("今日可新增 " + "，".join(f"{PLATFORM_LABEL[p]} {n} 条" for p, n in left.items())
                         + "。按各平台余量分别限制，未启动任务。\n")

    def _report_dialog(self):
        dlg = tk.Toplevel(self.root)
        dlg.title("今日回填 · 仅本地记录")
        dlg.geometry("920x490")
        dlg.minsize(780, 390)
        dlg.transient(self.root)
        dlg.grab_set()
        day = today_str()
        cfg = load_config()
        tk.Label(dlg, text=f"{day}   请在任推邦完成当天回填后再做标记。标记仅保存在本机，不会提交到平台。",
                 font=("Microsoft YaHei UI", 10), fg="#1e40af", bg="#eff6ff", padx=12, pady=10).pack(fill="x")
        frame = ttk.Frame(dlg)
        frame.pack(fill="both", expand=True, padx=12, pady=10)
        tree = ttk.Treeview(frame, columns=("platform","scene","title","status"), show="headings", selectmode="browse")
        for key, text, size in (("platform","平台",70),("scene","选作品方向",128),("title","作品标题",470),("status","回填标记",120)):
            tree.heading(key, text=text)
            tree.column(key, width=size, stretch=key=="title", anchor="w")
        scroll = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        tree.pack(side="left", fill="both", expand=True)
        details = tk.StringVar()
        tk.Label(dlg, textvariable=details, justify="left", anchor="w", wraplength=820, height=4,
                 font=("Microsoft YaHei UI", 9), padx=14).pack(fill="x")
        by_id = {}

        def selected():
            return by_id.get(tree.focus())

        def show(*args):
            row = selected()
            if row:
                details.set(f"{row['work_url']}\n{row['comment_text']}")
            else:
                details.set("请选择一条记录。" if by_id else "今天还没有取证通过的评论。待核对项请先使用「截图补验」。")

        def refresh(keep=""):
            store = Store.from_config(cfg)
            try:
                rows = today_rows(store, day)
            finally:
                store.close()
            tree.delete(*tree.get_children())
            by_id.clear()
            for record in rows:
                rid = str(record["id"])
                by_id[rid] = record
                tree.insert("", "end", iid=rid, values=(PLATFORM_LABEL[record["platform"]],
                            CATEGORY_LABEL.get(record["category"], ""),record["work_title"],record["flag"]))
            if by_id:
                key = keep if keep in by_id else next(iter(by_id))
                tree.selection_set(key)
                tree.focus(key)
                tree.see(key)
            show()

        def change():
            row = selected()
            if not row:
                return
            store = Store.from_config(cfg)
            try:
                set_reported(store, row["id"], not row["reported"])
            except ValueError as exc:
                messagebox.showwarning("无法标记", str(exc), parent=dlg)
            finally:
                store.close()
            refresh(str(row["id"]))
            self._refresh_counts()

        def shot():
            row = selected()
            if row:
                path = Path(row["screenshot"] or "").resolve()
                if path.is_file() and path.suffix.lower() == ".png":
                    self._open_path(path, is_file=True)
                else:
                    messagebox.showwarning("截图缺失", "未找到该评论的取证图。", parent=dlg)

        def copy_link():
            if selected():
                dlg.clipboard_clear()
                dlg.clipboard_append(selected()["work_url"])

        tree.bind("<<TreeviewSelect>>", show)
        tree.bind("<Double-1>", lambda e: shot())
        actions = ttk.Frame(dlg)
        actions.pack(fill="x", padx=12, pady=12)
        for label, cmd in (("复制作品链接", copy_link), ("查看截图", shot), ("标记已回填 / 撤销", change),
                           ("打开清单目录", lambda: self._open_path(cfg["paths"]["manifest_dir"]))):
            ttk.Button(actions, text=label, command=cmd).pack(side="left", padx=(0, 7))
        ttk.Button(actions, text="关闭", command=dlg.destroy).pack(side="right")
        refresh()

    def _on_login(self, platform):
        label = PLATFORM_LABEL[platform]
        ev = self.stop_event
        self._start_task(f"登录 {label}", lambda emit: task_login(platform, emit, stop_event=ev))

    def _on_run(self):
        self._reload_config_controls()
        plat = dict(PLATFORMS)[self.platform_var.get()]
        cat_label = self.cat_var.get()
        cat = self._cat_map.get(cat_label)
        try:
            per_day = max(1, int(load_config().get("limits", {}).get("per_day_per_platform", 10)))
        except Exception:
            per_day = 10
        try:
            limit = int(self.limit_var.get())
        except Exception:
            limit = 3
        limit = max(1, min(10, per_day, limit))
        self.limit_var.set(str(limit))
        dry = bool(self.dry_var.get())
        title = (
            f"运行 · {PLATFORM_LABEL[plat]} · {cat_label} · 上限 {limit}"
            + (" · 干跑预览，不发布" if dry else " · 正式发布")
        )
        ev = self.stop_event
        self._start_task(title, lambda emit: task_run(plat, cat, limit, dry, ev, emit))

    def _on_stop(self):
        if self.busy:
            self.stop_event.set()
            self._set_pill("● 正在停止", "#78350f", "#fcd34d")
            self.queue.put("已请求停止：正在安全中断等待并退出当前任务…\n")
            self.status_var.set("正在停止…")
        else:
            self._append_log("当前没有运行中的任务。\n")

    def _on_status(self):
        self._start_task("今日状态", task_status)

    def _on_selfcheck(self):
        self._start_task("环境自检", task_selfcheck)

    def _on_block_dialog(self):
        dlg = tk.Toplevel(self.root)
        dlg.title("加入跳过名单（已提交或不想做的作品）")
        dlg.geometry("560x360")
        dlg.configure(bg=C_CARD)
        dlg.transient(self.root)
        dlg.grab_set()

        wrap = tk.Frame(dlg, bg=C_CARD, padx=16, pady=14)
        wrap.pack(fill="both", expand=True)

        top = tk.Frame(wrap, bg=C_CARD)
        top.pack(fill="x", pady=(0, 8))
        tk.Label(top, text="平台：", bg=C_CARD, fg=C_TEXT, font=("Microsoft YaHei UI", 10)).pack(
            side="left"
        )
        plat_var = tk.StringVar(value="bilibili")
        ttk.Radiobutton(top, text="B站", value="bilibili", variable=plat_var).pack(
            side="left", padx=(4, 12)
        )
        ttk.Radiobutton(top, text="知乎", value="zhihu", variable=plat_var).pack(side="left")

        tk.Label(
            wrap,
            text="每行粘贴一个作品链接（支持 B站 BV 链接 / 知乎回答或专栏链接）：",
            bg=C_CARD,
            fg=C_TEXT_MUTED,
            font=("Microsoft YaHei UI", 9),
        ).pack(anchor="w", pady=(0, 6))

        txt = tk.Text(
            wrap,
            height=10,
            bg="#f8fafc",
            fg=C_TEXT,
            relief="solid",
            bd=1,
            font=("Microsoft YaHei UI", 9),
            padx=8,
            pady=6,
        )
        txt.pack(fill="both", expand=True, pady=(0, 10))

        btns = tk.Frame(wrap, bg=C_CARD)
        btns.pack(fill="x")

        def submit():
            plat = plat_var.get()
            raw_lines = [
                ln.strip()
                for ln in txt.get("1.0", "end").splitlines()
                if ln.strip() and not ln.strip().startswith("#")
            ]
            if not raw_lines:
                messagebox.showinfo("提示", "请先粘贴至少一个作品链接。", parent=dlg)
                return
            cfg = load_config()
            prepare_dirs(cfg)
            store = Store.from_config(cfg)
            added, existed, invalid = 0, 0, 0
            try:
                for u in raw_lines:
                    wid = extract_work_id(plat, u)
                    if not wid:
                        invalid += 1
                        continue
                    if store.block_work(plat, wid, u):
                        added += 1
                    else:
                        existed += 1
            finally:
                store.close()
            self._emit(
                f"[跳过名单] {PLATFORM_LABEL[plat]} 新增 {added} 条，已存在 {existed} 条，无法识别 {invalid} 条\n"
            )
            messagebox.showinfo(
                "完成",
                f"新增跳过 {added} 条\n已在名单 {existed} 条\n无法识别 {invalid} 条",
                parent=dlg,
            )
            dlg.destroy()

        ttk.Button(btns, text="取消", command=dlg.destroy).pack(side="right", padx=(8, 0))
        ttk.Button(btns, text="加入跳过名单", style="Accent.TButton", command=submit).pack(
            side="right"
        )

    def _on_clear_log(self):
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    def _open_path(self, path, is_file=False):
        p = Path(path)
        try:
            if not is_file:
                p.mkdir(parents=True, exist_ok=True)
            os.startfile(str(p))
        except Exception as e:
            self._append_log(f"打开失败: {p} ({e})\n")

    def _on_close(self):
        if self.busy:
            if not messagebox.askyesno("退出", "任务正在运行，确定停止并退出吗？"):
                return
            self.stop_event.set()
        self._closing = True
        self.root.destroy()


def cli_selfcheck():
    cfg = load_config()
    prepare_dirs(cfg)
    log_dir = Path(cfg["paths"]["log_dir"])
    buf = []

    def emit(s):
        buf.append(str(s))

    code = 0
    try:
        task_selfcheck(emit)
    except Exception:
        buf.append(traceback.format_exc())
        code = 1
    try:
        (log_dir / "selfcheck.log").write_text("".join(buf), encoding="utf-8")
    except Exception:
        pass
    return code


def main():
    if "--selfcheck" in sys.argv:
        sys.stdout = io.StringIO()
        sys.stderr = io.StringIO()
        raise SystemExit(cli_selfcheck())
    enable_dpi()
    q = queue.Queue()
    sys.stdout = QueueWriter(q)
    sys.stderr = sys.stdout
    root = tk.Tk()
    App(root, q)
    root.mainloop()


if __name__ == "__main__":
    main()
