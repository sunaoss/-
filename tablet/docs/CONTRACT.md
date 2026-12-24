# NEXUS 副屏 / 第三页 契约（尚书省基线 v1，2026-12-24）

> 本文件是六部并行开发的**唯一接口契约**。改动需报尚书省；中书省在 `docs/SPEC.md` 补充方案与待裁决项，门下省按本契约审议。

## 0. 目标（用户需求）

1. 连接平板后，平板可作为电脑的**副屏（扩展屏，不是镜像）**：电脑桌面扩展出一块虚拟显示器，平板上实时显示并可触摸控制（像碰屏幕一样点/拖/滚/右键）。
2. 平板 UI 改为 **3 个整屏页面横向滑动**：
   - P0（现状）：资源监控面板，内容/数据口径/断连遮罩/自动退出逻辑保持不变。
   - P1（左滑进入）：**副屏**——全屏显示虚拟显示器画面并能触摸操作。
   - P2（再左滑）：**天气 + 电脑软件「投影」/快捷启动**——显示天气与电脑上的软件图标，点一下就在电脑上打开该软件。
3. 保留原有：插上平板自动弹出 App、断开或服务不可达自动退出、开机自启、看门狗自愈。

## 1. 目录与归属（`D:\tengxun\2026-12-23-23-53-03\tablet\monitor\`）

| 文件 | 归属 | 说明 |
|---|---|---|
| `pc_agent.py` 采集逻辑、`pc_ext.py` | 尚书省 | **禁止修改**（请求变更找尚书省） |
| `screen_bridge.py`（可加 `vdd_ctl.py`）| 工部 | 虚拟显示器控制 + 采集推流 + 输入注入 |
| `app_launcher.py` | 吏部 | 软件清单/图标/启动 |
| `weather_api.py` | 户部 | 天气/定位/缓存 |
| `dashboard.html` | 礼部 | 三页 UI |
| `monitor_service.py`、`tests/link_check.py` | 兵部 | 连接联动/传输验证 |
| `tests/qa_suite.py`、`docs/QA_REPORT.md` | 刑部 | 独立验收 |
| `docs/SPEC.md` | 中书省 | 方案/任务矩阵/风险 |
| `docs/REVIEW.md` | 门下省 | 评审结论 + 整改项 |

- 扩展模块由 `pc_ext.py` 自动发现（`_MODULE_NAMES = ("screen_bridge","app_launcher","weather_api")`），实现：
  - `handle_get(h, path, qs) -> bool`；`handle_post(h, path, qs, body) -> bool`（返回 True 表示已处理）
  - `on_device(connected: bool) -> None`（可选；`monitor_service` 会在平板连/断时调用）
  - `h` 是 `BaseHTTPRequestHandler`：`h._send(code, bytes, ctype)`、`h._json(obj)`；流式响应自己写 `h.wfile` 并 `flush()`。
  - 模块导入失败会被忽略，不影响原监控接口——所以模块顶层不要做耗时/危险初始化，重活放后台线程或首次请求懒启动。
- 服务：`http://127.0.0.1:8765`，平板通过 `adb reverse` 访问同端口。改后端后**重启服务**：杀掉监听 8765 的 python 进程（不要杀 8766 看门狗），看门狗 10~14s 内 WMI 拉起；轮询 `/api/ping` 恢复后继续。
- 所有新接口同源，无需 CORS；返回 UTF-8 JSON，`Cache-Control: no-store`（图标除外）。

## 2. P1 副屏 API（工部）

### 2.1 `GET /api/screen/status` → 200
```json
{"ok":true,"supported":true,"driver_installed":true,"active":true,
 "width":1920,"height":1200,"fps":20,"viewers":0,
 "driver":"parsec-vdd","mode":"1920x1200@60","error":null}
```
- `driver_installed=false` 时：`ok:false`（或 `active:false`）+ `error` 给中文原因，**不得抛 500**。
- 数值必须是实测状态（虚拟屏是否真的存在、当前模式），不许假装。

### 2.2 `POST /api/screen/start` → 200
- 幂等：确保虚拟显示器已添加（无则加，有则复用）并启动采集，返回同 status（`ok:true` 表示已就绪）。
- 驱动未安装：`{"ok":false,"driver_installed":false,"active":false,"error":"虚拟显示驱动未安装"}`（HTTP 200）。
- 添加虚拟屏不得改变主屏分辨率/主屏位置/主屏身份；虚拟屏放在主屏右侧扩展。

### 2.3 `POST /api/screen/stop` → 200
- 停止采集、移除全部本服务创建的虚拟显示器、释放驱动句柄 → `{"ok":true,"active":false,...status}`。

### 2.4 `GET /screen.mjpg`
- 响应头：`Content-Type: multipart/x-mixed-replace; boundary=nexusframe`、`Cache-Control: no-store`、`Connection: close`（HTTP/1.1，无 Content-Length；`h.close_connection = True`）。
- 帧格式：`--nexusframe\r\nContent-Type: image/jpeg\r\nContent-Length: <N>\r\n\r\n<jpeg bytes>\r\n`，每帧后 flush。
- 内容 = **虚拟显示器**画面（不是主屏）；比例 16:10（如 1920×1200 采集，可降采样到 1600×1000）；JPEG 质量 65~75；目标 18~25fps；同帧不重复发（内容不变可降频到 5fps 保活）。
- 若尚未 start：内部先尝试 start；失败返回 503 + JSON 错误说明（非 multipart）。
- 客户端断开（BrokenPipe/ConnectionReset）必须干净退出循环；支持并发 2 个 viewer。
- `viewers` 计数反映当前连接数。
- 仅调试可用：环境变量 `NEXUS_SCREEN_FALLBACK=1` 时允许回退采集主屏（默认**绝不**回退）。

### 2.5 `POST /api/input`
JSON body（UTF-8，≤4KB）：
| t | 字段 | 行为 |
|---|---|---|
| `tap` | `x,y` 0..1，可选 `button:"left"|"right"` | 移动到点并按一下（默认左键） |
| `down` | `x,y`, `button` | 按下（左/右） |
| `move` | `x,y` | 拖动移动（按下状态由服务端维护） |
| `up` | `x,y`, `button` | 抬起 |
| `wheel` | `x,y`, `dy`（整数，120=一格，正=向上滚） | 滚轮 |

- `x,y` 是**相对虚拟显示器**左上角的归一化坐标；服务端映射到该显示器在虚拟桌面里的像素矩形，用 `SendInput`（`MOUSEEVENTF_ABSOLUTE|MOUSEEVENTF_VIRTUALDESK`，整个虚拟桌面归一化到 0..65535）。
- 必须 clamp 到虚拟屏矩形内（越界不飞出到主屏）。坐标类型错误/`t` 未知 → HTTP 400 `{"ok":false,"error":"..."}`。
- 输入路径不得出现 shell/命令行拼接。
- 支持 Unicode 文本暂不要求（不做键盘输入）。

### 2.6 虚拟显示驱动
- 使用 **Parsec VDD**（已签名 IddCx 驱动）：安装包 `https://builds.parsec.app/vdd/parsec-vdd-0.41.0.0.exe`（备选 0.38/0.45；参考 `https://github.com/nomi-san/parsec-vdd` 的 `parsec-vdd.h`：设备接口 GUID、IOCTL 码、ADD/REMOVE/KEEPALIVE；用 ctypes `DeviceIoControl` 实现 `vdd_ctl.py`，不依赖额外 exe）。
- 驱动需要**管理员**安装：工部负责下载/准备非交互安装脚本并验证（脚本产物放 `monitor/vdd/`），**不要自己弹 UAC**，就绪后 `SendMessage` 通知 `team-lead` 触发；尚书省安装完成后会通知。
- 心跳：驱动要求约每 100ms ping 一次否则自动移除虚拟屏——用独立线程维持；服务死亡/断开平板时虚拟屏应自动消失（自愈）。
- 模式选择：优先 1920×1200@60（16:10）；不支持则 2560×1600@60 或 1920×1080@60 并降到 16:10 裁切/降采样前先与礼部确认显示策略（`object-fit: contain` 可兼容任何比例，但黑边越少越好）。status 里如实给 `width/height/mode`。
- `on_device(False)`：停止采集 + 移除虚拟屏；`on_device(True)`：不主动加屏（等前端）。

## 3. 软件快捷启动 API（吏部 `app_launcher.py`）

### 3.1 `GET /api/apps` → 200
```json
{"ok":true,"ts":1766570000.0,"apps":[{"id":"a1b2c3d4","name":"微信","icon":"/api/app/icon?id=a1b2c3d4","source":"lnk"}]}
```
- 扫描开始菜单：`%APPDATA%\Microsoft\Windows\Start Menu\Programs`、`%ProgramData%\Microsoft\Windows\Start Menu\Programs`（递归 `.lnk`/`.url`/`.appref-ms`，以及需要时的 `.exe`）。
- 去重（同名只留一个，优先用户菜单/常用）、过滤噪声（含 卸载/uninstall/帮助/help/readme/官网/许可/license/网站 等，以及指向卸载程序的快捷方式）、`name` 去后缀与版本号，最多 80 个，排序：常用优先或按中文名稳定排序。
- `id` 为稳定短 hash（如 `sha1(真实路径)[:8]`），唯一。
- 首次请求若未扫描则同步扫描（目标 <3s），结果缓存（5 分钟过期后后台刷新）。
- 禁止返回任意可执行路径；`id` 是唯一入口。

### 3.2 `GET /api/app/icon?id=<id>` → `image/png`（48×48 或 64×64）
- 用 `win32gui.ExtractIconEx`/`SHGetFileInfo` + `win32ui` 位图转 PNG（Pillow），内存缓存 + `cache/icons/<id>.png`；未知 id → 404；提取失败 → 404（前端用字母徽标兜底）。

### 3.3 `POST /api/launch` body `{"id":"..."}` → 200
- 成功：`{"ok":true,"name":"微信"}`——用 `os.startfile(快捷方式路径)` 启动（UWP 型快捷方式走 `os.startfile` 或 `explorer.exe shell:AppsFolder\<AUMID>`，二选一实测可用）。
- 失败/未知 id：HTTP 400/404 + `{"ok":false,"error":"..."}`；**只允许清单内 id**，不得接受路径/命令参数。

## 4. 天气 API（户部 `weather_api.py`）

### 4.1 `GET /api/weather` → 200
```json
{"ok":true,"city":"北京","region":"北京市","temp":3.2,"feels":1.0,"code":0,"desc":"晴","icon":"sun",
 "humidity":35,"wind":12.5,"wind_dir":"西北风","updated":1766570000.0,"source":"open-meteo",
 "daily":[{"date":"2026-12-25","week":"周五","code":0,"desc":"晴","icon":"sun","tmax":5,"tmin":-4}]}
```
- 定位：`http://ip-api.com/json/?lang=zh-CN&fields=status,city,regionName,lat,lon`（超时 5s，`trust_env=False`），失败回退北京 `39.9042,116.4074`；进程生命周期缓存定位；环境变量 `NEXUS_CITY_LAT/NEXUS_CITY_LON/NEXUS_CITY_NAME` 可覆盖。
- 天气：`https://api.open-meteo.com/v1/forecast?latitude=..&longitude=..&current=temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m,wind_direction_10m&daily=weather_code,temperature_2m_max,temperature_2m_min&timezone=auto&forecast_days=4&wind_speed_unit=ms`。
- `icon` 取值：`sun|partly|cloud|fog|drizzle|rain|snow|thunder`；WMO code→中文 `desc` 映射完整；`week` 中文周几；`wind_dir` 中文方位。
- 缓存 15 分钟 + 后台线程刷新；首次请求同步（≤10s）；任何失败不抛异常：有旧缓存返回旧的（`stale:true`），否则 `{"ok":false,"error":"..."}`（HTTP 200）。

## 5. 前端（礼部 `dashboard.html`）

- 保持 P0 现状（结构与数据绑定），外层加 3 页横向轨道：`translateX(-N*100vw)`，0.35s 过渡；`html,body{overflow:hidden}`；**不得引入外链资源**（CDN/字体/图片），全部内联。
- 翻页：
  - P0：任意位置左滑（dx<-50px 且 |dx|>|dy|*1.4）→ P1；键盘 ←/→ 与鼠标拖拽可辅助调试。
  - P1：右缘 28px 内左滑 → P2；左缘 28px 内右滑 → P0；其他触摸全部给鼠标控制。顶部常驻/自动淡出控制条：`◀ 监控` 返回按钮、`SECOND SCREEN · 1920×1200 · 20 fps` 状态、`⋮` 菜单（重连、停止副屏、返回）；右侧页码点可点。
  - P2：任意位置右滑 → P1；顶栏返回/页码点。
- P1：
  - 进入页面：`POST /api/screen/start` → 成功后 `<img src="/screen.mjpg?t=...">` 全屏显示（黑底，`object-fit: contain`，画面外的坐标不发送输入）。`start` 失败或 img error：显示赛博风「副屏未就绪」卡片（含 `error` 原因 + 「重试」+「返回监控」），绝不白屏/卡死。
  - 触摸 → `/api/input`（Pointer Events + `touch-action:none`）：轻点 `tap`；按住移动>6px 进入拖拽（`down` → `move` 节流 ≈25ms → `up`）；长按 ≥550ms 未移动 → 右键 `tap button:"right"`；双指纵向滑动 → `wheel`（dy 累计，约 40px ≈ 120；手指上滑 dy>0）；所有坐标按 img 实际显示区域归一化到 0..1 并 clamp。`keepalive:true` 发请求；失败静默不弹错。
  - 离开 P1：停止 img 流（移除 src/断开），虚拟屏保留，返回 P1 时重新 start+加载。
- P2：
  - 左：天气卡（大号当前温度、desc、内联 SVG 图标/动效、体感/湿度/风速/风向、城市、更新时间、4 日预报条：周几+图标+tmax/tmin）；`/api/weather` 失败显示「天气暂不可用」占位不破布局；进入页面时拉取，每 5 分钟刷新（仅停留在 P2 时）。
  - 右：标题 `PC 软件 · 一点即开`，网格（图标 60px 圆角 + 名称，4 列起自适应，纵向滚动）；进入时拉 `/api/apps`；点 tile → 按压动效 → `POST /api/launch` → 成功 toast `已打开 · <name>`，失败 toast 错误；请求中禁止连点；图标 error 时用首字渐变徽标。
  - 页码点 + 返回 P1 按钮。
- 风格延续现有赛博朋克（色板 `--cyan/#35e6ff`, `--magenta/#ff4dd8`, `--lime/#9dff4d`, `--bg/#040810` 等），16:10 横屏 2560×1600 优先适配，`window.innerWidth/Height` 自适应。
- 原有断连逻辑：`/api/stats` 失败 → 遮罩 + 8s 自动退出/跳转逻辑对所有页面生效；页面切换不重置轮询。
- 性能：P1 流模式下减少动画/重绘；P0 的 canvas 循环在离开 P0 后应暂停（省电、省 GPU）。

## 6. 连接/传输（兵部）

- `monitor_service.py` 已加 `notify_ext_device` 钩子（`pc_ext.notify_device`）：平板连上/断开时通知各扩展模块；保持插上自动拉起 App、adb reverse 丢失重建、heartbeat 日志。
- 验证并保证：拔出平板 → `screen_bridge.on_device(False)` → 虚拟屏移除 → `dxcam.output_info()` 恢复为 1 个输出（仅主屏）；重新插上继续可用。
- `tests/link_check.py`：测 `/api/ping`、adb reverse list、`/screen.mjpg` 帧率/平均帧大小、2 并发 viewer、断开后 viewers 归零、平板端 UI 是否可访问（HTTP 200 `/`）。
- 发现 `screen_bridge.py` 缺陷 → 用 SendMessage 通知 `工部` 并抄送 `team-lead`，不直接大改对方文件（小修补需说明）。

## 7. 验收清单（门下省/刑部逐项核）

- [ ] A1 原监控：`/api/stats`、`/`、进程/GPU/CPU 数值正常；P0 界面与改动前一致（字段 id 未丢）。
- [ ] A2 P0 左滑可到 P1；P1 回到 P0；P1 右缘左滑到 P2；P2 右滑回 P1；页码点可点。
- [ ] A3 P1 显示的是虚拟显示器（非主屏）；帧率 ≥15fps、延迟可接受；无驱动时优雅降级提示且不崩。
- [ ] A4 P1 轻点/拖拽/右键/滚轮在电脑端生效，坐标对应准确（点虚拟屏某图标能命中），不飞到主屏。
- [ ] A5 虚拟显示器为扩展屏（右侧），主屏分辨率/主屏身份未变；位置/尺寸正确（16:10）。
- [ ] A6 拔出平板后虚拟屏自动消失，电脑恢复单屏；再插上可重新使用。
- [ ] A7 `/api/apps` 返回真实开始菜单软件（≥10 个常见软件），图标 PNG 正常显示，点击 tile 电脑上真实启动该软件。
- [ ] A8 `/api/weather` 返回真实天气（城市、温度、4 日预报），P2 显示正常，断网/失败不破版。
- [ ] A9 安全：launch 白名单、input 校验、无 shell 注入；异常路径不抛 500/不泄栈。
- [ ] A10 原有自启/看门狗/自动退出未被破坏；服务日志无持续 traceback。

## 8. 红线

- 不碰 Windows 主屏设置；不修改 `pc_agent.py` 采集逻辑与 `pc_ext.py`；不装除 Parsec VDD 之外的驱动；不引外链资源；不改 Android App 工程（WebView 容器够用，除万不得已由尚书省决定）。
- 驱动/UAC 只由尚书省触发；命令里不要出现 VBS 宿主程序名的字面量（安全策略会拦整条命令）；不要 `shutil.rmtree`/频繁删文件。
- 写清楚日志：新模块异常通过 `print(..., file=sys.stderr, flush=True)` 落到 service.log，方便排查。
