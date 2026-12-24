# QA_REPORT · NEXUS 副屏 / 第三页 —— 刑部独立验收与安全审查（终版）

| 项 | 内容 |
|---|---|
| 验收人 | 刑部（独立验收方，不属开发六部） |
| 依据 | `tablet/docs/CONTRACT.md` §2–§8、验收清单 A1–A10；门下省第一阶段 R2/R4/R6/R7/R8；尚书省口径同步（错误方法不强求 405、status 扩展字段、未激活 409/超 4KB 413、fps 目标值 20 vs `fps_actual`、动态≥15fps / 静止 5fps 保活、D 口径 SKIP） |
| 工具 | `tablet/monitor/tests/qa_suite.py`（纯标准库 + 可选 psutil；`dxcam.output_info()` 在**独立子进程**取，避免单例工厂缓存；进程启动即声明 per-monitor-v2 DPI 感知） |
| 终验快照 | **2026-12-24 21:37:43**（`_probe/qa_r4.json` / `qa_r4.log`，用时 46.4s，退出码 0；服务 pid 1932，21:32:58 由看门狗拉起，加载 `screen_bridge.py` 21:30:42 版） |

---

## 1. 最终结论

> **验收通过（有环境受限 SKIP）：PASS = 57 / FAIL = 0 / SKIP = 6，共 63 项，用时 46.4s，退出码 0。**
> 6 项 SKIP 全部为 A4 输入注入的**光标移动/按键命中类真机语义**，原因不是产品缺陷，而是本机自 **20:59 起显示输出关闭导致 SendInput/mouse_event 环境级阻塞**；已按尚书省拍板的 D 口径以「降级不卡死（A4.D PASS）+ 参数校验/限流（A4.6–A4.9 PASS）+ 工部隔离自证映射与永久阻塞回归 + 20:47 真机成功注入证据」收敛。
> **无阻塞项，无安全审查缺陷**；静态审查 S0–S7 全部 PASS。门下省终审已按本快照给出「准」结论（`docs/REVIEW.md` §5）。

**环境事实（重要，须随交付留存）**

- 20:59 起本机**显示输出关闭**：dxcam 抓主屏/虚拟屏 mean=0.0、max=0，GDI BitBlt 阻塞，DXGI 报 `0x887A0026 ACCESS_LOST`，`SendInput`/`mouse_event` 无限阻塞但 `keybd_event` 正常返回、`SetCursorPos` 正常、`GetCursorInfo flags=1`、`OpenInputDesktop=Default`、qwinsta console=运行中、nvidia-smi 正常、电源计划 `VIDEOIDLE=0`；`SetThreadExecutionState` / `ChangeDisplaySettingsEx` 无法唤醒。已排除 `BlockInput` 锁（尚书省自测同进程 `BlockInput(TRUE)` 亦返回 0）。
- 因此：①A3 帧内容只验「合法 JPEG 帧/帧率/帧大小」，**不判画面非黑**；动态 ≥15fps 口径本次无法靠画面变化实测，A3.3 按「静止 5fps 保活」口径判 PASS（4.8fps、同帧间隔 0.200s≥0.12s），工部 20:50–20:56 显示输出正常时实测动态 17.8~19.3fps；②A4 光标/点击命中类 6 项记 SKIP(环境受限)；③**2026-12-24 21:38:49 系统意外重启**（Kernel-Power 41 / EventLog 6008，无蓝屏转储）发生在终验快照 21:37:43 **之后**，按尚书省要求立即停止所有测试，未再跑 start/stop 或 MJPEG 循环，本报告完全基于 21:37:43 已完成的完整快照与工部隔离自证。

---

## 2. 终验状态表（按组，63 项）

| 组 | 用例 | 结果 | 关键证据 / 说明 |
|---|---|---|---|
| A1 原监控 | A1.1–A1.5 | **5 PASS** | `/` 200 text/html 121188B；`/api/ping` ok:true；`/api/stats` 连采 3 次 cpu.total 48.3%、cpu.per 长度=cores=os.cpu_count()=**12**、ts 递增；**P0 基线 40 个 DOM id 全部保留（缺失 0）** |
| A2 副屏状态/启动 | A2.1–A2.2 | **2 PASS** | status schema/类型齐全；start → 200 `ok:true active:true 1920x1200@60 rect=[1920,0,1920,1200] position_ok:true` |
| A5 显示拓扑 | A5.0–A5.3 | **4 PASS** | stop 后枚举 1 屏 `\\.\DISPLAY1 [0,0 1920x1080 primary]` + dxcam 1 输出；start 后主屏身份/分辨率/位置不变（枚举 + dxcam 双证）；虚拟屏 `\\.\DISPLAY15 [1920,0 1920x1200]`（left=primary.right、顶边对齐、16:10、与 status 一致）；重复 start 不重复加屏 |
| A3 推流 | A3.1–A3.6 | **6 PASS** | multipart `boundary=nexusframe` / no-store / Connection: close / 无 Content-Length；27 帧 0 坏帧，JPEG SOI/EOI + 长度一致，1600×1000；4.8fps 静态保活、25.2KB/帧；相邻同帧最小间隔 0.200s（违规 0）；2 路并发 viewer 各 22 帧、viewers=0→2→0 |
| A4/A9 输入 | A4.1–A4.10、A4.D、A4.11 | **6 PASS / 6 SKIP** | A4.D 降级不卡死 PASS；A4.6 21/21 非法参数 400、A4.7 3/3、A4.8 越界 6/6 已校验并 clamp 后降级、A4.9 8KB/64KB→413、A4.10 轰炸后 ping 与 tap 仍响应；A4.1–A4.5/A4.11 SKIP(环境受限) |
| A6 回收/幂等 | A6.1–A6.4 | **4 PASS** | stop 移除虚拟屏、status.active:false、viewers=0；**有流在读时 stop：0.03s EOF、viewers→0**（R6）；stop 后 start 恢复 2 屏；start/stop×3 轮幂等、线程 26→25（Δ=-1，pid 不变）（R7） |
| A7 软件清单/图标/启动 | A7.1–A7.8 | **8 PASS** | 80 应用、图标 5/5 PNG 64×64、12 个穿越/非法 id 全 404（R2）、launch 9+7 拒绝（R4）、真实启动 Character Map 310ms 并回收 |
| A8 天气 | A8.1–A8.4 | **4 PASS** | 字段齐全、daily 4 天 tmax≥tmin、缓存命中 2ms/2ms、`stale` 不出现（R8） |
| A10 原有机制回归 | A10.1–A10.5 | **5 PASS** | 8765/8766 LISTEN、Traceback 0、heartbeat 新鲜、watchdog 10 分钟拉起 1 次、无外链资源 |
| A10 前端三页 | A10.6–A10.9 | **4 PASS** | `#track` 下 `section.page#pg0/#pg1/#pg2` 三页、10/10 消费点、`translateX`+`100vw`+`.35s`、Pointer Events + `touch-action:none` |
| A9 错误路径 | A9.H | **1 PASS** | 8 例未知路径/错误方法全 400/404/405，无 500、无 HTML 错误页/异常栈 |
| 静态审查 | S0–S7 | **8 PASS** | 完整指纹、危险调用、screen_bridge 无子进程、app_launcher 白名单、weather 数据源、主屏保护、持久化安全、扩展契约与 `on_device` 链路 |

---

## 3. 关键证据摘要

### A2/A5/A6 显示拓扑与生命周期（工部）
- **基线**：`POST /api/screen/stop` → 200 `ok:true active:false`，枚举仅 `\\.\DISPLAY1 [0,0 1920x1080 primary]`，dxcam 仅 `1920x1080*`。
- **start**：`1920x1200@60`，`rect=[1920,0,1920,1200]`，`position_ok:true`，`fallback:false`；枚举 `\\.\DISPLAY1 [0,0 1920x1080 primary]` + `\\.\DISPLAY15 [1920,0 1920x1200]`；dxcam 2 输出 `1920x1080* 1920x1200`。主屏身份/分辨率/位置前后完全一致。
- **R7 幂等**：重复 start 不重复加屏；start/stop 连续 3 轮每轮 `start→2 屏/1 虚拟屏`、`stop→1 屏`，最终 `active:false viewers:0 0x0 fps:0`，服务线程 26→25（Δ=-1，pid=1932 未变）。
- **R6 在读流断开**：保持 1 路 `/screen.mjpg` 在读时 `POST /api/screen/stop`，连接 **0.03s** 收到 `EOFError: server closed connection`，`viewers=0`，虚拟屏移除、枚举回 1 屏。`on_device(False)` 实测由兵部 `link_check.py` 覆盖；工部同一拆除路径实测调用 0.9ms、viewer 1ms EOF、0.371s 收敛、monitors=1（上一版同逻辑，本轮未改拆除代码）。
- **并发 viewer**：2 路并发各收 22 帧，期间 `viewers=0→2`，断开后回 0；第 3 路限流 503 `{"ok":false,"error":"viewer limit reached","viewers":2,"max_viewers":2}`。

### A3 推流
- 27 帧 / 5.38s = **4.8fps**（静态保活，25.2KB/帧，1600×1000，16:10 与 status 1920×1200 同比例）；`--nexusframe` 边界 + `Content-Type: image/jpeg` + `Content-Length` 与 JPEG SOI/EOI 长度一致，坏帧 0；相邻同帧最小间隔 0.200s（≥0.12s，违规 0）。
- 未就绪时 `/screen.mjpg` → 503 JSON 错误（非 multipart）。*注：黑屏导致画面无变化，动态 ≥15fps 口径本次未实机复验（工部显示正常时实测 17.8~19.3fps）。*

### A4 输入与降级（重点）
- **A4.D PASS（环境阻塞下的降级不卡死）**：9 个合法/越界请求（down、move×2、up、right、wheel±、tap(-3,-3)、tap(9,9)）全部 **≤0.03s** 返回 `200 {"ok":false,"error":"input busy"}`（无挂起、无 500、无非 JSON）；随后 `/api/ping` 200 `ok:true`、`status.active:true`，光标 `(960,540)` 与调用前一致，**未被移动**。之后 A6.1 stop 0.17s 内移除虚拟屏（`REMOVE -> True`、`virtual display gone from OS: 119ms`、`keep-awake OFF`、`stopped (ok)`），A6.2 start 与 A6.4 三轮启停全部正常 → **旧版「输入一卡→stop/start 全瘫」缺陷已彻底消除**。
- **A4.6/A4.7/A4.9（校验前置于注入）**：21/21 非法参数（缺字段、字符串坐标、`"NaN"`/`"Infinity"`、null、布尔、数组、原始 NaN/Infinity、未知 t/button、非 JSON、空 body）→ 400 JSON `ok:false`；wheel dy 3/3 → 400；8KB/64KB → 413，均不 500、不忽略上限执行。
- **A4.8/A4.10**：`x=-1/x=2/x=-0.5,y=-0.2/x=-1e9/x=3.5,y=9/wheel dy=1e9` 全部通过参数校验并进入 clamp+注入路径，因环境阻塞降级为 `200 ok:false input busy`（否则应 400）；轰炸后 ping 与合法 tap 仍正常响应。
- **工部隔离自证（8795，不占 8765 拓扑）**：
  - `vdd/t_wedge_perm.py` 永久阻塞 worker 后：move#1 334ms busy、move#2 23.1ms busy、stop 1.69s `monitors=1 _pressed={left:False,right:False} viewers=0`；阻塞未解除再 start 3.95s active → tap/down 30.3/52.0ms busy → stop 1.67s；放行后旧 worker 0.02s 自退并补发 `[LEFTUP, RIGHTUP]`，再 start→tap 85.9ms **200 ok:true**→move 32.4ms ok→stop 1.61s，无残留线程/粘键。
  - `vdd/t_map_abs.py` 在 `rect=[1920,0,1920,1200]`（`SM_*VIRTUALSCREEN=0,0,3840,1200 == monitors_union`）实测：`(0,0)→px(1920,0)`、`(1,1)→px(3839,1199)`、`(0.5,0.5)→px(2880,600)`、`(-3,-3)→px(1920,0)`、`(9,9)→px(3839,1199)`，全部 `in_virt_rect=True, on_primary=False` → clamp 与坐标映射正确。
  - 20:47 显示输出正常时真机注入证据：`tap(0.25,0.25)` → 光标 `(2400,300)`；平板端 `tap(640,400)` → `(2400,299)`。

### A7 `app_launcher.py`（吏部）
- `/api/apps` 200，apps=80，耗时 6ms（缓存命中；冷扫描日志 80 apps in 55–179ms <3s）；80 项 `id/name/icon` 齐全、id 唯一 8 位 hex、name 唯一无后缀/噪声词。
- 图标抽样 5 个（微信 / File Explorer / UU加速器 / Event Viewer / Task Scheduler）全 `200 image/png`、PNG 魔数 + IHDR 64×64（1912–7609B）。
- 图标负向 12 例（未知 id、非 8 位 hex、大写 hex、缺/空 id、`../`、`..\`、`%2f`、绝对路径）全 404 且非 PNG/非文件内容（R2）；launch 非白名单 9 例与畸形 body 7 例全 400/404 JSON `ok:false`（R4）。
- A7.7 真实启动：本机清单无记事本/Notepad，按预设无害白名单顺延 Character Map（`b2729dc1`，`charmap.exe`），200 `ok:true` 310ms，新进程 PID 18084 已终止，原有进程 0。

### A8 `weather_api.py`（户部）
- `GET /api/weather` 200 `ok:true`，城市 沈阳市/辽宁，temp=-9.2、feels=-14.2、humidity=73、code=0、desc=晴、icon=sun、wind=2.8 北风、source=open-meteo；本轮首次 2ms（缓存已热）/二次 2ms，`stale=None`；户部冷启动实测首次 5.502s、缓存 5ms。
- daily 4 条连续且首日=今日：`12-24 周四 小雪 -13.8~-5.6`、`12-25 周五 阴 -18.9~-11.3`、`12-26 周六 多云 -20.3~-12.0`、`12-27 周日 阴 -15.9~-4.6`，tmax≥tmin，week/icon/code 合法。
- 断网/stale 回退由户部 `test_weather.py --netfail` 自测覆盖（不切断用户网络）；正常成功响应不出现 `stale`（R8）。

### A10 原有机制与前端三页（礼部）
- 端口：8765 LISTEN pid=1932、8766 LISTEN pid=29700（看门狗）。**口径**：8766 是 `listen(1)` 单实例锁、从不 `accept()`，须用 psutil 枚举 LISTEN 探测，不可 TCP connect（会占满队列假阴性）。
- `service.log` 最近 300 行 Traceback **0**（最近 40 行 0）、`[pc_ext] error` 0；心跳 46s 前新鲜；`watchdog.log` 近 10 分钟拉起 **1** 次（`21:32:58`）、watchdog loop started 19:47:39、error 0。
- 前端：0 外链资源；`#track` 下 3 页 `section.page#pg0/#pg1/#pg2`、`data-page=0/1/2`、`goPage(n)`；10/10 消费点（SECOND SCREEN、`/api/screen/start|stop|status`、`/screen.mjpg`、`/api/input`、`/api/apps`、`/api/launch`、`/api/weather` 及 P0 的 `/api/stats`、`window.Android`）；`translateX` + `100vw` + `.35s`；`pointerdown/move/up/cancel` + `touch-action:none`。尚书省真机 P0/P1/P2 三页导航 5 条路径 + tile 启动 Git Bash + 天气 + 80 应用网格均通过。

### 静态安全审查（S0–S7）
- **S0 完整指纹见 §5**，供门下省与基线比对：`pc_agent.py` / `pc_ext.py` / `monitor_service.py` 与第一轮之后版本一致，无越权修改。
- **S1** AST 扫描全部 4 个新模块（`app_launcher.py`、`screen_bridge.py`、`vdd_ctl.py`、`weather_api.py`）：无 `os.system`/`os.popen`/`shell=True`/`eval`/`exec`/`__import__`，无 `cmd.exe`/`powershell.exe`/`reg add`/`schtasks`/`certutil` 等命令字面量；`app_launcher.py` 的 `WScript.Shell` 仅用于解析 `.lnk`，未伴随 `.Run(`/`.Exec(`（非缺陷）。工部已清空 monitor/ 根下 19 个临时 `_diag_*.py` 与 `_probe_frame.jpg`，扫描计数 0。
- **S2** `screen_bridge.py`：无 subprocess/shell/startfile 子进程拼接；正向 `SendInput` + `DeviceIoControl` + `NEXUS_SCREEN_FALLBACK` 保护；`INJECT_TIMEOUT=0.30s` 独立 worker 隔离。
- **S3** `app_launcher.py`：`os.startfile` 白清单启动（失败回退 `Popen(["explorer.exe", path])` 列表参数），不接任意路径/命令。
- **S4** `weather_api.py`：无 subprocess；数据源 open-meteo + ip-api，`trust_env=False`，失败不抛栈。
- **S5 主屏保护**：无 `ChangeDisplaySettings(A/W)` / `SetPrimaryDisplay` / `Win32_VideoController`；`ChangeDisplaySettingsExW` 仅传虚拟屏设备名（`screen_bridge.py:465`），`SetDisplayConfig` 仅 `SDC_APPLY|SDC_TOPOLOGY_EXTEND`（`screen_bridge.py:507,510`），含 `_verify_state` 主屏比对与回滚；A5 动态双证主屏 `1920x1080/primary` 未变 → PASS。
- **S6** 无注册表写入、无 `shutil.rmtree`、无写 `C:\Windows/System32/Program Files/ProgramData`。
- **S7** 扩展契约：`handle_get` 全体实现，`screen_bridge` 实现 `handle_post + on_device`，`monitor_service.notify_ext_device → pc_ext.notify_device → on_device` 调用链存在。

---

## 4. SKIP 明细与收敛依据（6 项，均环境受限）

| 用例 | SKIP 原因 | 收敛证据 |
|---|---|---|
| A4.1 轻点 tap(0.5,0.5) → 光标命中虚拟屏中心 | SendInput 阻塞，服务降级 `200 {"ok":false,"error":"input busy"}`（0.01s），光标未移动 | A4.D PASS + 工部 `_map_to_abs` 自证 + 20:47 真机 tap 命中 |
| A4.2 拖拽 down→move→up 光标到位 | 同上 | A4.D PASS（9 个合法/越界请求全 ≤0.03s JSON 降级）+ 工部 8795 假 SendInput 正常时 `200 ok:true` |
| A4.3 右键 tap(button:right) | 同上 | 同上；`button` 白名单仅 left/right 由 A4.6 覆盖 |
| A4.4 滚轮 wheel dy=± | 同上 | A4.D 含 wheel+120 / wheel-240；A4.7 dy 边界 3/3 |
| A4.5 越界坐标 clamp 后不落主屏 | 同上 | A4.8 6/6 已校验并 clamp；工部 `_map_to_abs` (-3,-3)/(9,9) → clamp 在虚拟屏内、on_primary=False |
| A4.11 点击命中 Tk 动画窗 CLICK-ME | 同上，`vdd/click.log` 无新增属预期 | 工部隔离自证；20:47 真机点击命中 |

---

## 5. 关键文件指纹（终验快照 21:37:43，供门下省与基线比对）

| 文件 | 大小 | mtime | sha256（完整） |
|---|---|---|---|
| `pc_agent.py` | 24812 | 12-24 20:07:43 | `99184a2cc96540b5cd0f4da9acc3de1fdc48670ed309b23607b94a6c9ef0066d` |
| `pc_ext.py` | 3764 | 12-24 20:34:22 | `88b44bebcb012c228077999db69c4dbbcb436dc38d98ac1f98862d771e5d7a59` |
| `monitor_service.py` | 20469 | 12-24 20:34:02 | `db523ce77413d5dc3a471fd079bec0d9a64615d9f525d039ea33d4bb1fcca567` |
| `dashboard.html` | 121188 | 12-24 21:24:53 | `485c59a44e6fd5c7bb0609b27077faa464d7b826270021a6e5036caf3c83adb8` |
| `app_launcher.py` | 34822 | 12-24 20:33:57 | `17d5acb22d126bd7ec47346efab0ad13a8f31d82f09f5c9d89ccc8508e6b349d` |
| `screen_bridge.py` | 90298 | 12-24 21:30:42 | `9a5a6e8d709349f9fe89f81b48d8c05b7a77bc7b1b8d005ad5b23806e72b08cb` |
| `vdd_ctl.py` | 13064 | 12-24 20:23:21 | `a54441d1df36ffbb1680fffdbc087b1b62dded86140229fcb3473e1ef53c29bb` |
| `weather_api.py` | 19661 | 12-24 20:18:44 | `a68b4a907c363dab380f835dd52f51e6d92908c540413fb4534fc910c65914d0` |

> 刑部未持有 `pc_agent.py` / `pc_ext.py` / `monitor_service.py` 改动前基线哈希，请门下省用上述完整 sha256 比对；`monitor_service.py` 只允许在 `notify_ext_device` 钩子附近变更（20:34:02 后未变）。
> 21:38:49 系统意外重启后文件指纹未复核，上述为重启前最后一次完整终验读数。

---

## 6. 过程记录：16 FAIL → 0 FAIL 的归因（r2 21:05–21:15 → r4 21:37）

| 归因 | r2 FAIL 项 | 修复/收敛 |
|---|---|---|
| **产品真缺陷（工部）**：旧版 20:57 `screen_bridge` 在 SendInput 阻塞时持 `_input_lock` 挂起，导致 stop/on_device teardown 永久阻塞、虚拟屏未移除、start/stop 全瘫 | A4.1–A4.5、A4.8、A4.10、A4.11、A6.1、A6.2（10 项） | 工部改为常驻单注入 worker + `INJECT_TIMEOUT=0.30s` + `_inj_busy` 快速拒绝 + `_release_all_pressed` 取锁 0.2s 超时且不持锁调 SendInput + 粘键 30s 兜底 + keep-awake + `_begin_session` 竞态修复；终验 A4.D/A6.1/A6.2/A6.4 全 PASS |
| **测试脚本假阳性（刑部，非产品问题）**：本机 125% DPI 缩放（`GetScaleFactorForDevice=125`），`qa_suite` 未声明 DPI 感知 → 枚举把主屏虚拟化成 1536x864，与 dxcam/服务（per-monitor-v2，1920x1080）错位 | A5.0、A5.1、A5.2、S5（4 项，S5 依赖 A5 动态通过） | 套件启动即 `SetProcessDpiAwarenessContext(PER_MONITOR_AWARE_V2)`；终验全 PASS |
| **测试脚本时序假阳性（刑部）**：21:05:28 服务刚被看门狗拉起，`/api/stats` 采样线程首轮完成前返回空快照（仅 `server_ts`），基线 pc_agent 行为 | A1.3、A1.4（2 项） | 套件先等预热（≤45s，证据注明）再连采 3 次；终验全 PASS |
| **判据修正（刑部）**：A4.D 原把「光标在主屏矩形内」视为失败，而宿主光标平时本就停在主屏 (960,540) | A4.D（r3 1 项 FAIL） | 改为「相对调用前位置未移动」；终验 A4.D PASS，全套 57 PASS / 0 FAIL / 6 SKIP |

---

## 7. 遗留风险与口径说明

1. **环境级显示输出关闭未查明/未恢复**：20:59 起至终验期间，本机抓帧全黑、BitBlt 与 SendInput 阻塞，21:38:49 系统意外重启（Kernel-Power 41）。希望在正常显示输出的机器上补一次 A4 光标/点击命中与动态 ≥15fps 真机复验；现有报告已按 D 口径用 A4.D + 工部隔离自证 + 20:47 真机证据收敛。
2. **`tests/qa_suite.py` 用例矩阵（63 项）**：A1.1–A1.5（5）；A2.1–A2.2（2）；A3.1–A3.6（6）；A4.1–A4.10 + A4.D + A4.11（12）；A5.0–A5.3（4）；A6.1–A6.4（4）；A7.1–A7.8（8）；A8.1–A8.4（4）；A10.1–A10.9 + A9.H（10）；S0–S7（8）。运行：`python tests/qa_suite.py`（有 FAIL 退出码 1）；`--json out.json`、`--no-launch`、`--no-activity`、`--stream-sec N`、`--skip-static`；连接错误/5xx 最多重试 3 次、间隔 3s；`/api/launch` 永不重试。
3. **A7 清单内容观察（提示级，不判负）**：80 项中含 `Command Prompt`、`PowerShell 7`、`Registry Editor`、`Git Bash` 等真实开始菜单快捷方式，未命中契约噪声词表；按「真实开始菜单软件」口径接受。
4. **A7.7 记事本缺失**：本机清单无记事本/Notepad，按预设无害白名单顺延 Character Map（已验证并回收）。
5. **看门狗 8766 探测口径**：必须 psutil 枚举 LISTEN，不可用 TCP connect（accept 队列占满会假阴性）；建议兵部 `link_check.py` 同口径。
6. **未由本套件自动化的项**：天气断网/`stale` 回退（户部 `--netfail` 自测）；拔插/on_device(False) 真机链路（兵部 `link_check.py` + 工部同拆除路径自证）；P0 画面像素级一致性、平板端触摸手势观感、P1 点击真实图标（尚书省真机验收已通过三页导航与 tile 启动）。
7. **低危日志噪声**：`service.log` 21:26:06（终验窗口之前）曾出现 1 次 `http.server` 的 `ConnectionResetError: [WinError 10054]`（客户端强制关闭连接导致的标准库日志栈），非新模块异常；终验 21:37 快照最近 300 行 Traceback=0。
8. **临时产物**：中间快照 `_probe/qa_r1/r2/r3.json/.log` 与 `tests/__pycache__/qa_suite.cpython-313.pyc` 已清理；**保留终验证据 `_probe/qa_r4.json` 与 `qa_r4.log`** 供门下省终审复核。
