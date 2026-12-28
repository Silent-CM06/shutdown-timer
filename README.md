# 定时关机小工具

Windows 下的单文件工具（Python 3 + tkinter，仅标准库与系统自带 `shutdown.exe`）。一个窗口、两个页签：**定时关机** 与 **Steam 下载完成**。

## 文件

| 文件 | 说明 |
|---|---|
| `shutdown_timer.py` | 主程序：图形界面（两个页签）+ 命令行模式 |
| `启动定时关机.bat` | 唯一的批处理：启动脚本（`pyw` 无黑框启动，需要 Python 3） |
| `dist\定时关机小工具.exe` | 打包好的单文件 exe（约 10.5 MB，不依赖 Python 环境，已纳入仓库） |
| `gui_preview.png` / `steam_preview.png` / `steam_preview_complete.png` | 界面预览 |
| `README.md` | 本说明 |

## 打包为 exe

- 直接双击 `dist\定时关机小工具.exe` 即可运行（单文件、无控制台窗口，不依赖本机 Python 环境）。
- 重新打包：先 `py -3 -m pip install pyinstaller`，再在本目录执行
  `py -3 -m PyInstaller --noconfirm --clean --onefile --windowed --name "定时关机小工具" shutdown_timer.py`，
  产物在 `dist\`。
- 打包使用 PyInstaller 6.x（Python 3.12）。onefile 首次启动会解压到临时目录，启动比脚本版慢约 1 秒；
  未签名 exe 可能被杀毒软件提示“未知发布者”，选择放行即可。
- 仓库内 exe 对应提交见 `git log`，校验值（SHA-256）：
  `5650a5fa208d28c93a09cdcd1c31683fe297f013875c70eb177b42d0164cdd62`。

## 使用方式

双击 **`启动定时关机.bat`** 打开窗口，在顶部选择页签。

> 两个页签共享同一份「已排定的关机/重启计划」：任一页签设定后，另一页签状态行同步显示（并注明来源）；在任一页签取消（「取消定时」/「取消关机」）后，另一页签立即同步清除。

### 页签一：定时关机

1. 选择模式：**按时刻**（24 小时制，如 23:00；若该时刻已过则自动顺延到次日）或 **按倒计时**（N 小时 M 分钟）。
2. 选择动作：**关机** 或 **重启**；可选「强制关闭未保存的程序」。
3. 点击 **开始定时**，状态栏会显示并实时刷新剩余时间。
4. 需要撤销时点击 **取消定时**。

> 关闭本窗口不会取消已经排定的计划（`shutdown /t` 由系统计时），请用「取消定时」撤销。

### 页签二：Steam 下载完成

1. 打开该页签即自动**实时刷新**（每秒）：当前下载任务与进度、更新队列（未点「开始监控」时只显示，不触发任何动作）。
2. 点击 **开始监控**：下载完成后按设定（关机 / 重启，延迟 N 秒，默认 60 秒）安排系统定时任务。
3. 倒计时期间可点击 **取消关机** 撤销（调用 `shutdown /a`）。
4. 默认勾选「若还有排队/待更新的任务，等它们全部完成后再关机」：当前任务完成后若队列里还有待更新任务，程序继续等待，直到所有任务都变为 `FullyInstalled(4)` 且 `downloading` 目录清空，才执行关机/重启；取消勾选则当前任务完成即执行。

**完成判定**（两路信号，任一命中即视为完成）：

- `appmanifest_<appid>.acf` 的 `StateFlags` 含位 4（Fully Installed），且 `BytesDownloaded >= BytesToDownload`；
- `logs\content_log.txt` 新增行出现 `AppID <id> state changed : ... Fully Installed ...`（排除 `Update Required` / `Files Missing` / `Uninstalling` 等干扰行）。

**更新队列检测**：扫描所有库的 `appmanifest_*.acf`，凡 `StateFlags` 含以下任一位即计入队列，并逐条显示（`更新队列（N 个）：· 名称 — 更新中/已暂停/排队中/待更新`）：

| 位 | 名称 | 含义 |
|---|---|---|
| 2 | UpdateRequired | 已被标记需要更新 |
| 8 | UpdateQueued | 已进入更新队列 |
| 256 | UpdateRunning | 更新进行中 |
| 512 | UpdatePaused | 更新已暂停 |
| 1024 | UpdateStarted | 更新已启动 |

（位定义来自 Steam 的 EAppState 枚举。）

**已知局限**：

- Steam 不把下载队列顺序写入磁盘（`config.vdf` 里只有 `DownloadsStoreRecentlyCompleted` 完成记录），因此只能知道「哪些任务待更新/排队/更新中」，无法保证队列的精确先后顺序。
- 仅带 `UpdateOptional(16)` 的更新（如部分着色器缓存）不计入队列；`ScheduledAutoUpdate` 字段（非 0 表示已排定自动更新时间）已解析但不参与判定。
- 需要保持本窗口开着（可最小化）；关闭窗口不会撤销已经安排的关机倒计时，请用「取消关机」。
- 仅读取 Steam 本地文件，不修改 Steam 配置、不注入进程。
- 若下载被暂停或取消，程序会继续等待该任务恢复；若想放弃，点「停止监控」。

## 命令行模式（仅定时关机）

```bat
py -3 shutdown_timer.py 22:30        :: 22:30 关机
py -3 shutdown_timer.py 22:30 -r     :: 22:30 重启
py -3 shutdown_timer.py --in 90      :: 90 分钟后关机
py -3 shutdown_timer.py --in 30 -r -f    :: 30 分钟后强制重启
py -3 shutdown_timer.py --cancel     :: 取消已排定的计划
```

## 实现说明

- 定时通过 `shutdown /s /t <秒>`（或 `/r`、`/f`）实现，延时由系统计时，不依赖本程序常驻。
- 取消通过 `shutdown /a` 实现。
- 计划信息保存在 `%USERPROFILE%\.shutdown_timer_state.json`，重新打开程序可恢复显示；取消或到期后自动清除。
- 已知限制：注销、睡眠、休眠不支持倒计时延时，未纳入本工具；定时精度为秒级，系统休眠期间不计时（`shutdown /t` 基于运行时间）。
- 界面按系统 DPI 缩放（本机 150% 下自动适配），窗口大小随更新队列行数自动调整。
