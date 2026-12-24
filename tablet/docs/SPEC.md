# NEXUS《副屏与第三页》总体方案 SPEC（中书省 v1.0 · 2026-12-24；v1.1 同步尚书省裁决）

> 基线：`docs/CONTRACT.md`（尚书省基线 v1）是唯一接口口径。本文件只补**方案、边界、任务矩阵、风险与待裁决项**；凡与 CONTRACT 冲突处一律以 CONTRACT 为准。
> **v1.1 变更（尚书省 20:2x 裁决）**：Q1/Q3/Q5/Q7/Q8/Q9/Q11/Q12/Q13/Q14 已照准并落入正文（Q5 `fps` 固定目标值 20 + `fps_actual` 实测、礼部优先显示 `fps_actual`；Q7 DPI 认可；Q8 礼部画淡色触点光圈；Q9 413/409/400 认可；Q11 兵部落实 reverse 重建后补 `am start`（节流 ≥3s）；Q13 **不强求 405**，错误方法返回 404 JSON 亦可接受、不按 405 判负）。

## 0. 一句话结论与环境事实

- 目标形态：平板 = **Windows 扩展副屏（不是镜像）**：电脑侧加一块 Parsec VDD 虚拟显示器（放在主屏右侧）→ 采集该虚拟屏画面经 `adb reverse tcp:8765` 的 MJPEG 推到平板 WebView → 平板触摸换算成归一化坐标回传 → `SendInput` 注入为该虚拟屏上的真实鼠标。P0 监控 / P1 副屏 / P2 天气+软件 三页横滑。
- 已实测环境（本机）：主屏 1 块 1920×1080；**系统缩放 125%**——DPI-unaware 的 Python 进程读到虚拟桌面 `1536×864`，声明 DPI 感知后才是 `1920×1080`（见 R1）；`dxcam 0.3.0` 可用，采样接口为模块级 `dxcam.output_info()` / `dxcam.create(device_idx, output_idx)`（`create()` 返回对象上**没有** `.output_info`）；`PIL / numpy / requests / pywin32 / comtypes / psutil` 均已安装，无需再装依赖；端口 8765（服务）/ 8766（看门狗单实例锁）/ 5037（adb）在监听，8080 未被本方案使用。
- 运行链路：`monitor_service.py`（adb socket 轮询 1.5s）→ 拉起 `pc_agent`（`ThreadingHTTPServer 127.0.0.1:8765`，HTTP/1.1）→ `pc_ext` 按 `("screen_bridge","app_launcher","weather_api")` 懒导入并分发；看门狗 `watchdog_loop.py` 在服务消失 10~14s 后经 WMI 拉起。

## 1. 需求拆解与边界

| # | 用户需求 | 本方案交付 | 明确不做（边界） |
|---|---|---|---|
| N1 | 平板当电脑副屏、实时显示 | VDD 虚拟屏 + 采集 + `/screen.mjpg` + P1 全屏 `object-fit:contain` 显示 | **不做镜像**；不改主屏分辨率/主屏身份/主屏位置；不装除 Parsec VDD 外的任何驱动 |
| N2 | 触摸控制电脑（点/拖/右键/滚轮） | `/api/input`（tap/down/move/up/wheel）+ SendInput(VIRTUALDESK) 精确映射到虚拟屏矩形、clamp | 不做键盘/文本输入、不做手势缩放、不做多指语义（双指仅用于滚轮） |
| N3 | 三页横滑：P0 监控 / P1 副屏 / P2 天气+软件 | `dashboard.html` 内联三页轨道 + 页面状态机（§3） | 不改 Android App 工程、不改 P0 数据与视觉（字段 id 不丢、canvas 离开暂停） |
| N4 | P2：天气 + 点图标启动电脑软件 | `weather_api.py`（真实天气）、`app_launcher.py`（开始菜单扫描/图标/启动） | 不提供任意路径/命令行启动；不做窗口管理、不做快捷方式编辑 |
| N5 | 保留原有：插上自动开 App、断连自动退出、开机自启、看门狗 | 复用 `monitor_service` 钩子 `on_device(connected)` + 看门狗不变 | 不重写自启/看门狗机制；不新增监听端口、不新增后台常驻进程 |
| N6 | 安全与稳定 | id 白名单、输入校验、无 shell 拼接、无外链资源、模块异常不拖垮监控 | 不做鉴权体系（仅 127.0.0.1 + USB adb reverse 可达） |

## 2. 总体架构

```
┌──────────────────────────── 小米平板 (2560×1600, 16:10) ────────────────────────────┐
│  MainActivity (WebView 壳, 不改)  →  http://127.0.0.1:8765/   (adb reverse tcp:8765) │
│  dashboard.html:  [P0 监控(#app 原样)] | [P1 副屏: img /screen.mjpg + 触摸] | [P2 天气+软件] │
│     │ fetch /api/stats(250ms, 全局)   POST /api/screen/start|stop, /api/input        │
│     │ GET /screen.mjpg(流), /api/weather(5min), /api/apps, /api/app/icon, POST /api/launch │
└───────────────────────────────────────┼──────────────────────────────────────────────┘
                                 USB / adb reverse tcp:8765
┌───────────────────────────────────────▼────────────────────── Windows 主屏 1920×1080 ─┐
│  monitor_service.py  (adb socket 1.5s 轮询)                                           │
│    ├─ 新设备 device → ensure_reverse + WAKEUP + dismiss-keyguard + am start App        │
│    ├─ 每轮 ensure_reverse（丢了才补）                                                 │
│    └─ connected 变化 → pc_ext.notify_device(bool) → 各扩展 on_device()                │
│  pc_agent.py: ThreadingHTTPServer 127.0.0.1:8765 → do_GET / do_POST → pc_ext          │
│  pc_ext.py 签名：handle_get(h, path, q_dict) / handle_post(h, path, q_dict, body)      │
│               （q_dict 是 parse_qs 的 dict；body 已由 read_body 读出 ≤256KB 的 bytes） │
│    ├─ screen_bridge.py (工部)                                                          │
│    │    ├─ vdd_ctl.py: Parsec VDD 设备接口 ctypes DeviceIoControl (ADD/REMOVE/PING)   │
│    │    │    └─ keepalive 线程每 ~100ms PING（停发→驱动自动移除虚拟屏=崩溃自愈）       │
│    │    ├─ 控制器: 拓扑基线快照→ADD→校验主屏未变/新屏在右→定位监视器矩形               │
│    │    ├─ 采集线程: dxcam(重枚举, 按显示器矩形匹配输出) → 降采样 1600×1000 → JPEG q70 │
│    │    │    └─ 最新帧缓冲（无 viewer 暂停采集）；/screen.mjpg 各 viewer 线程取帧写出   │
│    │    ├─ 输入: /api/input → 校验 → 归一化→虚拟屏矩形像素→SendInput(VIRTUALDESK)     │
│    │    └─ on_device(False): 置 stop 事件 → 断流 → REMOVE → 停 keepalive（后台线程做） │
│    ├─ app_launcher.py (吏部): 开始菜单扫描缓存(5min) / ExtractIconEx→PNG 缓存 / os.startfile(id→白名单路径) │
│    └─ weather_api.py (户部): 后台刷新线程; ip-api(5s, 失败→北京) + open-meteo; 15min 缓存+stale │
│  外网: ip-api.com(HTTP, 定位) / api.open-meteo.com(HTTPS, 天气)   —— 仅 户部模块出站          │
└───────────────────────────────────────────────────────────────────────────────────────┘
   虚拟显示: Parsec VDD (IddCx 已签名)  → 虚拟桌面 = 主屏(0,0,1920,1080) + VDD(1920,0,1920,1200)
```

关键实现约束（给工部的补充，详见 §4/§6）：
1. **DPI 感知**：`screen_bridge` 首用前调一次 `SetProcessDpiAwarenessContext(PER_MONITOR_AWARE_V2)`（失败退回 `shcore.SetProcessDpiAwareness(2)`，再失败 `user32.SetProcessDPIAware()`，幂等 try/except）。否则 125% 缩放下 `GetSystemMetrics(SM_XVIRTUALSCREEN…)`、`GetMonitorInfo` 返回逻辑坐标（1536×864），与 SendInput 物理坐标不一致 → 点偏。
2. **流式响应异常必须内部兜底**：`pc_ext.handle_get` 只豁免 BrokenPipe/ConnectionReset/Aborted；其他异常会再调 `h._send(500)`——若 `/screen.mjpg` 已发过响应头将破坏连接。故 `screen_bridge.handle_get` 对 `/screen.mjpg` 全流程 `try/except` 自吞并打印到 stderr，写完即 `return True`，绝不向外抛。
3. 模块顶层只做 import 与常量定义（无网络、无设备打开、无线程启动）；重活懒启动：`/api/screen/status` 只做轻量探测（打开设备句柄失败→`driver_installed:false`）；`start` 才 ADD+起线程。
4. `monitor_service` 主循环是单线程 adb 轮询，`on_device()` 必须**非阻塞**：只设事件/清标志，由 `screen_bridge` 自己的后台线程在 ≤1s 内完成断流、REMOVE、停 keepalive。
5. 改后端后的重启口径：只杀监听 8765 的 python PID（**不杀 8766 看门狗的 python**）；看门狗 10~14s 内经 WMI 拉起；轮询 `/api/ping` 恢复。重启后因无人调 `start`，不会自动建虚拟屏。
6. 日志：各模块异常/状态迁移用 `print("[模块名] ...", file=sys.stderr, flush=True)`（`monitor_service` 已把 stderr 重定向进 `service.log`）；严禁在日志里打绝对路径白名单/大段 traceback 到 HTTP 响应。
7. **方法不匹配（Q13 裁决：不强求 405）**：`pc_agent` 对未命中的 GET 回 404 `text/plain`、对未命中的 POST 回 404 JSON。作为可选优化，各模块可在 `handle_get`/`handle_post` 内对被错误方法访问的自有路径回 **405 JSON** `{"ok":false,"error":"method not allowed"}`（如 GET `/api/input`、POST `/screen.mjpg`）；**不做也可接受**——返回 404 即通过验收，不得因此抛 500；门下省/刑部不按 405 判负（但响应若为 JSON 须为 `{"ok":false,"error":"..."}`）。

## 3. 平板端三页状态机与生命周期

### 3.1 页面、手势与控件

| 页 | 内容 | 进入 P1 | 离开 | 说明 |
|---|---|---|---|---|
| P0 监控 | 原 `#app` 原样（字段 id/布局/断连遮罩不动） | 任意位置左滑 `dx<-50 且 |dx|>|dy|*1.4`；调试：键盘 →/鼠标拖拽（非交互区域） | — | 进入 P1 后暂停 P0 的 canvas rAF | 
| P1 副屏 | 黑底全屏 `img` (`object-fit:contain`) + 顶部控制条 + 左右缘手势区 | — | 右滑起点在左缘 28px 内 → P0；左滑起点在右缘 28px 内 → P2；控制条「◀ 监控」→P0；「⋮ 菜单」：重连 / 停止副屏 / 返回 P0；页码点 P0/P2 | 控制条常驻或自动淡出（淡出后轻触顶部 44px 唤出；唤出层不吞画面触摸）；状态文字 `SECOND SCREEN · WxH · fps` 的 fps 优先取 `status.fps_actual`；**触摸时在触点画淡色光圈**（非阻塞、约 1.5s 淡出，Q8 裁决） |
| P2 天气+软件 | 左天气卡 / 右软件网格（`PC 软件 · 一点即开`） | 任意位置右滑 → P1；返回 P1 按钮；页码点 P1 | 进入拉 `/api/weather`、`/api/apps`；停留 P2 时天气每 5min 刷新；无横向滚动 | 右上页码点：P0 不显示（保持 P0 像素一致），P1/P2 显示 |

- 手势判定统一：`pointerdown` 记起点/时间；`pointermove` 若 `|dx|>|dy|*1.4 且 |dx|>50` 触发一次翻页（带 0.35s 过渡，`translateX(-N*100vw)`）；垂直分量更大的手势不翻页（P2 软件网格正常纵向滚动）。翻页判定与业务触摸互斥：在 P1 画面区，仅有**起始于边缘 28px 带内且横向**的手势被导航拦截，其余全部进触摸输入；起始于边缘带内的点击仍按 tap 处理。
- 调试参数：`/?page=0|1|2` 仅作 PC 浏览器/调试入口（WebView 固定加载 `/`，不改 App）。`page=1` 时加载完成即走"进入 P1"流程（start→拉流→失败降级）；非法值按 0。键盘 ←/→ 切页（P1 内不影响输入）。
- 全局断连（不变，三页通用）：`/api/stats` 连续 2 次失败（每次 2s 超时）→ `onLost`：遮罩置顶（z-index 高于三页与所有浮层）+ 2.4s 后 `Android.exit()`；页面切换/翻页**不**重建或重置 `/api/stats` 轮询定时器。

### 3.2 页面状态机（单页应用内）

```
                 ┌────────────────────────── 断连(onLost): 任意页 → 遮罩 → 2.4s → exit ─┐
                 ▼                                                                          │
   [BOOT]──/api/stats ok──► P0 ──左滑/→──► P1:ENTERING ──start ok──► P1:STREAMING           │
                              ▲                │  │                     │  │                │
                              │                │  └start fail/超时──► P1:ERROR(未就绪卡)   │
                              │                │                        │  └img error/8s 无首帧─► P1:ERROR
                              │                │                        ├─离开P1(右滑/◀监控)─► P0: 停流(移 src/连接断)
                              │                │                        └─右缘左滑/页码────► P2: 停流, 虚拟屏保留
                              └── ◀监控/菜单返回/右滑 ── P2 ◄──────────────┘
                                                    P2 ──右滑/返回按钮/页码──► P1:ENTERING(重新 start+加载流)
```

动作定义：
- **进入 P1**：`POST /api/screen/start` → `ok:true` 后 `img.src="/screen.mjpg?t="+Date.now()`，启 8s 首帧计时（`img.onload` 或首帧解码即清除）；`start` 返回 `ok:false` / HTTP 非 2xx / 网络异常 / 计时器到点 / `img.onerror` → **P1:ERROR**：赛博风卡片「副屏未就绪」+ `error` 中文原因（超时给"画面未响应"）+「重试」（重新走进入 P1，最多自动重试 1 次后再失败只留手动重试）+「返回监控」。任何情况不白屏、不卡死；P0 的 `/api/stats` 轮询照常。
- **离开 P1**（去 P0 或 P2）：`img.onerror=null; img.src=""; img.removeAttribute("src")` 断开 MJPEG，清除触摸状态（若处于 down 未 up，先补发 `up` 再断，避免鼠标粘键），**不调 stop**，虚拟屏保留。
- **重连**（菜单）：等同 离开 P1→进入 P1（先断流再 start，幂等复用虚拟屏）。
- **停止副屏**（菜单）：先断流 → `POST /api/screen/stop` → 显示 P1:ERROR 变体「副屏已停止 · 点击重新开启」。
- **进入 P2**：并行发起 `/api/weather`（`AbortController` 12s 超时）与 `/api/apps`（8s 超时）；失败各显占位（「天气暂不可用」/「软件列表暂不可用 · 重试」），不破版；点 tile → 防连点（请求中整卡禁用）→ `POST /api/launch {id}` → toast `已打开 · 名称` 或错误 toast；图标 `onerror` → 首字渐变徽标。
- **触摸→输入**（P1 画面区，仅 `img` 内容矩形内；含黑边区域的触点直接忽略）：`pointerdown` 起 550ms 长按定时；移动累计 >6px 且未到 550ms → 进入拖拽：立即 `down`，之后 move 事件 ≥25ms 节流发 `move`，`pointerup` 发 `up`；未移动未到 550ms 抬起 → `tap`；到 550ms 未移动 → `tap button:"right"`（触觉反馈可选 `navigator.vibrate(10)` 不依赖）；双指 `pointermove` 纵向 → 累计 dy，约 40px 发一次 `wheel`（手指上滑 dy>0，即内容向上=向下滚），分次发送；所有请求 `keepalive:true`、失败静默（`catch(()=>{})`）。坐标换算：`u=(clientX-rect.left)/rect.width, v=(clientY-rect.top)/rect.height`，仅 `0≤u,v≤1` 才发送。

### 3.3 插拔与生命周期表

| 事件 | 触发方 | 电脑侧动作 | 平板侧表现 |
|---|---|---|---|
| 插入/连接平板 | adb `device` 状态（1.5s 轮询） | `ensure_reverse`+唤醒+去锁屏+`am start`；`connected` 变化 → `on_device(True)`（**不**加虚拟屏） | App 打开加载 `/` → P0；P1 不进入则不产生虚拟屏 |
| 首次进入 P1 | 平板 JS | `start`：驱动探测→ADD→keepalive 线程→校验主屏未变且新屏在右→起采集（≤~2s） | 成功则显示流；失败进 P1:ERROR 卡片 |
| 离开 P1 → P2/P0 | 平板 JS | 客户端断开 `/screen.mjpg` → `viewers--`；采集暂停（见 Q5），虚拟屏与 keepalive 保留 | 无流；P0/P2 正常；P1 不再占带宽 |
| 再次进入 P1 | 平板 JS | `start` 幂等：复用虚拟屏+恢复采集 | 重新加载流 |
| 菜单「停止副屏」 | 平板 JS | `stop`：断流→停采集→REMOVE→停 keepalive→释放句柄 | P1:ERROR「副屏已停止」，可重新开启 |
| 拔出平板 | adb `device` 消失/非 device | 1.5s 内 `on_device(False)`：断所有 mjpg 流、停采集、REMOVE、停 keepalive → 系统回到单屏（`SM_CMONITORS`=1，与基线一致） | （设备侧）拔线前 `/api/stats` 失败 → 遮罩 → 2.4s `Android.exit()` |
| 再次插入 | adb 重新 `device` | `known` 已清空 → 重新 `launch_dashboard`；`on_device(True)` | 重新开 App → P0；进入 P1 再 ADD |
| 服务崩溃/被杀 | 看门狗 10~14s 后 WMI 拉起 | 进程死亡 → keepalive 停 → **驱动自动移除**虚拟屏（自愈回单屏）；新进程无残留状态，等前端重新 `start` | 期间 `/api/stats` 失败 → 遮罩退出；重启后需重新插线/手动开 App |
| adb reverse 丢失（设备仍连着） | monitor_service 每轮 `ensure_reverse` | 自动重建 `tcp:8765` | 断开期间 App 已遮罩退出；重建后不自动再拉 App（见 Q11） |
| 驱动未安装 | 用户/环境 | `status`→`ok:false, driver_installed:false`；`start`→HTTP 200 `ok:false` | P1:ERROR 卡片「虚拟显示驱动未安装」；P0/P2 完全正常 |

## 4. 虚拟屏与采集推流参数

### 4.1 模式选择（工部）

- 优先 **1920×1200@60（16:10，与平板等比、零黑边）**；ADD 后等待拓扑稳定（≤1.5s，轮询 `GetSystemMetrics(SM_CMONITORS)`/`EnumDisplayMonitors`），若新显示器尺寸不等于请求或新屏不在主屏右侧 → 尝试 `ChangeDisplaySettingsEx` **仅对虚拟屏** 设位置 `(primary.right, primary.top)`/模式（flags=0 不写注册表）；仍失败/不支持 → REMOVE 后依次降级 **2560×1600@60** → **1920×1080@60**（16:9，前端 `contain` 上下留黑边，需与礼部确认，见 Q6）。`status` 如实回报实际 `width/height/mode/rect`。
- **主屏保护**：ADD 前快照 `(SM_CMONITORS, 主屏矩形 GetMonitorInfo(MonitorFromPoint(0,0)), 主屏当前模式 EnumDisplaySettings(ENUM_CURRENT_SETTINGS))`；ADD 后复核三者任一变化 → 立即 REMOVE 并返回错误「虚拟屏已回滚：主屏状态发生变化」。永远不对主屏调用 `ChangeDisplaySettingsEx`。
- 只管理**自己 ADD 得到的 HANDLE**（会话内列表）；`stop`/`on_device(False)` 只 REMOVE 这些句柄；不碰 Parsec 官方 App 或其他进程的虚拟屏。IOCTL 码/设备接口 GUID 以 `nomi-san/parsec-vdd` 的 `parsec-vdd.h` 为准（工部以实测校准，本文件不抄常量）。
- 心跳：独立线程 ~100ms 一次 PING，异常仅记日志不退出线程；REMOVE 后立刻停；进程死亡自然停 → 驱动超时自动移除。
- 定位：用 `EnumDisplayMonitors`+`GetMonitorInfo` 列出全部显示器矩形，新屏 = 不在基线集合里的那个（重入时用自己缓存的 rect，并复核仍存在）。采集与触摸映射都用**这个实测矩形**，不假设位置。

### 4.2 采集与编码（工部）

| 项 | 取值 | 说明 |
|---|---|---|
| 采集对象 | 虚拟显示器（枚举匹配其矩形/`device_idx`） | `dxcam 0.3.0`：每次 `start` 重新枚举设备与输出（VDD 可能在独立 DXGI adapter，`device_idx` 未必为 0；**禁止硬编码 `output_idx=0`**）；无 `NEXUS_SCREEN_FALLBACK=1` 时绝不回退主屏 |
| 输出分辨率 | 长边 1600：1920×1200→**1600×1000**；2560×1600→1600×1000；1920×1080→1600×900 | 降采样用 PIL `Image.resize(BILINEAR)` 或等价 numpy 双线性；保持与虚拟屏同比例 |
| 编码 | JPEG，`quality=70`（65~75），4:2:0，非渐进、非 optimize | 单线程编码；PIL 直接 encode 到内存 buffer |
| 帧率 | 目标 **20fps**（18~25）；内容不变时降频到 5fps 发重复保活帧 | 帧内容对比：降采样小图（如 160×100）字节/均值差判定；无变化不重编码（重发上一帧 JPEG） |
| 推流 | 每 viewer 一个 handler 线程；共享"最新已编码帧 + 序号"；新 viewer 立即拿最新帧；`--nexusframe` 边界、`Content-Type/Length`、flush、`Connection: close`、`h.close_connection=True` | 并发支持 2，上限 4（第 5 个 503，见 Q12）；断开/异常即退出线程并 `viewers--`；`viewers==0` 暂停采集（释放相机，见 Q5） |
| 未 start 失败 | 503 + JSON 错误说明（非 multipart） | `NEXUS_SCREEN_FALLBACK=1` 才可主屏回退，且 `status` 如实标 `fallback` |

**带宽/性能估算**（用于验收/排查，不是硬指标）：
- 帧大小：纯桌面/文字 60~180KB；图片/视频/游戏类内容 250~400KB；按均值 150KB 估。20fps → **约 3MB/s ≈ 24Mbps**；复杂画面峰值 8~10MB/s（短时）。USB `adb` 隧道实测约 15~35MB/s，余量 ≥3×；USB2.0 数据线或经 Wi-Fi adb 时需压到 15fps。
- 无线/传输单帧延迟 ≈ 150KB ÷ 15MB/s ≈ 10ms；端到端延迟预算：采集 8ms + 降采样 5ms + 编码 10~15ms + 传输 10ms + 平板解码/绘制 30~50ms ≈ **70~100ms**（目标 <150ms）。
- 电脑 CPU：采集拷贝（1920×1200 RGBA ≈ 9MB/帧×20 ≈ 180MB/s）+ 编码 ~10~15ms/帧 → 约占 1 个逻辑核的 25~45%（8 核机器 ~4~6%）。自适应：连续 30 帧编码耗时 >45ms → 目标帧率降 15；<25ms 恢复 20。
- 平板：1600×1000 JPEG 解码 ~10~20ms/帧，20fps 约 20~40% 单大核；长时间 P1 发热/耗电明显（估 1h 约 10~20% 电量，实测为准）→ 无 viewer 立刻停采集；P0 canvas 离开即暂停；P2 动画克制。

### 4.3 输入注入（工部，摘要）

- 校验顺序：`Content-Length > 4096` 或 `len(body) > 4096` → 400 `{"ok":false,"error":"body too large"}`；`json.loads`（UTF-8, 失败→400）；`body` 必须是 dict；`t ∈ {tap,down,move,up,wheel}` 否则 400；`x,y` 必须 `int/float` 且非 `bool`、有限（NaN/inf)→400，数值 clamp 到 `[0,1]`；`button ∈ {"left","right"}`（缺省 left，其它→400）；`dy` 必须 `int`（非 bool），clamp `[-1200,1200]`。
- 正常路径：`px = round(rect.left + x*rect.width)`, `py = round(rect.top + y*rect.height)`，再 clamp 到 `[rect.left, rect.right-1]×[rect.top, rect.bottom-1]`；`mx = round((px - vx) * 65535 / (vw - 1))`（`vx,vy,vw,vh` = 虚拟桌面 `SM_XVIRTUALSCREEN…`，DPI 感知后为物理像素）；`SendInput` 结构 `INPUT_MOUSE`，坐标事件带 `MOUSEEVENTF_MOVE|MOUSEEVENTF_ABSOLUTE|MOUSEEVENTF_VIRTUALDESK`；tap = move → leftdown → leftup（down/up 间 15ms）；wheel：move + `MOUSEEVENTF_WHEEL`，`mouseData = dy`（正=向上滚）。服务端维护按下状态仅用于日志/粘键防护：`on_device(False)`/`stop` 时如仍有未抬起按键补发 up。
- 未就绪时 `/api/input`：见 §4.4（**HTTP 409** `{"ok":false,"error":"副屏未就绪"}`，不抛 500、不写栈）。未知路径仍 404。全程不启动子进程、不拼命令行。无 `SendInput` 返回 0 时打日志并把 `GetLastError` 写 stderr，返回 200 `{"ok":false,"error":"input inject failed"}` 不抛异常。

### 4.4 `/api/input` 服务端状态与异常返回码表（工部）

服务端状态（`screen_bridge` 模块内，受同一把锁保护）：`active`（虚拟屏已 ADD 且采集/流管线就绪，等价 `status.active`）、`pressed = {left:false, right:false}`、`last_input_ts`（最近一次有效输入时间，用于粘键兜底）。处理顺序与返回码（全部 UTF-8 JSON、`Cache-Control: no-store`，任何分支不抛 500）：

| 序 | 条件 | HTTP | body |
|---|---|---|---|
| 1 | `Content-Length` 非法或 `len(body) > 4096` | 413 | `{"ok":false,"error":"body too large"}`（空 body 归第 3 行 400） |
| 2 | `active == false`（未 start / 已 stop / `on_device(False)` 后 / 启动失败 / 采集异常自动拆除） | **409** | `{"ok":false,"error":"副屏未就绪"}` |
| 3 | `body` 非 UTF-8 或非 JSON、或顶层不是 object | 400 | `{"ok":false,"error":"bad json"}` |
| 4 | `t` 缺失或 ∉ `{tap,down,move,up,wheel}` | 400 | `{"ok":false,"error":"unknown input type"}` |
| 5 | 字段校验失败（任一）：`x`/`y` 缺失或非有限数（`int/float` 且非 `bool`；字符串、`null`、`NaN`、`Inf` 均拒）；`button` 非 `"left"|"right"`（缺省按 `"left"`）；`wheel` 的 `dy` 缺失或非整数（`int` 非 `bool`，浮点/字符串拒） | 400 | `{"ok":false,"error":"<字段说明>"}` |
| 6 | 数值越界但类型合法 | — | 不报错：`x,y` clamp 到 `[0,1]`；`dy` clamp 到 `[-1200,1200]`；映射后像素再 clamp 在虚拟屏矩形内 |
| 7 | `SendInput` 返回 0 | 200 | `{"ok":false,"error":"input inject failed"}`（日志打 `GetLastError`） |
| 8 | 成功（含 `dy==0` 的 wheel 空操作） | 200 | `{"ok":true}` |
| 9 | 方法错误（GET `/api/input`） | 405 或 404 | 405 JSON `{"ok":false,"error":"method not allowed"}` 为可选优化；直接 404 亦可接受（Q13 裁决，不判负）；不得 500 |

各 `t` 的状态迁移与兜底：

| t | 必填 | 行为 | `pressed` 迁移 |
|---|---|---|---|
| `tap` | `x,y`（`button` 可选） | 移动到点 → 对应键 down → 15ms → up（单请求内完成） | 发送后该键恒为 `false` |
| `down` | `x,y`（`button` 可选，缺省 left） | 移动 → down；若该键已为 `true`，先补发 up 再 down（防重复 down 粘键） | `pressed[b]=true` |
| `move` | `x,y` | 绝对移动（按住键期间即拖拽；无按键时为悬停移动） | 不变 |
| `up` | `x,y`（`button` 可选） | 移动到点 → 无论此前状态都发送 up（幂等） | `pressed[b]=false` |
| `wheel` | `x,y,dy` | 移动到点 → wheel，`mouseData=dy`（正=向上）；`dy==0` 仅移动不换行 | 不变 |

- 每次成功/失败请求（除 413/409 外）更新 `last_input_ts`。
- **强制释放兜底（三层）**：① 前端：离开 P1、`pointercancel`、`pointerup`、`blur`、`visibilitychange(hidden)` 时若本地处于按下状态必补发 `up`（礼部）；② 后端拆除：`stop`、`on_device(False)`、采集异常自动拆除、`start` 重建前，在 teardown 线程里对 `pressed` 为 `true` 的键逐个发送 `SendInput(up)` 并清 `pressed`（工部）；③ 后端粘键定时器：由 **VDD keepalive 线程**每 ~1s 顺带检查（active 期间该线程恒在跑，**不依赖采集线程是否处于休眠**，门下省 G2），若 `pressed` 任一为 `true` 且 `now - last_input_ts > 30s` → 强制发 up 并清状态、写日志（工部）。
- 并发：同一把模块锁串行化"校验→SendInput→更新 `pressed`"；不做队列堆积，限速 ≤200 事件/s（超出直接 200 `{"ok":true}` 丢弃并计数日志，不报错）。
- 坐标映射同 §4.3；`active` 检查在解析 JSON 之前（409 优先于 400，防止未就绪时的任何探测差异）。

### 4.5 `status` 字段语义与状态取值表（工部；回应门下省 §1.1-1 与 R1）

字段语义（唯一口径，写入 `screen_bridge.py` 顶部注释）：
- `supported`：**平台能力**——Windows 10 1903+ x64（IddCx）可承载 VDD 方案为 `true`，与驱动是否已装无关。
- `driver_installed`：**实测**——能 `CreateFile` 打开 VDD 设备接口（打开失败/不存在 → `false`）。
- `active`：**实测**——本服务当前已 ADD 成功 ≥1 块虚拟屏且采集/推流管线处于运行态（0 viewer 暂停出帧的待命态仍为 `true`）。
- `ok`：**API/驱动可用** = `supported && driver_installed`（与 `active` 无关；`start` 的 `ok` 例外——表示"已就绪"= `active:true`）。
- `fps`：采集**目标**帧率（active 时固定 20，否则 0）；追加字段 `fps_actual`：最近 5s 实际出帧均值（四舍五入，静态桌面可能 ≤5，无帧 0）；追加字段 `capturing`：当前是否正在出帧（有 viewer 且采集正常）。**P1 控制条显示优先用 `fps_actual`**（取不到/为 0 时回退 `fps`）。
- `width/height/mode/driver/viewers/error`：`width/height/mode/driver` 须为实测（`driver` 取 `"parsec-vdd"` 或 `null`；`mode` 为实际显示器模式字符串如 `"1920x1200@60"`，未激活为 `null`）；`viewers` 为当前 mjpg 连接数；`error` 正常为 `null`，否则中文原因。
- 追加字段（见 Q3，均只增不改）：`rect:[left,top,width,height]`（实测虚拟屏桌面矩形，未激活 `null`）、`position_ok`（新屏位于主屏右侧且主屏未变，未激活 `null`）。

| # | 状态 | supported | driver_installed | active | ok | width×height / fps / mode / viewers | error |
|---|---|---|---|---|---|---|---|
| S0 | 平台不支持（非 Win10 1903+ x64） | false | false | false | false | 0×0 / 0 / null / 0 | `"当前系统不支持虚拟显示器"` |
| S1 | 无驱动（未安装/接口打不开） | true | false | false | **false** | 0×0 / 0 / null / 0 | `"虚拟显示驱动未安装"` |
| S2 | 有驱动未启动（含服务刚重启、`on_device(False)` 拆除后、`stop` 后） | true | true | false | **true** | 0×0 / 0 / null / 0 | null |
| S3 | 已启动·0 viewer（离开 P1 后待命，采集暂停、虚拟屏保留） | true | true | true | true | 实测（如 1920×1200）/ 20 / 实测 mode / 0；追加：`capturing:false, fps_actual:0`，`rect` 仍为实测 | null |
| S4 | 已启动·1~2 viewer（采集中） | true | true | true | true | 实测 / 20 / 实测 mode / 1 或 2 | null |
| S5 | 启动失败已回滚（ADD 失败或主屏变化被回滚） | true | true | false | true | 0×0 / 0 / null / 0 | 中文原因（如 `"虚拟屏已回滚：主屏状态发生变化"`） |
| S6 | 采集异常自动拆除后 | true | true | false | true | 0×0 / 0 / null / 0 | 中文原因（如 `"采集持续失败，已移除副屏"`） |

接口返回口径：
- `GET /api/screen/status` → 一律 HTTP 200，body 为对应状态行（S0~S6 均不 500）。S1 的 `ok:false` 必须伴随中文 `error`。
- `POST /api/screen/start`：成功/幂等复用 → HTTP 200 `ok:true, active:true` + S3/S4 实测字段；S0/S1 → HTTP 200 `{"ok":false,"supported":false|true,"driver_installed":false,"active":false,"error":"..."}`；ADD 失败/主屏变化回滚 → HTTP 200 `ok:false, active:false, error:"..."`（S5，主屏未变）；已 active 时重复调用不再 ADD（幂等，直接返回实测 status，`viewers` 不变）。
- `POST /api/screen/stop`：**幂等**——已启动或未启动/已 stop/`on_device(False)` 后调用都 → HTTP 200 `{"ok":true,"active":false,...S2 status}`；只 REMOVE 本服务自己 ADD 的 HANDLE 列表内的显示器，不触碰其它进程/Parsec 官方 App 的虚拟屏；REMOVE 失败也返回 `ok:true, active:false` 并记日志（句柄已失效等同移除）。
- `GET /screen.mjpg`：未 active 时内部先尝试 `start`；成功则进入 multipart 流（S4，`viewers+1`）；失败/被回滚 → **503** + `Content-Type: application/json` + `{"ok":false,"error":"..."}`（非 multipart，见 A3.5）；`viewers` 已达上限 4 → 503 `{"ok":false,"error":"viewer limit reached"}`；主动断开/异常退出 → `finally` 里 `viewers--` 并关闭连接。

### 4.6 线程与生命周期清单（回应门下省 §1.1-2 与 R3）

所有后台线程 `daemon=True`，单实例（模块内锁+标志/Event），启动前若已有旧线程先停旧再起；`stop`/`on_device(False)` 只发事件唤醒，由各线程/拆除线程自行退出，`on_device` 本身 ≤50ms 返回。

| 线程 | 归属 | 启动时机 | 循环/等待 | 退出与回收条件 | 异常处理 |
|---|---|---|---|---|---|
| adb 主循环（既有） | 兵部 `monitor_service` | 进程启动 | 1.5s 轮询，每 60s 心跳日志 | 进程结束 | 已有 try/except 写日志；`notify_ext_device` 已包异常 |
| VDD keepalive | 工部 `screen_bridge` | `start` 成功 ADD 后（立即起，不等 viewer） | `WaitEvent(stop, 0.1s)` 超时即发一次 PING；每 ~1s 顺带执行粘键超时检查（§4.4 ③，独立于采集是否休眠） | `stop`/`on_device(False)`/自动拆除：REMOVE 完成即 `set` 停止事件并 `join(1s)`；`start` 重入不重复起 | PING 失败仅记日志；连续 10 次（~1s）失败 → 触发内部 teardown（REMOVE、清 active、置 error） |
| 采集·编码 | 工部 `screen_bridge` | `start` 成功且拓扑校验通过后起（管线就绪即 active）；相机在首 viewer 需要时打开 | `viewers>0`：全速 `grab`→降采样→（变化才）JPEG；`viewers==0`：条件等待（不 grab、可选关相机）；每帧更新 `fps_actual` | `stop`/`on_device(False)`/teardown/start 重建：置 stop 事件 + `join(2s)` → 释放 dxcam camera | 单帧异常记日志继续；连续异常 >5s → 自动 teardown（REMOVE、active=false、error="采集持续失败，已移除副屏"），供 P1 降级卡触发 |
| MJPEG viewer（**在 `ThreadingHTTPServer` 请求线程内运行**，每连接 1 个，daemon，门下省 G1） | 工部 `screen_bridge` | 客户端请求 `/screen.mjpg` | 取最新帧写 `h.wfile`+`flush`；无新帧时等帧事件（≤0.2s）并检查退出事件 | 客户端断开（BrokenPipe/Reset/写超时 2s）、`stop`/`on_device(False)`/teardown/采集异常：`try/finally` 中 `viewers--`（只减一次）、`h.close_connection=True`、退出循环；在流中的客户端随拆除 2s 内被断开 | 全部 try/except 兜底不外抛；退出路径幂等 |
| 输入处理 | 工部 `screen_bridge` | 无独立线程（`/api/input` 请求线程内同步） | — | — | 所有异常转 JSON 错误码（§4.4） |
| 天气·定位 worker | 户部 `weather_api` | 首次 `/api/weather` 请求懒启动（单例）；之后 TTL 15min 到期由请求触发后台刷新 | 任务队列/事件：每轮先定位（仅进程生命周期一次；成功永久缓存，失败→北京并记 5min 后可重试）→ 请求 open-meteo（connect 3.5s / read 6s）→ 写缓存（`updated`、`stale=false`），失败保留旧缓存并标 `stale:true` | 常驻 daemon，无 stop；随进程退出；不随请求重复创建（锁+`_worker_started`）| 全部异常捕获：写 `stderr`，结果 `ok:false`（有旧缓存则旧值+`stale:true`）；不抛 500 |
| 应用清单·图标 | 吏部 `app_launcher` | 首次 `/api/apps` 同步扫描（<3s），缓存 5min；过期后下一次请求触发**单**后台刷新线程（daemon，`join` 不阻塞请求：先返回旧清单） | 扫描→写缓存→线程结束（不做常驻循环） | 线程自然结束；同一时刻最多 1 个刷新线程 | 扫描异常保留旧缓存并记日志；图标提取失败 404；内存图标缓存 LRU 上限 200 项（R3） |
| 看门狗（独立进程，既有） | 兵部 | 登录自启 | 2s 巡检 | — | 不改 |

- 不残留约束（A10.5）：任何 `stop`/`on_device(False)` 返回后 ≤2.5s 内：keepalive/采集/viewer 线程全部退出（`threading.enumerate()` 无新增残留）、camera 与设备句柄关闭、`viewers==0`、`active==false`、无残留虚拟屏；连续进出 P1 10 次线程数与内存不单调上升。

## 5. 任务矩阵与联调顺序

| 角色（归属） | 负责文件（唯一可改） | 交付物 | 依赖 | 自测口径 | 对应验收 |
|---|---|---|---|---|---|
| 尚书省 team-lead | `pc_agent.py`、`pc_ext.py`、`CONTRACT.md` | 触发 UAC 装驱动、服务重启、总装联调、裁决 §7、终验汇报 | 工部的 `monitor/vdd/` 安装脚本与通知 | `/api/ping` 正常、重启口径（只杀 8765 监听 PID）、A 项汇总 | A1.1–A1.3、A9.1、A10.2、A10.7、终验 |
| 中书省 | `docs/SPEC.md` | 本方案（§4.4 返回码表、§4.5 状态表、§4.6 线程模型）、§7 问题清单 | CONTRACT | — | 支撑 A1–A10 口径统一 |
| 门下省 | `docs/REVIEW.md` | 评审结论+整改项；对照 CONTRACT/SPEC 审六部交付（含 R1–R8 落实核查） | 六部文件 | `docs/baseline_p0_dashboard.html` 基线对照（40 个 id） | A1.3–A1.5、A10.3–A10.6、R1–R8 逐项 |
| 工部 | `screen_bridge.py`、`vdd_ctl.py`、`monitor/vdd/`（下载与静默安装脚本、校验），可加 `monitor/vdd/screen_probe.py` | 驱动安装包+脚本；VDD 控制/采集推流/输入注入；心跳与主屏保护回滚；§4.4/§4.5/§4.6 | 驱动安装（尚书省触发）后才能做真实屏 E2E；未装前先做接口、无驱动降级（S1）、输入校验 | `/api/screen/status` 六态取值（S1–S6）；`start→stop` 幂等；拓扑回滚验证；`screen_probe.py` 实测 fps/帧大小/点击命中（桌面图标位置验证）；拖拽后强制释放 | A3.1–A3.8、A4.1–A4.5、A5.1–A5.4、A6.2–A6.5、A9.3–A9.7 |
| 礼部 | `dashboard.html`（改动前原文已由门下省存 `docs/baseline_p0_dashboard.html`，可另留副本） | 三页滑动、P1 流/触摸/降级/控制条/**触点淡色光圈（Q8）**/离开补发 up、P2 天气卡+软件网格、全部文本转义/无外链 | 接口按 CONTRACT 并行开发；真实联调依赖工部/户部/吏部 | 桌面浏览器 2560×1600 与平板实测；`?page=0|1|2`；断连遮罩三页通用；P0 40 个 id 全在；P1 图像实际显示矩形归一化；控制条 fps 优先显示 `fps_actual` | A1.4–A1.7、A2.1–A2.6、A3.6、A3.8、A4.2–A4.4、A4.6–A4.7、A7.8、A8.6 |
| 吏部 | `app_launcher.py`（缓存 `monitor/cache/icons/`） | `/api/apps`、`/api/app/icon`（`^[0-9a-f]{8}$` 校验+LRU≤200）、`/api/launch`（仅白名单 id，多余字段忽略） | 无（独立） | 本机 ≥10 个软件、≤80、噪声过滤、图标 PNG 48/64、启动 3 个不同软件真实生效、`../` 类 id→404、坏 JSON→400 | A7.1–A7.7、A9.1–A9.2、A9.6、A9.9 |
| 户部 | `weather_api.py` | `/api/weather`（实时+4 日+中文映射+15min 缓存/stale；单例 worker，定位仅一次，ip-api 5s、失败→北京，`trust_env=False`） | 无（独立，外网） | 真实城市/温度合理；`daily` 4 条且 WMO 未覆盖码→`未知`/`cloud`；断网/超时 5s 内回落北京或旧缓存+`stale:true`；`NEXUS_CITY_*` 覆盖生效；不抛 500 | A8.1–A8.5、A8.7、A9.1 |
| 兵部 | `monitor_service.py`、`tests/link_check.py` | 联动验证：reverse 重建、`on_device` 时序（`connected != was_connected` 才通知）、拔插回收、2 并发 viewer、断流 viewers 归零、`/` 200；**Q11：`ensure_reverse` 判定映射曾被重建时补一次 `launch_dashboard`（`am start`，节流 ≥3s，避免每轮重复拉 App）**；发现他部缺陷→SendMessage 通知并抄送 team-lead | 工部/礼部落位后做全量；之前先写框架与既有接口项 | `link_check.py` 全绿并附日志；`monitor_service.py` diff 仅限连接联动/日志 | A6.1、A6.3–A6.6、A9.7、A10.2、A10.5 |
| 刑部 | `tests/qa_suite.py`、`docs/QA_REPORT.md` | 独立验收 A1–A10 + 安全矩阵（§8 表 + 门下省 R1–R8）+ 日志无持续 traceback + 资源稳定性（进出 P1 10 次） | 全部交付后跑全量 | 报告逐项附证据（命令/输出/抓帧/日志片段）；测量条件注明（动态场景测 fps，静态允许 ≤5fps 保活） | A1–A10 全部（独立复验） |

联调顺序（依赖驱动安装，尽量并行）：
1. **T0 并行开发（驱动未装）**：工部（vdd_ctl、无驱动路径、输入校验、采集骨架）‖ 吏部 ‖ 户部 ‖ 礼部（三页骨架+降级卡）‖ 兵部（link_check 既有项）‖ 刑部（qa_suite 骨架）。
2. **T1 装驱动（关键路径）**：工部备好 `monitor/vdd/` 脚本+校验值 → SendMessage 通知 team-lead → **尚书省触发 UAC 安装** → 装完回报（是否需重启）。期间其他人不停工。
3. **T2 工部 E2E**：重启服务 → `status`（driver_installed:true）→ `start` → 确认 `SM_CMONITORS=2`、主屏未变、虚拟屏在右 → `screen_probe.py` 验 `/screen.mjpg` fps/首帧/断开后 viewers=0 → 验 `/api/input` 命中 → `stop` 后恢复单屏。完成后 SendMessage 通知礼部、兵部、team-lead。
4. **T3 礼部联调**：平板（或桌面 Chrome 同视口）走 P0→P1→P2 全流程；P1 触摸/拖拽/右键/滚轮实测；P2 接吏部/户部。
5. **T4 兵部全量 `link_check.py`**：拔插回收、2 并发、viewers 归零、`/`200。
6. **T5 刑部 `qa_suite.py` + QA_REPORT**；门下省 `REVIEW.md` 评审；尚书省按 A1–A10 终验汇报。

## 6. 风险清单与回滚预案

| # | 风险 | 征兆 | 预防/缓解 | 回滚/恢复 |
|---|---|---|---|---|
| R1 | **DPI 缩放坐标偏移**（本机 125%：unaware 读到 1536×864，实际 1920×1080） | 画面正常但点击命中偏左上/比例错；滚轮落点不对 | `screen_bridge` 启动首次使用时声明 Per-Monitor-V2 DPI 感知；用「虚拟桌面尺寸 == 主屏宽度+虚拟屏宽度」自检，不符则打日志并拒绝输入 | 自检失败时 `/api/input` 返回 `ok:false` 并提示；修 DPI 声明后重启服务 |
| R2 | **虚拟屏影响主屏**（分辨率/主屏身份变化、任务栏/壁纸变化、窗口乱窜） | 主屏黑一下、分辨率变 1536×864、主屏变 2 号 | ADD 前后快照复核（§4.1），异常立刻 REMOVE；绝不改主屏设置；位置调整只针对虚拟屏 | 自动回滚；手动：`Win+P`→仅电脑屏幕；`Win+Ctrl+Shift+B` 重置显示驱动；拔线触发 `on_device(False)` |
| R3 | **驱动安装失败/不兼容**（HVCI/内存完整性、系统版本、下载被拦、UAC 取消） | 安装脚本非 0 退出；`driver_installed:false` | 先备 0.41.0.0，备选 0.38/0.45；校验哈希；脚本幂等（已装则跳过）；失败不重试轰炸 | 整体降级：P0/P2 全功能，P1 仅「未就绪」卡片；`NEXUS_SCREEN_FALLBACK=1` 仅调试；不满足 A3/A5 时由尚书省向用户说明 |
| R4 | **蓝屏/黑屏** | 添加虚拟屏瞬间 BSOD/主屏全黑 | 概率低（已签名 IddCx）；只在用户进入 P1 时才 ADD；一次只 ADD 一块 | 重启（驱动不持久化，重启后自然单屏）；反复出现：安全模式设备管理器卸载 "Parsec Virtual Display Adapter"；放弃驱动方案走 R3 降级 |
| R5 | **心跳丢失→画面突然消失** | P1 画面冻住/流断，但 `/api/stats` 仍通（不触发退出遮罩） | keepalive 线程独立且异常不断；线程死亡检测→自动重启 keepalive 或整体重建 | P1 `img error`/ watchdog → P1:ERROR「画面中断」+「重试」；重试走 `start` 幂等重建 |
| R6 | **进程死亡/服务重启后的残留** | 服务重启后主屏上仍有一块虚拟屏 | keepalive 停→驱动自动移除；`web` 残留 0 块 | 重启服务本身即恢复；仍残留：`vdd_ctl.py remove` 或设备管理器禁用设备 |
| R7 | **流式响应异常破坏连接/线程泄漏** | service.log 有 `[pc_ext] screen_bridge GET /screen.mjpg error` 后连接挂起 | `/screen.mjpg` handler 内部 try/except 全兜底；写失败即退出并 `viewers--`；每 viewer 线程 daemon | 重启服务；兵部 link_check 校验 viewers 归零 |
| R8 | **端口占用/误杀** | 8765 被非本服务占用；把 8766 看门狗杀了 | 8765 仅监听 127.0.0.1；不引入 8080 或新端口；重启只杀 `netstat -ano | findstr :8765 LISTENING` 的 PID | 被占：查 PID 停掉占用者；误杀看门狗：重新跑 `start_monitor.py` 或计划任务恢复 |
| R9 | **性能/电量/发热** | 电脑风扇狂转；平板烫、掉电快；fps 掉到 <15 | 无 viewer 停采集；内容不变 5fps 重复帧；JPEG q70/1600 长边；编码超时自适应降帧；P0 canvas 离开暂停；P2 动画克制 | 降级到 15fps 或 1440×900；极端时 P1 仅按需刷新；提示用户避免长时间挂 P1 |
| R10 | **外网接口超时/失败**（ip-api 为 HTTP 且可能限流；open-meteo 偶发 5xx） | `/api/weather` 首次 >5~10s 或 `ok:false` | `trust_env=False`；ip-api 5s 超时失败→北京；天气 15min 缓存+后台刷新；旧缓存 `stale:true`；前端 12s AbortController + 占位卡，不阻塞 P0/P1 | 环境变量 `NEXUS_CITY_LAT/LON/NAME` 写死城市；界面显示「天气暂不可用」重试 |
| R11 | **安全**（其他本机进程/误操作） | 异常 id、畸形 body、超大 body、路径注入 | 仅 127.0.0.1+adb reverse；launch 仅白名单 id→内部路径映射（`os.startfile`），不收路径/参数；icon id 仅 `^[0-9a-f]{8}$`；input 严格类型校验+clamp+限流（≤200 事件/s 可丢弃多余）；body ≤4KB；apps 不返回真实路径；前端所有文本 `esc()`；错误响应不含栈/绝对路径 | 发现漏洞：对应接口临时返回 400/503 并热修；刑部安全用例必须全过才收 |
| R12 | **触摸体验类**（易漏） | 拖拽后鼠标"粘住"；双指误触发 tap；P1 边缘滑动与画面操作冲突 | 拖拽/右键/双指用状态机互斥，离开 P1 或 pointercancel 补发 `up`；手势判定起点在 28px 边带且满足 dx 条件才拦截；滚轮 dy 约 40px/格 | 菜单「停止副屏」/退出重进清状态 |

整体回滚预案（代码级，任意时刻可退）：
- 单模块回滚：删/改名为 `.bak` 任一扩展模块（`screen_bridge.py`/`app_launcher.py`/`weather_api.py`）→ `pc_ext` 导入失败自动忽略，其余接口与 P0 不受影响；P1/P2 对应卡片显示"未就绪/暂不可用"（礼部须保证非 JSON/404 时也不破版）→ 重启服务（杀 8765 监听 PID）。
- 前端回滚：礼部保留 `dashboard.p0.bak.html`，覆盖回 `dashboard.html` 即恢复单页 P0（无需重启后端）。
- 驱动回滚：`monitor/vdd/` 附卸载步骤（设备管理器卸载设备并删驱动，或安装包自带卸载）；不装驱动时整套系统与原状态无差异。

## 7. 待尚书省裁决（对 CONTRACT 的疑问/补充建议，不自行改 CONTRACT）

> **裁决状态（尚书省，已答复）**：Q1/Q3/Q5/Q7/Q8/Q9/Q11/Q12/Q13/Q14 **照准**（其中 Q13 改判为"不强求 405，404 亦可接受"；Q5 定为 `fps` 固定目标值 20 + `fps_actual` 实测、礼部优先显示 `fps_actual`）；Q6（1920×1080 降级走 `contain` 黑边）按礼部确认执行；Q4/Q10 按本表建议执行。下列内容保留作决策依据。

| # | 事项 | 现状/疑问 | 中书省建议（及裁决） |
|---|---|---|---|
| Q1 | `handle_get` 第三参语义 | CONTRACT 写 `qs`，`pc_ext` 实际传 `parse_qs` 后的 **dict**（变量名 `q`） | 明确"第三参是 dict，`q.get("id")[0]` 取值"；三模块统一按 dict 写 |
| Q2 | 流式异常兜底归属 | `pc_ext` 对非断连异常会再发 500，若已发响应头会二次写 | 不改 `pc_ext`，由工部在 `/screen.mjpg` 内部全兜底（本 SPEC §2 约束 2）；如尚书省愿意可在 `pc_ext` 增加已发头判断（可选） |
| Q3 | `status` 增补只读字段 | 契约字段无显示器位置信息，A5 验收（新屏在右）与坐标排查需 rect | 允许 `status` **追加** `rect:[l,t,w,h]`、`position_ok:true|false|null`、`capturing:true|false`、`fps_actual:number`（不删不改既有字段，前端忽略未知字段）；若不允许则只在 `screen_probe.py`/日志里看 |
| Q4 | 离开 P1 后虚拟屏保留多久 | 契约：离开只断流、虚拟屏保留；长时间不去 P1 会一直多一块空扩展屏 | 默认按契约保留（由「停止副屏」/拔出/服务死亡回收）；不加自动超时（若用户反馈桌面窗口跑偏，再议 N 分钟无 viewer 自动回收） |
| Q5 | 无 viewer 时采集策略与 `fps` 语义 | 契约未写 `viewers==0` 时是否采集；示例里 `fps:20` 且 `viewers:0` | **【已准】** `status.fps` 固定为目标值 20（未 active 为 0），实测放追加字段 `fps_actual`、`capturing`；`viewers==0` 时暂停出帧并释放相机（仍 `active:true`，虚拟屏保留），首个 viewer 到达 ≤300ms 内恢复出帧；礼部显示优先 `fps_actual` |
| Q6 | 16:10 降级到 1920×1080 的显示策略 | 契约要求"先与礼部确认" | `object-fit:contain` 已天然兼容任意比例：1920×1080 时采集 1600×900，P1 上下黑边不显示内容、黑边触摸不发送；请尚书省+礼部确认，以免联调时才发现 |
| Q7 | 进程 DPI 感知 | 125% 缩放下 `monitor_service` 进程现有代码不依赖物理像素；`screen_bridge` 需声明 Per-Monitor-V2 才能量到 1920×1080（实测） | 由 `screen_bridge` 首次使用时一次性声明（进程级），吏部图标提取（win32gui/PIL）不受影响；若无异议请写入 CONTRACT §2.6 备注并知会吏部 |
| Q8 | 鼠标指针不可见 | DXGI Desktop Duplication 不包含硬件指针 → P1 画面看不到光标，但点击生效 | 礼部在 P1 画面区按触点位置绘制淡色光标圈（触摸时出现、1.5s 淡出），零后端成本；验收 A4 以"点中生效"为准，不要求指针出现在流里；若要求真实指针再议后端合成 |
| Q9 | `/api/input` 异常与"未就绪"的状态码 | 契约：body ≤4KB，类型错→400；未写超限码、屏未激活与粘键兜底 | 已采纳门下省 R4 写入 §4.4：超限 **413** `{"ok":false,"error":"body too large"}`；未就绪 **409** `{"ok":false,"error":"副屏未就绪"}`（检查先于 JSON 解析）；合法但越界 clamp 不报错；`SendInput` 失败 200 `ok:false`；前端 `keepalive:true` 静默；请尚书省确认 413/409 两码 |
| Q10 | `/screen.mjpg` 并发上限 | 契约：支持并发 2 个 viewer；未写超出处理 | 上限 4，第 5 个返回 503 JSON；`viewers` 如实计数；断开必须归零 |
| Q11 | adb reverse 重建后是否自动重拉 App | `monitor_service` 只在"新设备"时 `am start`；已知设备 reverse 丢失重建后，平板 App 多已遮罩退出 | **【已准，交兵部落实】** `ensure_reverse` 判定映射被重建时补一次 `launch_dashboard`（`am start`，节流 ≥3s，避免每轮重复拉起）；不影响 A1–A10 |
| Q12 | `?page=` 调试参数入口 | WebView 固定加载 `/`，带参只对 PC 浏览器调试有效 | 认可为"仅 PC 调试/验收用"；不为此改 App 工程 |
| Q13 | 方法不匹配的 405 JSON 由谁发 | `pc_agent` 对未命中路径 GET 回 404 `text/plain`、POST 回 404 JSON；不改 `pc_agent` 时，各扩展模块可在 `handle_get/handle_post` 内拦截自有路径的错误方法回 405 JSON（SPEC §2 约束 7） | **【裁决改判：不强求 405】** 404 JSON 亦可接受，门下省/刑部不按 405 判负；405 由需要的模块自行可选实现；不得 500 |
| Q14 | `daily` 不足 4 条 / WMO 未覆盖码 / 定位失败重试 | 契约未写完整降级值 | 采纳门下省 R8：未覆盖 WMO code → `desc:"未知", icon:"cloud"`；`daily` 按接口实到条数返回（0~4），前端按数组长度渲染不越界；ip-api 失败→北京，5min 后可重试定位（成功后整个进程不再请求）；`stale:true` 仅在有旧缓存时出现 |

## 8. 验收对照表（用户需求 → 验收步骤 → CONTRACT §7）

| 用户需求/交付 | 验收步骤（刑部/兵部可执行） | 对应 |
|---|---|---|
| 原监控不退化、P0 不变 | 打开 `/`：P0 字段齐全、数值刷新；对照改动前截图/P0 备份，id `hostName/clock/vCpu/gCpu/...` 均在；`/api/stats` 字段不变 | A1 |
| 三页滑动与回退 | P0 左滑→P1；P1 左缘右滑→P0；P1 右缘左滑→P2；P2 任意右滑→P1；页码点、返回按钮、`?page=2` 直达均生效；10 次连续切换无卡死/无错位 | A2 |
| P1 显示虚拟屏而非主屏 | 主屏放一个独特窗口（如"主屏标记"），虚拟屏上放另一窗口/壁纸；P1 画面只出现虚拟屏内容；**动态场景**（拖动窗口/播放视频）实测 fps ≥15（目标 18~25）；静止桌面记录 fps 允许 ≤5 保活（R5）；记录平均帧大小与首帧时间 | A3 |
| 无驱动/无流优雅降级 | 模拟 `driver_installed:false`（停驱动服务或未装）→ P1 显示中文原因卡片+重试+返回；`curl /api/screen/status` 为 200 且 `ok:false`；P0/P2 正常 | A3 |
| 触摸精确生效 | 在虚拟屏桌面放 2~3 个图标/按钮（含靠右下角一个）：P1 轻点各自命中；按住拖窗口移动；长按弹右键菜单；双指上下滚动列表；反复点右下角 20 次均不落到主屏；触点出现淡色光圈（Q8）；拖拽中 `pointercancel`/离开 P1 后电脑端无粘键（G3）；`?page` 或未激活时调 `/api/input` → 409 | A4 |
| 虚拟屏是扩展屏、主屏未变 | `start` 前后对比：主屏分辨率/主屏显示器/任务栏仍在主屏未变；`SM_CMONITORS` 1→2、新屏矩形在主屏右侧、尺寸 16:10（或已批准降级）；`status` 与实测一致 | A5 |
| 拔出回收、重插复用 | P1 播放中拔线：≤3s 内容器读到 1 屏、`/api/screen/status` `active:false`/`viewers:0`；电脑任务栏/主屏正常；重插→自动开 App→进 P1 恢复画面与触摸 | A6 |
| 软件清单/图标/启动 | `/api/apps` ≥10 个常见软件、无卸载/help 噪声、无绝对路径；图标 PNG 正确显示；点「记事本/计算器/画图」等 3 个不同 tile，电脑上真实弹出对应窗口并 toast 成功；失败路径给错误 toast | A7 |
| 天气真实可用、失败不破版 | `/api/weather` 城市/温度/desc/4 日预报与手机天气合理吻合（或 `NEXUS_CITY_*` 覆盖）；P2 天气卡排版完整；断网/改坏 URL 后显示「天气暂不可用」占位、其余布局不塌 | A8 |
| 安全 | `/api/launch` 传路径/命令/未知 id → 400/404 且不执行任何程序；`/api/app/icon` 传 `../` 类 id → 404 不读文件；`/api/input` 传字符串坐标/NaN/Inf/bool/未知 t/非法 button/浮点 dy → 400 JSON；>4KB → 413 JSON；未激活/stop 后 → 409 JSON；GET `/api/input`、POST `/screen.mjpg` → 404/405 JSON（不强求 405）；全程无 500、响应无 traceback/绝对路径；`service.log` 无持续 traceback | A9 |
| 原有能力保持 | 开机/登录后看门狗拉起服务（重启机器或杀进程验证）；插上平板自动开 App；拔线后 2.4s App 退出；看门狗 10~14s 自愈；`watchdog.log`/`service.log` 正常心跳 | A10 |

### 8.1 与门下省 `docs/REVIEW.md` R1–R8 的落实位置（便于复审）

| REVIEW 项 | 落实位置（本 SPEC） | 说明 |
|---|---|---|
| R1 `ok` 语义歧义 | §4.5 状态表 S0–S6 + 字段语义 | `ok = supported && driver_installed`；`start` 的 `ok` 例外表示"已就绪"；有驱动未启动 `ok:true, active:false`；无驱动 `ok:false` + 中文 error；`width/height/mode/fps/viewers` 实测/如实 |
| R2 icon id 路径穿越 | §5 吏部行、§8 A9 行 | `^[0-9a-f]{8}$` 先校验再拼路径，不匹配直接 404；launch 只按 id 查表、多余字段忽略、坏 JSON/超长 400/413 |
| R3 线程/内存边界 | §4.5 S3、§4.6 线程清单、§5 工部/吏部行 | viewers 归零暂停出帧并释放相机；`finally` 递减；天气 worker 单例；定位仅一次（失败 5min 可重试）；图标内存 LRU ≤200；`stop`/`on_device(False)` 后无残留线程/句柄/虚拟屏（A10.5） |
| R4 input 边界 | §4.4 返回码表 + 各 t 状态表 + 三层强制释放兜底 | 未激活 409、非法 400、超限 413、`dy` 整数 clamp ±1200、`pressed` 状态在 stop/拔出/超时 30s 强制释放；前端离开 P1/`pointercancel`/`blur` 补发 `up` |
| R5 fps 验收口径 | §4.5、§4.6、§8 A3 行 | 动态场景 ≥15fps；静止允许 ≤5fps 保活；`fps` 固定目标值 20、`fps_actual` 实测（Q5 已定） |
| R6 拔出/重启后存量连接 | §4.6、§3.3 表、§6 R7 | `on_device(False)` 断所有 mjpg 连接（≤2s）、REMOVE、释放按键；服务重启后 P1 img error → 「副屏未就绪」卡可重试 |
| R7 `stop` 幂等与归属 | §4.5 接口返回口径、§4.1 | 未启动调 stop 也 `ok:true, active:false`；只 REMOVE 自己 HANDLE 列表内的显示器 |
| R8 天气降级值 | §7 Q14、§5 户部行、§8 A8 行 | 未覆盖 WMO code→`未知`/`cloud`；`daily` 可按实到条数；前端按数组长度渲染；失败只显占位不 throw |
| G1 viewer 循环在请求线程内、`finally` 递减 | §4.6 MJPEG viewer 行 | 请求线程内运行，`try/finally` 中 `viewers--` 只减一次并关连接 |
| G2 30s 粘键定时器不依赖休眠采集线程 | §4.4 ③、§4.6 VDD keepalive 行 | 由 active 期间恒跑的 keepalive 线程每 ~1s 检查 |
| G3 前端补发 `up` | §4.6、§7 R4 行、§8 A4 行 | 离开 P1 / `pointercancel` / `pointerup` / `blur` / 隐藏页面时补发 up |
| G4 S3 待命态取值 | §4.5 S3 行 | `active:true, ok:true, viewers:0, fps:20, fps_actual:0, capturing:false`，`width/height/mode/rect` 仍为实测（虚拟屏还在） |
