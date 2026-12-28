# -*- coding: utf-8 -*-
"""定时关机小工具（Windows / Python 3 + tkinter）

功能：
  - 按时刻定时（如 23:30），跨午夜自动判定为次日
  - 按倒计时定时（N 小时 M 分钟）
  - 关机 / 重启 两种动作，可选强制结束未响应程序
  - 随时取消已排定的关机计划
  - 重启本工具后可恢复显示上次排定的计划
  - 命令行模式：python shutdown_timer.py 22:30 | --in 90 | --cancel

依赖：仅标准库 + 系统自带 shutdown.exe。
"""
from __future__ import annotations

import json
import os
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


# ---------------------------------------------------------------- GUI
class ShutdownTimerApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title(APP_TITLE)
        self._scale = _dpi_scale()
        try:
            self.tk.call("tk", "scaling", 96.0 / 72.0 * self._scale)
        except tk.TclError:
            pass
        self.geometry(f"{int(500 * self._scale)}x{int(430 * self._scale)}")
        self.minsize(int(480 * self._scale), int(420 * self._scale))
        self.configure(bg=BG)
        self.resizable(True, True)
        self._state = load_state()
        self._tick_job: str | None = None
        self._build_ui()
        self._refresh_status()
        self._tick()

    # ---------------- 界面
    def _build_ui(self) -> None:
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("TFrame", background=BG)
        style.configure("Card.TFrame", background=CARD)
        style.configure("TLabel", background=BG, font=("Microsoft YaHei UI", 10))
        style.configure("Card.TLabel", background=CARD, font=("Microsoft YaHei UI", 10))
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

        outer = ttk.Frame(self, padding=(18, 14, 18, 12))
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
        if self._state:
            abort_power()
        ok, out = schedule_power(action, seconds, force)
        if not ok:
            messagebox.showerror("设定失败", out or "系统拒绝了该定时任务。")
            return

        self._state = {"deadline": deadline, "action": action, "force": force}
        save_state(deadline, action, force)
        self._refresh_status()

    def on_cancel(self) -> None:
        if not self._state:
            # 也尝试取消外部设定的计划
            ok, out = abort_power()
            if ok:
                messagebox.showinfo("已取消", "已取消系统中存在的定时关机/重启任务。")
            else:
                messagebox.showinfo("无任务", "当前没有正在等待执行的定时关机任务。")
            return
        ok, out = abort_power()
        if ok:
            self._state = None
            clear_state()
            self._refresh_status()
            messagebox.showinfo("已取消", "定时任务已取消。")
        else:
            messagebox.showerror("取消失败", out or "无法取消，可能任务已执行或已被外部终止。")
            self._state = None
            clear_state()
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
        if not self._state or self._state.get("deadline", 0) <= time.time():
            self._state = None
            clear_state()
            self.status_label.configure(text="尚未设定定时任务", foreground=MUTED)
            self.detail_label.configure(text="选择模式并设定时间后，点击「开始定时」。")
            return

        action_cn = {"shutdown": "关机", "restart": "重启"}[self._state["action"]]
        target = datetime.fromtimestamp(self._state["deadline"])
        remain = self._state["deadline"] - time.time()
        when = target.strftime("%m月%d日 %H:%M:%S")
        if target.date() != datetime.now().date() and remain < 86400:
            when = "明天 " + target.strftime("%H:%M:%S")
        self.status_label.configure(
            text=f"已排定：{when} {action_cn}", foreground=OK_COLOR)
        self.detail_label.configure(
            text=f"剩余 {fmt_remaining(remain)}　·　关闭本窗口不会取消计划")

    def _tick(self) -> None:
        self._refresh_status()
        self._tick_job = self.after(500, self._tick)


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
        ShutdownTimerApp().mainloop()
