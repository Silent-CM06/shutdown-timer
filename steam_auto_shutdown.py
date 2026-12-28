# -*- coding: utf-8 -*-
"""Steam 下载完成后自动关机（Windows / Python 3 + tkinter）

原理（全部读取 Steam 本地文件，不注入、不改 Steam）：
  1) 通过 Steam 的 steamapps\\downloading\\<appid> 目录与 state_<appid>_*.patch
     识别当前正在下载的 AppID；
  2) 轮询该 AppID 的 appmanifest_<appid>.acf：BytesDownloaded / BytesToDownload
     展示进度，StateFlags 含 4（Fully Installed）且下载字节数到位 → 判定完成；
  3) 同时增量读取 logs\\content_log.txt：出现
     "AppID <id> state changed : Fully Installed"（且不是 Update Required /
     Files Missing / Uninstalling 这类干扰行）→ 判定完成；
  4) 判定完成后调用 shutdown_timer 的 schedule_power() 安排关机/重启（可设延迟），
     倒计时期间可随时取消。

用法：双击 启动Steam下载完成关机.bat
依赖：shutdown_timer.py（同目录，复用其 DPI 感知与 shutdown 调用）。
"""
from __future__ import annotations

import glob
import os
import re
import sys
import time

import shutdown_timer as core  # 复用：DPI 感知、颜色常量、schedule_power/abort_power

import tkinter as tk
from tkinter import messagebox, ttk

APP_TITLE = "Steam 下载完成 → 关机"


# ---------------------------------------------------------------- Steam 定位
def find_steam_root() -> str | None:
    """定位 Steam 安装目录：注册表优先，其次常见路径。"""
    candidates: list[str] = []
    if sys.platform == "win32":
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
                candidates.append(str(winreg.QueryValueEx(key, "SteamPath")[0]))
        except OSError:
            pass
        try:
            import winreg

            for view in (winreg.KEY_WOW64_32KEY, 0):
                try:
                    with winreg.OpenKey(
                        winreg.HKEY_LOCAL_MACHINE,
                        r"SOFTWARE\Valve\Steam",
                        0,
                        winreg.KEY_READ | view,
                    ) as key:
                        candidates.append(str(winreg.QueryValueEx(key, "InstallPath")[0]))
                        break
                except OSError:
                    continue
        except OSError:
            pass
    candidates += [
        r"C:\Program Files (x86)\Steam",
        r"C:\Program Files\Steam",
        r"D:\Steam",
        r"E:\Steam",
    ]
    for cand in candidates:
        root = os.path.normpath(cand)
        if os.path.isdir(os.path.join(root, "steamapps")):
            return root
    return None


def find_steamapps_dirs(steam_root: str) -> list[str]:
    """返回主库 + libraryfolders.vdf 中登记的所有 steamapps 目录。"""
    dirs = [os.path.join(steam_root, "steamapps")]
    vdf = os.path.join(steam_root, "steamapps", "libraryfolders.vdf")
    try:
        with open(vdf, "r", encoding="utf-8", errors="ignore") as fh:
            text = fh.read()
    except OSError:
        text = ""
    seen = {os.path.normcase(d) for d in dirs}
    for m in re.finditer(r'"path"\s+"([^"]+)"', text):
        p = m.group(1).replace("\\\\", "\\")
        d = os.path.join(p, "steamapps")
        if os.path.isdir(d) and os.path.normcase(d) not in seen:
            seen.add(os.path.normcase(d))
            dirs.append(d)
    return dirs


# ---------------------------------------------------------------- 数据读取
def read_manifest(path: str) -> dict | None:
    """解析 appmanifest_<appid>.acf 中关心的字段。"""
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as fh:
            text = fh.read()
    except OSError:
        return None

    def num(key: str) -> int:
        m = re.search(r'"%s"\s+"(-?\d+)"' % key, text)
        return int(m.group(1)) if m else 0

    def string(key: str) -> str:
        m = re.search(r'"%s"\s+"([^"]*)"' % key, text)
        return m.group(1) if m else ""

    return {
        "appid": num("appid"),
        "name": string("name"),
        "stateflags": num("StateFlags"),
        "downloaded": num("BytesDownloaded"),
        "total": num("BytesToDownload"),
        "staged": num("BytesStaged"),
        "to_stage": num("BytesToStage"),
        "scheduled": num("ScheduledAutoUpdate"),
    }


def find_manifest(steamapps_dirs: list[str], appid: int) -> str | None:
    for sa in steamapps_dirs:
        path = os.path.join(sa, "appmanifest_%d.acf" % appid)
        if os.path.isfile(path):
            return path
    return None


def scan_downloads(steamapps_dirs: list[str]) -> list[dict]:
    """扫描所有库的 downloading 目录，返回正在下载的候选任务（按总量降序）。"""
    found: set[int] = set()
    for sa in steamapps_dirs:
        dl = os.path.join(sa, "downloading")
        try:
            names = os.listdir(dl)
        except OSError:
            continue
        for nm in names:
            if re.match(r"^\d+$", nm) and os.path.isdir(os.path.join(dl, nm)):
                found.add(int(nm))
            m = re.match(r"^state_(\d+)_\d+\.patch$", nm)
            if m:
                found.add(int(m.group(1)))

    result: list[dict] = []
    for appid in found:
        mf = find_manifest(steamapps_dirs, appid)
        info = read_manifest(mf) if mf else None
        if info is None:
            info = {
                "appid": appid,
                "name": "",
                "stateflags": 0,
                "downloaded": 0,
                "total": 0,
                "staged": 0,
                "to_stage": 0,
            }
        info["appid"] = appid
        info["manifest"] = mf or ""
        result.append(info)
    result.sort(key=lambda x: x.get("total", 0), reverse=True)
    return result


def is_complete(info: dict | None) -> bool:
    """StateFlags 含 4（FullyInstalled）且下载字节到位 → 完成。"""
    if not info:
        return False
    return bool(info["stateflags"] & 4) and info["total"] > 0 and info["downloaded"] >= info["total"]


# ---------------------------------------------------------------- 待更新/排队检测
# StateFlags 位定义（Steam EAppState）
ST_UPDATE_REQUIRED = 2      # UpdateRequired  已被标记需要更新
ST_FULLY_INSTALLED = 4      # FullyInstalled  已完整安装
ST_UPDATE_QUEUED = 8        # UpdateQueued    已进入更新队列
ST_UPDATE_OPTIONAL = 16     # UpdateOptional
ST_UPDATE_RUNNING = 256     # UpdateRunning   更新进行中
ST_UPDATE_PAUSED = 512      # UpdatePaused    更新已暂停
ST_UPDATE_STARTED = 1024    # UpdateStarted   更新已启动
ST_PENDING_MASK = (ST_UPDATE_REQUIRED | ST_UPDATE_QUEUED | ST_UPDATE_RUNNING
                   | ST_UPDATE_PAUSED | ST_UPDATE_STARTED)


def scan_pending(steamapps_dirs: list[str]) -> list[dict]:
    """扫描所有库的 appmanifest，返回被 Steam 标记为待更新/排队/更新中的任务。"""
    out: list[dict] = []
    seen: set[int] = set()
    for sa in steamapps_dirs:
        for path in glob.glob(os.path.join(sa, "appmanifest_*.acf")):
            m = re.search(r"appmanifest_(\d+)\.acf$", path)
            if not m:
                continue
            appid = int(m.group(1))
            if appid in seen:
                continue
            info = read_manifest(path)
            if not info:
                continue
            seen.add(appid)
            info["appid"] = info.get("appid") or appid
            if info.get("stateflags", 0) & ST_PENDING_MASK:
                out.append(info)
    out.sort(key=lambda x: x.get("total", 0), reverse=True)
    return out


def has_active_download_dirs(steamapps_dirs: list[str]) -> bool:
    """downloading 目录下是否还有 <appid> 目录或 state_<appid>_*.patch 文件。"""
    for sa in steamapps_dirs:
        dl = os.path.join(sa, "downloading")
        try:
            for nm in os.listdir(dl):
                if re.match(r"^\d+$", nm) and os.path.isdir(os.path.join(dl, nm)):
                    return True
                if re.match(r"^state_\d+_\d+\.patch$", nm):
                    return True
        except OSError:
            continue
    return False


# ---------------------------------------------------------------- 日志监听
class ContentLogWatcher:
    """增量跟踪 content_log.txt，捕捉 “AppID <id> state changed : Fully Installed”。"""

    def __init__(self, path: str):
        self.path = path
        self.offset = 0
        self.buf = ""
        try:
            self.offset = os.path.getsize(self.path)
        except OSError:
            pass

    def poll(self, appid: int) -> bool:
        try:
            size = os.path.getsize(self.path)
        except OSError:
            return False
        if size < self.offset:  # 文件被轮转/截断
            self.offset = 0
            self.buf = ""
        if size == self.offset:
            return False
        try:
            with open(self.path, "rb") as fh:
                fh.seek(self.offset)
                chunk = fh.read()
                self.offset = fh.tell()
        except OSError:
            return False

        text = self.buf + chunk.decode("utf-8", "ignore")
        lines = text.split("\n")
        self.buf = lines.pop()  # 末尾可能是不完整行，留到下次
        for line in lines:
            m = re.search(r"AppID (\d+) state changed : (.*)$", line)
            if not m or int(m.group(1)) != appid:
                continue
            states = m.group(2)
            if (
                "Fully Installed" in states
                and "Update Required" not in states
                and "Files Missing" not in states
                and "Uninstalling" not in states
            ):
                return True
        return False


# ---------------------------------------------------------------- 展示辅助
def fmt_gb(n: int) -> str:
    return "%.1f GB" % (n / 1e9)


def state_label(p: dict) -> str:
    """把 StateFlags 翻译成中文状态文案。"""
    flags = p.get("stateflags", 0)
    if flags & (ST_UPDATE_RUNNING | ST_UPDATE_STARTED):
        if p.get("total", 0) > 0:
            return "更新中 %s/%s" % (fmt_gb(p.get("downloaded", 0)), fmt_gb(p["total"]))
        return "更新中"
    if flags & ST_UPDATE_PAUSED:
        return "已暂停"
    if flags & ST_UPDATE_QUEUED:
        return "排队中"
    if flags & ST_UPDATE_REQUIRED:
        return "待更新"
    return "状态 %d" % flags


# ---------------------------------------------------------------- GUI
class SteamShutdownApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title(APP_TITLE)
        self._scale = core._dpi_scale()
        try:
            self.tk.call("tk", "scaling", 96.0 / 72.0 * self._scale)
        except tk.TclError:
            pass
        self.configure(bg=core.BG)

        self._steam_root: str | None = None
        self._libs: list[str] = []
        self._monitoring = False
        self._target_id: int | None = None
        self._deadline: float | None = None
        self._logw: ContentLogWatcher | None = None
        self._tick_n = 0
        self._done = False
        self._phase = "target"
        self._last_queue_text = ""
        self._stopped = False
        self._tick_job = None

        self._build_ui()
        self._discover()
        self._show_idle_preview()
        # 窗口尺寸按内容自适应（缩放跟随 DPI）
        self.update_idletasks()
        w = max(int(520 * self._scale), self.winfo_reqwidth())
        h = self.winfo_reqheight() + int(8 * self._scale)
        self.geometry("%dx%d" % (w, h))
        self.minsize(int(480 * self._scale), h)
        self._tick_job = self.after(500, self._tick)

    # ---------------- 发现 Steam
    def _discover(self) -> None:
        self._steam_root = find_steam_root()
        self._libs = find_steamapps_dirs(self._steam_root) if self._steam_root else []

    # ---------------- 界面
    def _build_ui(self) -> None:
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("TFrame", background=core.BG)
        style.configure("TLabel", background=core.BG, font=("Microsoft YaHei UI", 10))
        style.configure("Card.TLabel", background=core.CARD, font=("Microsoft YaHei UI", 10))
        style.configure("Task.TLabel", background=core.CARD, font=("Microsoft YaHei UI", 11, "bold"))
        style.configure("Hint.TLabel", background=core.BG, font=("Microsoft YaHei UI", 9), foreground=core.MUTED)
        style.configure("Status.TLabel", font=("Microsoft YaHei UI", 10, "bold"))
        style.configure("TCheckbutton", background=core.BG, font=("Microsoft YaHei UI", 10))
        style.configure("TRadiobutton", background=core.BG, font=("Microsoft YaHei UI", 10))
        style.configure("Accent.TButton", font=("Microsoft YaHei UI", 10, "bold"),
                        background=core.ACCENT, foreground="#ffffff", borderwidth=0)
        style.map("Accent.TButton",
                  background=[("active", "#1f57c3"), ("pressed", "#1848a0"), ("disabled", "#9db4e8")])
        style.configure("Steam.Horizontal.TProgressbar",
                        troughcolor="#e5e7eb", background=core.ACCENT,
                        bordercolor="#e5e7eb", lightcolor=core.ACCENT, darkcolor=core.ACCENT)

        outer = ttk.Frame(self, padding=(18, 14, 18, 12))
        outer.pack(fill="both", expand=True)

        ttk.Label(outer, text="Steam 下载完成后关机", font=("Microsoft YaHei UI", 16, "bold"),
                  background=core.BG).pack(anchor="w")
        ttk.Label(outer, text="监控 Steam 当前下载任务，完成后自动关机或重启。\n监控期间请保持本窗口开着（可最小化）。",
                  style="Hint.TLabel", justify="left").pack(anchor="w", pady=(2, 10))

        # --- 下载任务卡片
        card = tk.Frame(outer, bg=core.CARD, highlightbackground="#e5e7eb", highlightthickness=1)
        card.pack(fill="x", pady=(0, 10))
        inner = tk.Frame(card, bg=core.CARD, padx=14, pady=10)
        inner.pack(fill="x")
        row = tk.Frame(inner, bg=core.CARD)
        row.pack(fill="x")
        tk.Label(row, text="下载任务：", bg=core.CARD, font=("Microsoft YaHei UI", 10)).pack(side="left")
        self.task_label = tk.Label(row, text="（未检测）", bg=core.CARD,
                                   font=("Microsoft YaHei UI", 11, "bold"), anchor="w")
        self.task_label.pack(side="left", fill="x", expand=True)
        self.progress = ttk.Progressbar(inner, maximum=100, mode="determinate",
                                        style="Steam.Horizontal.TProgressbar")
        self.progress.pack(fill="x", pady=(8, 4))
        self.progress_var = tk.StringVar(value="—")
        tk.Label(inner, textvariable=self.progress_var, bg=core.CARD,
                 font=("Microsoft YaHei UI", 9), fg=core.MUTED, anchor="w").pack(fill="x")

        # --- 选项
        opt = ttk.Frame(outer)
        opt.pack(fill="x", pady=(0, 8))
        ttk.Label(opt, text="完成后：").pack(side="left")
        self.action = tk.StringVar(value="shutdown")
        ttk.Radiobutton(opt, text="关机", variable=self.action, value="shutdown").pack(side="left", padx=(2, 10))
        ttk.Radiobutton(opt, text="重启", variable=self.action, value="restart").pack(side="left", padx=(0, 16))
        ttk.Label(opt, text="延迟").pack(side="left")
        self.delay_var = tk.StringVar(value="60")
        tk.Spinbox(opt, from_=0, to=1800, width=5, textvariable=self.delay_var,
                   font=("Consolas", 11), justify="center", relief="solid", bd=1).pack(side="left", padx=4)
        ttk.Label(opt, text="秒后执行").pack(side="left")

        self.queue_wait = tk.BooleanVar(value=True)
        ttk.Checkbutton(outer, text="若还有排队/待更新的任务，等它们全部完成后再关机",
                        variable=self.queue_wait).pack(anchor="w", pady=(0, 2))
        self.queue_var = tk.StringVar(value="")
        self.queue_label = ttk.Label(outer, textvariable=self.queue_var, style="Hint.TLabel", justify="left")
        self.queue_label.pack(anchor="w", pady=(0, 6))

        # --- 状态
        self.status_var = tk.StringVar(value="尚未开始监控")
        self.status_label = ttk.Label(outer, textvariable=self.status_var, style="Status.TLabel")
        self.status_label.pack(anchor="w", pady=(2, 2))
        self.detail_var = tk.StringVar(value="点击「开始监控」后等待下载完成；下载完成后自动定时关机。")
        self.detail_label = ttk.Label(outer, textvariable=self.detail_var, style="Hint.TLabel",
                                      justify="left")
        self.detail_label.pack(anchor="w", fill="x", pady=(0, 10))

        # --- 按钮
        btns = ttk.Frame(outer)
        btns.pack(fill="x")
        ttk.Button(btns, text="开始监控", style="Accent.TButton", command=self.on_start).pack(side="left", ipadx=16, ipady=4)
        ttk.Button(btns, text="停止监控", command=self.on_stop).pack(side="left", padx=8, ipadx=10, ipady=4)
        ttk.Button(btns, text="取消关机", command=self.on_cancel).pack(side="left", ipadx=10, ipady=4)

    # ---------------- 状态展示
    def _show_idle_preview(self) -> None:
        if not self._steam_root:
            self.task_label.configure(text="未找到 Steam 安装目录")
            self.progress_var.set("请确认 Steam 已安装（注册表或默认路径）")
            return
        if not self._libs:
            self.task_label.configure(text="未找到 steamapps 目录")
            return
        self._refresh_idle()

    def _refresh_idle(self) -> None:
        """未开启监控时也持续刷新任务卡片与队列（仅展示，不触发任何动作）。"""
        self._refresh_queue_text()
        cands = scan_downloads(self._libs)
        pending = None
        if cands:
            self._display(cands[0])
        else:
            pending = scan_pending(self._libs)
            if pending:
                self._display(pending[0])
            else:
                self.task_label.configure(text="当前没有 Steam 下载任务")
                self.progress.configure(value=0)
                self.progress_var.set("Steam 开始下载后这里会自动显示进度")

        if self._monitoring or self._deadline is not None or self._done:
            return
        if self._stopped:
            self.status_var.set("已停止监控")
            self.detail_var.set("仅实时显示任务与队列，不会自动关机；点击「开始监控」可重新启用。")
        elif cands:
            self.status_var.set("未开始监控 · 已检测到下载任务")
            self.detail_var.set("点击「开始监控」即可在下载完成后自动关机。")
        elif pending:
            self.status_var.set("未开始监控 · 已检测到待更新任务")
            self.detail_var.set("Steam 还没开始下载；点击「开始监控」后会等待它开始并完成。")
        else:
            self.status_var.set("未开始监控")
            self.detail_var.set("当前没有 Steam 下载任务；Steam 开始下载后这里会自动显示。")

    def _display(self, info: dict) -> None:
        name = info.get("name") or ("AppID %d" % info["appid"])
        self.task_label.configure(text="%s（AppID %d）" % (name, info["appid"]))
        total, done = info.get("total", 0), info.get("downloaded", 0)
        if total > 0:
            pct = min(100.0, done / total * 100)
            self.progress.configure(value=pct)
            self.progress_var.set("%s / %s · %.1f%%" % (fmt_gb(done), fmt_gb(total), pct))
        else:
            self.progress.configure(value=0)
            self.progress_var.set("—")

    def _refresh_queue_text(self) -> None:
        pending = scan_pending(self._libs) if self._libs else []
        if pending:
            lines = ["更新队列（%d 个，Steam 未公开先后顺序）：" % len(pending)]
            for p in pending:
                nm = p.get("name") or ("AppID %d" % p["appid"])
                lines.append("· %s — %s" % (nm, state_label(p)))
            text = "\n".join(lines)
        else:
            text = "更新队列：无"
        if text != self._last_queue_text:
            self._last_queue_text = text
            self.queue_var.set(text)
            self.after_idle(self._autosize)

    def _autosize(self) -> None:
        """队列行数变化时按内容调整窗口高度。"""
        try:
            self.update_idletasks()
            w = max(int(520 * self._scale), self.winfo_reqwidth())
            h = self.winfo_reqheight() + int(8 * self._scale)
            if (self.winfo_width(), self.winfo_height()) != (w, h):
                self.geometry("%dx%d" % (w, h))
        except tk.TclError:
            pass

    # ---------------- 交互
    def on_start(self) -> None:
        if self._deadline is not None and self._deadline > time.time():
            messagebox.showinfo("已有计划中的关机", "已安排定时关机/重启，请先点击「取消关机」撤销，再重新开始监控。")
            return
        self._discover()
        if not self._steam_root or not self._libs:
            messagebox.showerror("未找到 Steam", "无法定位 Steam 安装目录或 steamapps，请确认 Steam 已正确安装。")
            return
        self._monitoring = True
        self._done = False
        self._stopped = False
        self._phase = "target"
        self._target_id = None
        self._phase = "target"
        self._deadline = None
        log_path = os.path.join(self._steam_root, "logs", "content_log.txt")
        self._logw = ContentLogWatcher(log_path) if os.path.isfile(log_path) else None
        self.status_var.set("监控中…")
        self.detail_var.set("每 1 秒检查一次下载状态。")
        self._poll_once()

    def on_stop(self) -> None:
        self._monitoring = False
        self._stopped = True
        self._phase = "target"
        self.status_var.set("已停止监控")
        self.detail_var.set("不会再自动执行关机（已计划倒计时中的除外，请点「取消关机」撤销）。")

    def on_cancel(self) -> None:
        core.abort_power()
        if self._deadline is not None or self._done:
            self._deadline = None
            self._done = False
            self._phase = "target"
            self.status_var.set("已取消定时的关机")
            self.detail_var.set("已撤销之前安排的关机/重启；如需继续等待请重新点击「开始监控」。")
        else:
            self.status_var.set("当前没有计划中的关机")
            self.detail_var.set("尚未触发过自动关机。")

    # ---------------- 轮询
    def _poll_once(self) -> None:
        if not self._monitoring:
            return
        self._refresh_queue_text()

        if self._phase == "queue":
            self._poll_queue()
            return

        if self._target_id is None:
            cands = scan_downloads(self._libs)
            if cands:
                self._target_id = cands[0]["appid"]
            else:
                pending = scan_pending(self._libs)
                if pending:
                    self._target_id = pending[0]["appid"]
                else:
                    self.status_var.set("监控中 · 等待下载任务")
                    self.detail_var.set("未检测到正在下载的 Steam 任务；Steam 开始下载后会自动锁定该任务。")
                    return

        mf = find_manifest(self._libs, self._target_id)
        info = read_manifest(mf) if mf else None

        log_done = False
        if self._logw is not None:
            log_done = self._logw.poll(self._target_id)

        if info is not None:
            info["appid"] = self._target_id
            self._display(info)
        else:
            self.task_label.configure(text="AppID %d（等待 manifest 生成…）" % self._target_id)

        if is_complete(info) or log_done:
            self._on_target_complete(info)
            return

        # 未完成：区分下载中 / 暂停 / 等待
        if info is None:
            self.status_var.set("监控中 · 等待下载数据")
        elif info["stateflags"] & (ST_UPDATE_RUNNING | ST_UPDATE_STARTED):
            self.status_var.set("监控中 · 等待下载完成")
        elif info["stateflags"] & ST_UPDATE_PAUSED:
            self.status_var.set("监控中 · 下载已暂停，等待恢复")
        else:
            self.status_var.set("监控中 · 等待下载完成")

    def _on_target_complete(self, info: dict | None) -> None:
        """当前任务完成：若开启队列等待且还有别的待更新任务，进入队列阶段继续等。"""
        if self.queue_wait.get():
            pending = [p for p in scan_pending(self._libs) if p["appid"] != self._target_id]
            if pending or has_active_download_dirs(self._libs):
                self._phase = "queue"
                self.status_var.set("当前下载已完成 · 等待队列中剩余的更新…")
                self.detail_var.set("队列中的更新全部完成后才会执行关机/重启。")
                return
        self._on_complete(info)

    def _poll_queue(self) -> None:
        pending = [p for p in scan_pending(self._libs) if p["appid"] != self._target_id]
        if not pending and not has_active_download_dirs(self._libs):
            self._phase = "target"
            self._on_complete(None)
            return

        active = None
        for p in pending:
            if p["stateflags"] & (ST_UPDATE_RUNNING | ST_UPDATE_STARTED):
                active = p
                break
        if active is None and pending:
            active = pending[0]
        if active is not None:
            self._display(active)

        names = [p.get("name") or ("AppID %d" % p["appid"]) for p in pending]
        self.status_var.set("当前下载已完成 · 队列中还有 %d 个待更新" % len(pending))
        if names:
            short = "、".join(names[:4]) + (" 等" if len(names) > 4 else "")
            self.detail_var.set("待更新：" + short)
        else:
            self.detail_var.set("等待下载目录清理完成…")

    def _on_complete(self, info: dict | None) -> None:
        self._monitoring = False
        self._done = True
        try:
            delay = int(str(self.delay_var.get()).strip())
        except ValueError:
            delay = 60
        delay = max(0, min(1800, delay))
        action = self.action.get()
        ok, out = core.schedule_power(action, delay, force=False)
        if not ok:
            self.status_var.set("下载已完成，但安排关机失败")
            self.detail_var.set(out or "系统拒绝了关机指令。")
            messagebox.showerror("安排关机失败", out or "系统拒绝了关机指令。")
            return
        self._deadline = time.time() + delay
        verb = "关机" if action == "shutdown" else "重启"
        self.status_var.set("下载完成 → 已计划 %d 秒后%s" % (delay, verb))
        if info is None:
            self.detail_var.set("全部下载与更新已完成。倒计时期间可点击「取消关机」撤销。")
        else:
            name = info.get("name") or ("AppID %s" % self._target_id)
            self.detail_var.set("%s 已下载完成。倒计时期间可点击「取消关机」撤销。" % name)

    def _wrap_detail(self) -> None:
        try:
            w = max(200, self.winfo_width() - int(40 * self._scale))
            self.detail_label.configure(wraplength=w)
            self.queue_label.configure(wraplength=w)
        except tk.TclError:
            pass

    def _tick(self) -> None:
        self._wrap_detail()
        self._tick_n += 1
        if self._tick_n % 2 == 0:  # 约每 1 秒刷新一次
            try:
                if self._monitoring:
                    self._poll_once()
                else:
                    self._refresh_idle()
            except Exception:
                pass
        if self._deadline is not None:
            remain = self._deadline - time.time()
            if remain > 0:
                m, s = divmod(int(remain), 60)
                self.detail_var.set("倒计时 %02d:%02d · 可点击「取消关机」撤销" % (m, s))
            else:
                self.detail_var.set("已到时间，系统正在执行关机/重启。")
                self._deadline = None
        self._tick_job = self.after(500, self._tick)

    def destroy(self) -> None:
        try:
            if self._tick_job is not None:
                self.after_cancel(self._tick_job)
                self._tick_job = None
        except Exception:
            pass
        super().destroy()


if __name__ == "__main__":
    SteamShutdownApp().mainloop()
