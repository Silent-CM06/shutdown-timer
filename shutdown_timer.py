# -*- coding: utf-8 -*-
"""定时关机小工具（Windows / Python 3 + tkinter）

两个页签：
  1) 定时关机：按时刻（跨午夜顺延次日）或按倒计时，关机/重启，可取消
  2) Steam 下载完成：监控 Steam 当前下载/更新任务与更新队列，完成后自动关机或重启

命令行模式（仅定时关机）：python shutdown_timer.py 22:30 | --in 90 | --cancel
依赖：仅标准库 + 系统自带 shutdown.exe。
"""
from __future__ import annotations

import glob
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta

# 在导入 tkinter 之前声明 DPI 感知，避免高分屏下窗口被系统拉伸而发虚
if sys.platform == "win32":
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # PROCESS_SYSTEM_DPI_AWARE
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass

import tkinter as tk
from tkinter import messagebox, ttk

APP_TITLE = "定时关机 · 小工具"
STATE_FILE = os.path.join(os.path.expanduser("~"), ".shutdown_timer_state.json")
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
BG = "#f5f6f8"
CARD = "#ffffff"
ACCENT = "#2f6fed"
MUTED = "#6b7280"
OK_COLOR = "#1a7f37"
WARN_COLOR = "#b45309"


# ---------------------------------------------------------------- 系统调用
def _run_shutdown(args: list[str]) -> tuple[bool, str]:
    """调用 shutdown.exe，返回 (是否成功, 输出文本)。"""
    try:
        proc = subprocess.run(
            ["shutdown", *args],
            capture_output=True,
            text=True,
            creationflags=CREATE_NO_WINDOW,
        )
    except FileNotFoundError:
        return False, "未找到系统命令 shutdown.exe"
    except OSError as exc:
        return False, f"调用失败：{exc}"
    out = (proc.stdout or "").strip() or (proc.stderr or "").strip()
    return proc.returncode == 0, out


def schedule_power(action: str, seconds: int, force: bool = False) -> tuple[bool, str]:
    """action: 'shutdown' | 'restart' | 'logoff'"""
    seconds = max(0, int(seconds))
    flag = {"shutdown": "/s", "restart": "/r", "logoff": "/l"}[action]
    if action == "logoff":
        # 注销不支持 /t 延时，作为即时操作提供
        return _run_shutdown(["/l"])
    args = [flag, "/t", str(seconds), "/c", "Scheduled by Shutdown Timer"]
    if force:
        args.append("/f")
    return _run_shutdown(args)


def abort_power() -> tuple[bool, str]:
    return _run_shutdown(["/a"])


# ---------------------------------------------------------------- 状态持久化
def save_state(deadline: float, action: str, force: bool) -> None:
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as fh:
            json.dump({"deadline": deadline, "action": action, "force": force}, fh)
    except OSError:
        pass


def load_state() -> dict | None:
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict) and data.get("deadline", 0) > time.time():
            return data
    except (OSError, ValueError):
        pass
    return None


def clear_state() -> None:
    try:
        os.remove(STATE_FILE)
    except OSError:
        pass


class PlanStore:
    """两个页签共享的「当前已排定的关机/重启计划」。

    任一页签设定或取消时调用 set()/clear()，通过回调通知另一页签刷新界面。
    """

    def __init__(self) -> None:
        saved = load_state()
        self.deadline: float | None = saved["deadline"] if saved else None
        self.action: str = saved["action"] if saved else "shutdown"
        self.force: bool = bool(saved.get("force")) if saved else False
        self.source: str | None = "timer" if saved else None  # 'timer' | 'steam'
        self._listeners: list = []

    def add_listener(self, fn) -> None:
        self._listeners.append(fn)

    def _notify(self) -> None:
        for fn in list(self._listeners):
            try:
                fn()
            except Exception:
                pass

    def set(self, deadline: float, action: str, force: bool, source: str) -> None:
        self.deadline = deadline
        self.action = action
        self.force = force
        self.source = source
        save_state(deadline, action, force)
        self._notify()

    def clear(self) -> None:
        self.deadline = None
        self.action = "shutdown"
        self.force = False
        self.source = None
        clear_state()
        self._notify()


# ---------------------------------------------------------------- 计算辅助
def next_occurrence(hour: int, minute: int) -> float:
    """返回下一个 hour:minute 的时间戳；若今天已过则取明天。"""
    now = datetime.now()
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return target.timestamp()


def _dpi_scale() -> float:
    """返回系统缩放比例（96 DPI 为 1.0）；用于按比例调整窗口像素尺寸。"""
    if sys.platform != "win32":
        return 1.0
    try:
        import ctypes
        dpi = ctypes.windll.user32.GetDpiForSystem()
        return max(1.0, dpi / 96.0)
    except Exception:
        return 1.0


def fmt_remaining(seconds: float) -> str:
    seconds = max(0, int(seconds))
    d, rem = divmod(seconds, 86400)
    h, rem = divmod(rem, 3600)
    m, s = divmod(rem, 60)
    if d:
        return f"{d} 天 {h:02d}:{m:02d}:{s:02d}"
    return f"{h:02d}:{m:02d}:{s:02d}"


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


# ---------------------------------------------------------------- 界面
class SchedulePanel(ttk.Frame):
    """「定时关机」页签。"""

    def __init__(self, master, plan: PlanStore) -> None:
        super().__init__(master, padding=(18, 14, 18, 12))
        self._scale = _dpi_scale()
        self._plan = plan
        self._tick_job: str | None = None
        self._build_ui()
        self._refresh_status()
        self._tick()

    # ---------------- 界面
    def _build_ui(self) -> None:
        outer = ttk.Frame(self)
        outer.pack(fill="both", expand=True)

        ttk.Label(outer, text="定时关机", style="Title.TLabel").pack(anchor="w")
        ttk.Label(outer, text="到点自动关机或重启；设定后关掉本窗口不影响计划执行。",
                  style="Hint.TLabel", wraplength=int(468 * self._scale), justify="left").pack(anchor="w", pady=(2, 10))

        # --- 模式选择
        self.mode = tk.StringVar(value="clock")
        mode_row = ttk.Frame(outer)
        mode_row.pack(anchor="w", pady=(0, 6))
        ttk.Radiobutton(mode_row, text="按时刻", variable=self.mode, value="clock",
                        command=self._switch_mode).pack(side="left", padx=(0, 16))
        ttk.Radiobutton(mode_row, text="按倒计时", variable=self.mode, value="countdown",
                        command=self._switch_mode).pack(side="left")

        # --- 输入卡片
        card = tk.Frame(outer, bg=CARD, highlightbackground="#e5e7eb", highlightthickness=1)
        card.pack(fill="x", pady=(0, 10))

        self.clock_frame = tk.Frame(card, bg=CARD, padx=14, pady=12)
        ttk.Label(self.clock_frame, text="关机时刻（24 小时制）", style="Card.TLabel").pack(anchor="w")
        row = tk.Frame(self.clock_frame, bg=CARD)
        row.pack(anchor="w", pady=(6, 4))
        self.hour_var = tk.StringVar(value="23")
        self.minute_var = tk.StringVar(value="00")
        sp_h = tk.Spinbox(row, from_=0, to=23, width=4, textvariable=self.hour_var,
                          font=("Consolas", 16), justify="center", format="%02.0f",
                          wrap=True, relief="solid", bd=1)
        sp_h.pack(side="left")
        tk.Label(row, text=":", bg=CARD, font=("Consolas", 16, "bold")).pack(side="left", padx=4)
        sp_m = tk.Spinbox(row, from_=0, to=59, width=4, textvariable=self.minute_var,
                          font=("Consolas", 16), justify="center", format="%02.0f",
                          wrap=True, relief="solid", bd=1)
        sp_m.pack(side="left")
        ttk.Label(self.clock_frame, text="若该时刻今天已过，自动顺延到明天", style="Card.TLabel",
                  foreground=MUTED).pack(anchor="w", pady=(2, 0))
        quick = tk.Frame(self.clock_frame, bg=CARD)
        quick.pack(anchor="w", pady=(6, 0))
        for label, hh, mm in (("22:00", 22, 0), ("23:00", 23, 0), ("00:00", 0, 0), ("01:00", 1, 0)):
            ttk.Button(quick, text=label, width=6,
                       command=lambda a=hh, b=mm: (self.hour_var.set(f"{a:02d}"),
                                                   self.minute_var.set(f"{b:02d}"))).pack(side="left", padx=(0, 6))

        self.cd_frame = tk.Frame(card, bg=CARD, padx=14, pady=12)
        ttk.Label(self.cd_frame, text="多少时间之后", style="Card.TLabel").pack(anchor="w")
        row2 = tk.Frame(self.cd_frame, bg=CARD)
        row2.pack(anchor="w", pady=(6, 4))
        self.cd_h = tk.StringVar(value="1")
        self.cd_m = tk.StringVar(value="0")
        tk.Spinbox(row2, from_=0, to=72, width=4, textvariable=self.cd_h,
                   font=("Consolas", 16), justify="center", format="%02.0f", wrap=True,
                   relief="solid", bd=1).pack(side="left")
        ttk.Label(row2, text=" 小时 ", style="Card.TLabel").pack(side="left")
        tk.Spinbox(row2, from_=0, to=59, width=4, textvariable=self.cd_m,
                   font=("Consolas", 16), justify="center", format="%02.0f", wrap=True,
                   relief="solid", bd=1).pack(side="left")
        ttk.Label(row2, text=" 分钟", style="Card.TLabel").pack(side="left")

        # --- 动作与选项
        opt = ttk.Frame(outer)
        opt.pack(fill="x", pady=(0, 8))
        ttk.Label(opt, text="动作：").pack(side="left")
        self.action = tk.StringVar(value="shutdown")
        ttk.Radiobutton(opt, text="关机", variable=self.action, value="shutdown").pack(side="left", padx=(4, 12))
        ttk.Radiobutton(opt, text="重启", variable=self.action, value="restart").pack(side="left", padx=(0, 16))
        self.force_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(outer, text="强制关闭未保存的程序（跳过应用阻止）",
                        variable=self.force_var).pack(anchor="w", pady=(0, 10))

        # --- 状态区
        self.status_label = ttk.Label(outer, text="尚未设定定时任务", style="Status.TLabel")
        self.status_label.pack(anchor="w", pady=(2, 2))
        self.detail_label = ttk.Label(outer, text="", style="Hint.TLabel")
        self.detail_label.pack(anchor="w", pady=(0, 10))

        # --- 按钮
        btns = ttk.Frame(outer)
        btns.pack(fill="x")
        ttk.Button(btns, text="开始定时", style="Accent.TButton",
                   command=self.on_start).pack(side="left", ipadx=18, ipady=4)
        ttk.Button(btns, text="取消定时", command=self.on_cancel).pack(side="left", padx=10, ipadx=12, ipady=4)
        ttk.Button(btns, text="关于", command=self.on_about).pack(side="right", ipadx=8, ipady=4)

        self._switch_mode()

    # ---------------- 交互逻辑
    def _switch_mode(self) -> None:
        if self.mode.get() == "clock":
            self.cd_frame.pack_forget()
            self.clock_frame.pack(fill="x")
        else:
            self.clock_frame.pack_forget()
            self.cd_frame.pack(fill="x")

    def _parse_int(self, var: tk.StringVar, lo: int, hi: int, name: str) -> int | None:
        try:
            val = int(str(var.get()).strip())
        except ValueError:
            messagebox.showwarning("输入有误", f"{name} 需要填数字。")
            return None
        if not (lo <= val <= hi):
            messagebox.showwarning("输入有误", f"{name} 需在 {lo}–{hi} 之间。")
            return None
        return val

    def _compute_deadline(self) -> float | None:
        if self.mode.get() == "clock":
            hh = self._parse_int(self.hour_var, 0, 23, "小时")
            mm = self._parse_int(self.minute_var, 0, 59, "分钟")
            if hh is None or mm is None:
                return None
            return next_occurrence(hh, mm)

        hh = self._parse_int(self.cd_h, 0, 72, "小时")
        mm = self._parse_int(self.cd_m, 0, 59, "分钟")
        if hh is None or mm is None:
            return None
        total = hh * 3600 + mm * 60
        if total <= 0:
            messagebox.showwarning("输入有误", "倒计时不能为 0。")
            return None
        return time.time() + total

    def on_start(self) -> None:
        deadline = self._compute_deadline()
        if deadline is None:
            return
        seconds = int(round(deadline - time.time()))
        action = self.action.get()
        force = self.force_var.get()

        # 已存在计划时先取消，避免叠加
        if self._plan.deadline is not None:
            abort_power()
        ok, out = schedule_power(action, seconds, force)
        if not ok:
            messagebox.showerror("设定失败", out or "系统拒绝了该定时任务。")
            return

        self._plan.set(deadline, action, force, "timer")
        self._refresh_status()

    def on_cancel(self) -> None:
        if self._plan.deadline is None:
            # 也尝试取消外部设定的计划
            ok, out = abort_power()
            if ok:
                messagebox.showinfo("已取消", "已取消系统中存在的定时关机/重启任务。")
            else:
                messagebox.showinfo("无任务", "当前没有正在等待执行的定时关机任务。")
            return
        ok, out = abort_power()
        if ok:
            self._plan.clear()
            self._refresh_status()
            messagebox.showinfo("已取消", "定时任务已取消。")
        else:
            messagebox.showerror("取消失败", out or "无法取消，可能任务已执行或已被外部终止。")
            self._plan.clear()
            self._refresh_status()

    def on_about(self) -> None:
        messagebox.showinfo(
            "关于",
            APP_TITLE + "\n\n"
            "原理：调用 Windows 自带 shutdown.exe。\n"
            "按时刻 / 按倒计时两种模式，支持关机与重启。\n"
            "关闭窗口不会取消已排定的计划，请用「取消定时」按钮撤销。\n\n"
            "命令行模式：\n"
            "  shutdown_timer.py 22:30     # 22:30 关机\n"
            "  shutdown_timer.py 22:30 -r  # 22:30 重启\n"
            "  shutdown_timer.py --in 90   # 90 分钟后关机\n"
            "  shutdown_timer.py --cancel  # 取消计划",
        )

    # ---------------- 状态刷新
    def _refresh_status(self) -> None:
        deadline = self._plan.deadline
        if deadline is None or deadline <= time.time():
            if deadline is not None:
                self._plan.clear()  # 已到期，清掉共享计划（会通知另一页签）
            self.status_label.configure(text="尚未设定定时任务", foreground=MUTED)
            self.detail_label.configure(text="选择模式并设定时间后，点击「开始定时」。")
            return

        action_cn = {"shutdown": "关机", "restart": "重启"}[self._plan.action]
        target = datetime.fromtimestamp(deadline)
        remain = deadline - time.time()
        when = target.strftime("%m月%d日 %H:%M:%S")
        if target.date() != datetime.now().date() and remain < 86400:
            when = "明天 " + target.strftime("%H:%M:%S")
        self.status_label.configure(
            text=f"已排定：{when} {action_cn}", foreground=OK_COLOR)
        if self._plan.source == "steam":
            self.detail_label.configure(
                text=f"剩余 {fmt_remaining(remain)}　·　来自「Steam 下载完成」页签")
        else:
            self.detail_label.configure(
                text=f"剩余 {fmt_remaining(remain)}　·　关闭本窗口不会取消计划")

    def _on_plan_changed(self) -> None:
        self._refresh_status()

    def _tick(self) -> None:
        self._refresh_status()
        self._tick_job = self.after(500, self._tick)

    def stop_tick(self) -> None:
        try:
            if self._tick_job is not None:
                self.after_cancel(self._tick_job)
                self._tick_job = None
        except Exception:
            pass


class SteamPanel(ttk.Frame):
    """「Steam 下载完成」页签。"""

    def __init__(self, master, plan: PlanStore) -> None:
        super().__init__(master, padding=(18, 14, 18, 12))
        self._scale = _dpi_scale()
        self._plan = plan

        self._steam_root: str | None = None
        self._libs: list[str] = []
        self._monitoring = False
        self._target_id: int | None = None
        self._done_deadline: float | None = None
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
        self._tick_job = self.after(500, self._tick)

    # ---------------- 发现 Steam
    def _discover(self) -> None:
        self._steam_root = find_steam_root()
        self._libs = find_steamapps_dirs(self._steam_root) if self._steam_root else []

    # ---------------- 界面
    def _build_ui(self) -> None:
        outer = ttk.Frame(self)
        outer.pack(fill="both", expand=True)

        ttk.Label(outer, text="Steam 下载完成后关机", font=("Microsoft YaHei UI", 16, "bold"),
                  background=BG).pack(anchor="w")
        ttk.Label(outer, text="监控 Steam 当前下载任务，完成后自动关机或重启。\n监控期间请保持本窗口开着（可最小化）。",
                  style="Hint.TLabel", justify="left").pack(anchor="w", pady=(2, 10))

        # --- 下载任务卡片
        card = tk.Frame(outer, bg=CARD, highlightbackground="#e5e7eb", highlightthickness=1)
        card.pack(fill="x", pady=(0, 10))
        inner = tk.Frame(card, bg=CARD, padx=14, pady=10)
        inner.pack(fill="x")
        row = tk.Frame(inner, bg=CARD)
        row.pack(fill="x")
        tk.Label(row, text="下载任务：", bg=CARD, font=("Microsoft YaHei UI", 10)).pack(side="left")
        self.task_label = tk.Label(row, text="（未检测）", bg=CARD,
                                   font=("Microsoft YaHei UI", 11, "bold"), anchor="w")
        self.task_label.pack(side="left", fill="x", expand=True)
        self.progress = ttk.Progressbar(inner, maximum=100, mode="determinate",
                                        style="Steam.Horizontal.TProgressbar")
        self.progress.pack(fill="x", pady=(8, 4))
        self.progress_var = tk.StringVar(value="—")
        tk.Label(inner, textvariable=self.progress_var, bg=CARD,
                 font=("Microsoft YaHei UI", 9), fg=MUTED, anchor="w").pack(fill="x")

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

        if self._monitoring or self._done:
            return
        plan_deadline = self._plan.deadline
        if plan_deadline is not None and plan_deadline > time.time():
            act = "关机" if self._plan.action == "shutdown" else "重启"
            when = datetime.fromtimestamp(plan_deadline).strftime("%m月%d日 %H:%M:%S")
            src = "「Steam 下载完成」" if self._plan.source == "steam" else "「定时关机」页签"
            self.status_var.set("已排定：%s %s（来自%s）" % (when, act, src))
            self.detail_var.set("剩余 %s · 点「取消关机」可撤销"
                                % fmt_remaining(plan_deadline - time.time()))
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
        """队列行数变化时按内容调整窗口高度（交给主窗口统一处理）。"""
        top = self.winfo_toplevel()
        fn = getattr(top, "autosize", None)
        if fn is not None:
            fn()

    # ---------------- 交互
    def on_start(self) -> None:
        if self._plan.deadline is not None and self._plan.deadline > time.time():
            messagebox.showinfo("已有计划中的关机", "已安排定时关机/重启，请先点击「取消关机」撤销，再重新开始监控。")
            return
        self._discover()
        if not self._steam_root or not self._libs:
            messagebox.showerror("未找到 Steam", "无法定位 Steam 安装目录或 steamapps，请确认 Steam 已正确安装。")
            return
        self._monitoring = True
        self._done = False
        self._stopped = False
        self._done_deadline = None
        self._phase = "target"
        self._target_id = None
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
        abort_power()
        if self._plan.deadline is not None or self._done:
            self._done = False
            self._done_deadline = None
            self._phase = "target"
            self._plan.clear()  # 同步通知「定时关机」页签
            self.status_var.set("已取消定时的关机")
            self.detail_var.set("已撤销之前安排的关机/重启，另一个页签已同步；如需继续等待请重新点击「开始监控」。")
        else:
            self.status_var.set("当前没有计划中的关机")
            self.detail_var.set("尚未触发过自动关机。")

    def _on_plan_changed(self) -> None:
        """共享计划发生变化（另一页签设定或取消）时同步本页状态。"""
        if not self._done:
            return
        if self._plan.deadline is None:
            if self._done_deadline is not None and self._done_deadline <= time.time():
                return  # 到点执行，不是被取消
            self._done = False
            self._done_deadline = None
            self.status_var.set("已取消定时的关机")
            self.detail_var.set("另一个页签取消了已排定的关机/重启，本页状态已同步。")
        elif self._plan.source != "steam":
            self._done = False
            self._done_deadline = None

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
        try:
            delay = int(str(self.delay_var.get()).strip())
        except ValueError:
            delay = 60
        delay = max(0, min(1800, delay))
        action = self.action.get()
        if self._plan.deadline is not None:
            abort_power()  # 覆盖已有计划前先取消
        ok, out = schedule_power(action, delay, force=False)
        if not ok:
            self._done = False
            self.status_var.set("下载已完成，但安排关机失败")
            self.detail_var.set(out or "系统拒绝了关机指令。")
            messagebox.showerror("安排关机失败", out or "系统拒绝了关机指令。")
            return
        self._done = True
        self._done_deadline = time.time() + delay
        self._plan.set(self._done_deadline, action, False, "steam")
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
        if self._done and self._plan.deadline is not None:
            remain = self._plan.deadline - time.time()
            if remain > 0:
                m, s = divmod(int(remain), 60)
                self.detail_var.set("倒计时 %02d:%02d · 可点击「取消关机」撤销" % (m, s))
            else:
                self.detail_var.set("已到时间，系统正在执行关机/重启。")
        self._tick_job = self.after(500, self._tick)

    def stop_tick(self) -> None:
        try:
            if self._tick_job is not None:
                self.after_cancel(self._tick_job)
                self._tick_job = None
        except Exception:
            pass



# ---------------------------------------------------------------- 界面样式与主窗口
def _apply_styles(root) -> None:
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass
    style.configure("TFrame", background=BG)
    style.configure("Card.TFrame", background=CARD)
    style.configure("TLabel", background=BG, font=("Microsoft YaHei UI", 10))
    style.configure("Card.TLabel", background=CARD, font=("Microsoft YaHei UI", 10))
    style.configure("Task.TLabel", background=CARD, font=("Microsoft YaHei UI", 11, "bold"))
    style.configure("Title.TLabel", background=BG, font=("Microsoft YaHei UI", 16, "bold"))
    style.configure("Hint.TLabel", background=BG, font=("Microsoft YaHei UI", 9), foreground=MUTED)
    style.configure("Status.TLabel", font=("Microsoft YaHei UI", 10, "bold"))
    style.configure("TNotebook", background=BG, borderwidth=0)
    style.configure("TNotebook.Tab", font=("Microsoft YaHei UI", 10), padding=(14, 6))
    style.configure("TCheckbutton", background=BG, font=("Microsoft YaHei UI", 10))
    style.configure("TRadiobutton", background=BG, font=("Microsoft YaHei UI", 10))
    style.configure("Accent.TButton", font=("Microsoft YaHei UI", 10, "bold"),
                    background=ACCENT, foreground="#ffffff", borderwidth=0)
    style.map("Accent.TButton",
              background=[("active", "#1f57c3"), ("pressed", "#1848a0"), ("disabled", "#9db4e8")])
    style.configure("Steam.Horizontal.TProgressbar",
                    troughcolor="#e5e7eb", background=ACCENT,
                    bordercolor="#e5e7eb", lightcolor=ACCENT, darkcolor=ACCENT)


class MainApp(tk.Tk):
    """主窗口：两个页签 —— 定时关机 / Steam 下载完成。"""

    def __init__(self) -> None:
        super().__init__()
        self.title(APP_TITLE)
        self._scale = _dpi_scale()
        try:
            self.tk.call("tk", "scaling", 96.0 / 72.0 * self._scale)
        except tk.TclError:
            pass
        self.configure(bg=BG)
        _apply_styles(self)

        self.plan = PlanStore()
        self.notebook = ttk.Notebook(self)
        self.notebook.pack(fill="both", expand=True)
        self.schedule_panel = SchedulePanel(self.notebook, self.plan)
        self.steam_panel = SteamPanel(self.notebook, self.plan)
        self.plan.add_listener(self.schedule_panel._on_plan_changed)
        self.plan.add_listener(self.steam_panel._on_plan_changed)
        self.notebook.add(self.schedule_panel, text="  定时关机  ")
        self.notebook.add(self.steam_panel, text="  Steam 下载完成  ")
        self.notebook.bind("<<NotebookTabChanged>>", lambda _e: self.after_idle(self.autosize))

        self.update_idletasks()
        w = max(int(520 * self._scale), self.winfo_reqwidth())
        h = self.winfo_reqheight() + int(8 * self._scale)
        self.geometry("%dx%d" % (w, h))
        self.minsize(int(480 * self._scale), h)

    def autosize(self) -> None:
        try:
            self.update_idletasks()
            w = max(int(520 * self._scale), self.winfo_reqwidth())
            h = self.winfo_reqheight() + int(8 * self._scale)
            if (self.winfo_width(), self.winfo_height()) != (w, h):
                self.geometry("%dx%d" % (w, h))
        except tk.TclError:
            pass

    def destroy(self) -> None:
        for panel in (self.schedule_panel, self.steam_panel):
            try:
                panel.stop_tick()
            except Exception:
                pass
        super().destroy()


# ---------------------------------------------------------------- 命令行模式
def run_cli(argv: list[str]) -> int:
    args = [a for a in argv if a not in ("-h", "--help")]
    if any(a in ("-h", "--help") for a in argv) or not args:
        print(__doc__.strip())
        return 0

    force = "--force" in args or "-f" in args
    args = [a for a in args if a not in ("--force", "-f")]

    if "--cancel" in args or "-c" in args:
        ok, out = abort_power()
        print(("已取消。" if ok else "取消失败：") + ("" if ok else out))
        if ok:
            clear_state()
        return 0 if ok else 1

    action = "shutdown"
    for a in list(args):
        if a in ("-r", "--restart"):
            action = "restart"
            args.remove(a)

    if "--in" in args:
        idx = args.index("--in")
        if idx + 1 >= len(args):
            print("--in 后面需要分钟数", file=sys.stderr)
            return 2
        try:
            minutes = int(args[idx + 1])
        except ValueError:
            print("分钟数需要是整数", file=sys.stderr)
            return 2
        if minutes <= 0:
            print("分钟数必须大于 0", file=sys.stderr)
            return 2
        deadline = time.time() + minutes * 60
    else:
        raw = args[0]
        try:
            hh, mm = raw.split(":")
            hh, mm = int(hh), int(mm)
            assert 0 <= hh <= 23 and 0 <= mm <= 59
        except Exception:
            print("时间格式应为 HH:MM，例如 22:30", file=sys.stderr)
            return 2
        deadline = next_occurrence(hh, mm)

    seconds = int(round(deadline - time.time()))
    ok, out = schedule_power(action, seconds, force)
    if not ok:
        print("设定失败：" + out, file=sys.stderr)
        return 1
    save_state(deadline, action, force)
    target = datetime.fromtimestamp(deadline)
    print(f"已设定：{target:%Y-%m-%d %H:%M:%S} {'重启' if action == 'restart' else '关机'}（{seconds} 秒后）")
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 1:
        sys.exit(run_cli(sys.argv[1:]))
    else:
        MainApp().mainloop()
