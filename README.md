# 定时关机小工具

Windows 下的单文件定时关机/重启工具，仅依赖 Python 3 标准库与系统自带 `shutdown.exe`，无需安装任何第三方包。

## 使用方式

双击 **`启动定时关机.bat`** 打开图形界面（使用 `pyw` 无黑框启动）。

1. 选择模式：**按时刻**（24 小时制，如 23:00；若该时刻已过则自动顺延到次日）或 **按倒计时**（N 小时 M 分钟）。
2. 选择动作：**关机** 或 **重启**；可选「强制关闭未保存的程序」。
3. 点击 **开始定时**。状态栏会显示并实时刷新剩余时间。
4. 需要撤销时，点击 **取消定时**（或双击 `取消定时.bat`）。

> 注意：关闭程序窗口不会取消已经排定的计划，系统到达时间仍会执行。请用「取消定时」明确撤销。

## 命令行模式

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

## Steam 下载完成后关机

双击 **`启动Steam下载完成关机.bat`** 打开专用监控窗口：

1. 自动识别 Steam 当前下载任务（读取 `steamapps\downloading\<appid>` 以及 `appmanifest_<appid>.acf` 中的游戏名），并显示进度（BytesDownloaded / BytesToDownload）。
2. 点击 **开始监控**。程序每 1 秒检查一次；下载完成后按设定（关机 / 重启，延迟 N 秒，默认 60 秒）安排系统定时任务。
3. 倒计时期间可点击 **取消关机** 撤销（调用 `shutdown /a`）。

完成判定（两路信号，任一命中即视为完成）：

- `appmanifest_<appid>.acf` 的 `StateFlags` 含位 4（Fully Installed），且 `BytesDownloaded >= BytesToDownload`；
- `logs\content_log.txt` 新增行出现 `AppID <id> state changed : ... Fully Installed ...`（排除 `Update Required` / `Files Missing` / `Uninstalling` 等干扰行）。

### 待更新 / 排队中的更新

程序还会扫描所有库的 `appmanifest_*.acf`，用 `StateFlags` 识别排队中或待更新的任务，并在窗口逐条列出（`更新队列（N 个）：· 名称 — 更新中/已暂停/排队中/待更新`）：

| 位 | 名称 | 含义 |
|---|---|---|
| 2 | UpdateRequired | 已被标记需要更新 |
| 8 | UpdateQueued | 已进入更新队列 |
| 256 | UpdateRunning | 更新进行中 |
| 512 | UpdatePaused | 更新已暂停 |
| 1024 | UpdateStarted | 更新已启动 |

上述任一位被置位即计入队列（位定义来自 Steam 的 EAppState 枚举）。默认勾选「若还有排队/待更新的任务，等它们全部完成后再关机」：当前任务完成后若队列里还有待更新任务，程序会继续等待，直到所有任务都变为 `FullyInstalled(4)` 且 `downloading` 目录清空，才执行关机/重启；取消勾选则当前任务完成即执行。

已知局限：

- Steam 不把下载队列顺序写入磁盘（`config.vdf` 里只有 `DownloadsStoreRecentlyCompleted` 完成记录），因此只能知道「哪些任务待更新/排队/更新中」，无法保证队列的精确先后顺序。
- 仅带 `UpdateOptional(16)` 的更新（如部分着色器缓存）不计入队列；`ScheduledAutoUpdate` 字段（非 0 表示已排定自动更新时间）已解析但不参与判定。

注意：

- 空闲预览：即使没点「开始监控」，窗口也每秒自动刷新当前下载任务、进度与「更新队列」，只显示、不触发关机/重启。
- 需要保持本窗口开着（可最小化）；关闭窗口不会撤销已经安排的关机倒计时，请用「取消关机」。
- 仅读取 Steam 本地文件，不修改 Steam 配置、不注入进程。
- 若下载被暂停或取消，程序会继续等待该任务恢复；若想放弃，点「停止监控」。
- 本功能复用 `shutdown_timer.py`，两个文件需放在同一目录。

