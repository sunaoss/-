# SPEC v3 · 副屏硬解与性能（中书省）

> 版本：**v3.0（2026-12-24）**　基线：SPEC v2.0 定稿（皇帝 23:17 准奏版）
> 起草：中书省　审议：门下省　独立审查：锦衣卫　执行：工部 / 礼部 / 兵部　验收：刑部
> 前置文档：`docs/SPEC.md`(v1)、`docs/CONTRACT.md`(v1)、`docs/REVIEW.md`、`docs/QA_REPORT.md`
> 配套契约：**`docs/CONTRACT_v2.md`**（中书省承办，Task #15）
> 本文只出方案，不含代码实现。所有"实测"项均标注测量者与复现脚本。
> **⚠️ v2 全文所有 fps 指标在 `TARGET_FPS=25` 闸门下均不成立，见 §4.7 与铁律四。**

## 0.0 与 v2.0 定稿的逐条差异表

**v2.0 定稿被门下省封驳、锦衣卫退回，皇帝亲核坐实。v3 逐条修订如下（"不变"项亦列出以示完整）。**

| # | 类别 | v2.0 原文 | v3 修订 | 位置 |
|---|---|---|---|---|
| **D1** | **致命** | 全文 **0 次**提及 `TARGET_FPS=25`；所有 fps 指标照写 | **新增 §4.7 专节**：`TARGET_FPS=25` / `TARGET_INTERVAL=40ms` / `ENC_BUDGET_MS=40ms` 三者关系、节流 sleep、生产铁证（`ticks=122 pub=41` ⇒ 24.4 ticks/s）、被击穿条款清单 | §4.7 |
| **D2** | **致命** | 无 | **ENC_BUDGET_MS 代数绑定灾难**：改 `TARGET_FPS→60` 会使 `ENC_BUDGET_MS→16.67ms`，而 high 档实测 19.25ms（刑部离线）/ 24~34ms（生产）⇒ `_auto_adapt` 连续判 `over` ⇒ **立即降档且永不回升**（回升门槛 `ENC_BUDGET_MS*0.5=8.33ms`）⇒ **画质无声跌到 mid/low**。**裁决：必须与帧率彻底解耦**，改为「各档位编码耗时上限」独立常量，取值由工部实测各档 `enc_ms` 分布后定 | §4.7.2、R24 |
| **D3** | **致命** | 无 | **`TARGET_FPS` 不得硬改为 60**：改为**动态目标**——tick 低时追 60，tick 高时**退守**并保留 CPU 保护（否则 `remain` 恒 <0 ⇒ sleep 全取消 ⇒ CPU 空转，重演用户曾报的"电脑卡死、鼠标动作缓慢"） | §4.7.3 |
| **D4** | **铁律** | 铁律一/二/三 | **新增铁律四**（先核全局闸门再算单点耗时）、**铁律五**（"已生效"断言必须核进程启动时间晚于文件 mtime） | §1.3 |
| **D5** | 严重 | 阶段 0 验收 1「`enc_avg` ≤ 12ms」 | **改测完整 tick**：`enc_ms` 计时只包住 `_encode_tier`，不含 grab / `base = frame.copy()` / 变化检测——工部本轮最大两项节省全在计时范围外 | §6 阶段 0 |
| **D6** | 严重 | 阶段 0 验收 2「`fps_actual ≥ 35」 | **删除**（受 `TARGET_FPS=25` 封顶，不可达）。**皇帝自领更正：微改的真实收益是 tick 耗时降低，fps 收益为 0** | §6 阶段 0、§4.7 |
| **D7** | 严重 | 阶段一验收含 fps 类指标 | **皇帝裁定：阶段一验收不得含任何 fps 指标**，只准含平板侧**单帧解码耗时、单帧绘制耗时、解码 error 次数**；fps 类验收一律归阶段二（与 `TARGET_FPS` 解耦同批） | §6 阶段一 |
| **D8** | 严重 | §5.3「丢帧后下一帧强制 IDR ⇒ 最多等 1 帧恢复」 | **改为「丢弃直到 IDR 实际产出并送达客户端」**：`mfx.Ctrl.FrameType` 只作用于下一个编码帧，pipeline 与 socket 缓冲中已在飞的帧仍引用被丢帧。阶段二验收由「≤2 帧恢复」改为「**恢复时间 ≤ 一个 GOP 周期且恢复前无花屏/错帧**」 | §5.3、§6 阶段二 |
| **D9** | 严重 | §5.2 type=6「IDR 请求（客户端→服务端，保留）」 | **删除「保留」字样，另立 `POST /api/screen/idr`**（复用 8765 单端口、不新增 reverse）。理由：单向 `GET` chunked 流确无回传通道 | §5.2、CONTRACT v2 |
| **D10** | 严重 | shape_id「BGRA 仅当 shape_id 首次出现」 | 补：**形状状态按连接重置** + `u8` **256 回绕**处理 + 构造性反例「重连后首次光标消息必须带位图」 | §5.2 |
| **D11** | 严重 | §4.3 沿用皇帝先前「无限 GOP」 | **皇帝更正自身规格**：生产须 `IdrInterval=0` + `GopPicSize=120`（60fps 下 2s）+ **`GopOptFlag=MFX_GOP_STRICT`**；**离线样本必须与生产完全一致** | §4.3、§6 阶段一 Step 1 |
| **D12** | 中 | §4.4「共 8 项」 | **扩为 13 项**：DPI 感知、错误码补 `DEVICE_REMOVED`/`NOT_FOUND`/`SESSION_DISCONNECTED`/`UNSUPPORTED`、**`MFXVideoCORE_SetHandle` 必须与 Duplication 共用同一个 `ID3D11Device`**（否则零拷贝不成立）、`GetFrameMoveRects` 源区+目标区、`AccumulatedFrames`/`LastPresentTime` 推 pts | §4.4 |
| **D13** | 中 | §4.5 问 2 只答位置 | 补两条边界：光标**移出虚拟屏 rect 必须隐藏**（保留 `_cursor_key` 返回 None 逻辑）、光标**形状变化**（`GetFramePointerShape`）也须检测并发 shape 消息 | §4.5 |
| **D14** | 中 | §6 阶段二**零构造性反例**（违反铁律一） | 补 BGR→NV12 构造性反例：纯色条（红/绿/蓝/白/黑）+ 灰阶渐变 + 红蓝高饱和构造帧 + **Y/U/V 数值断言**（BT.601 vs BT.709、full vs limited 错误都能通过"画面内容一致"抽查） | §6 阶段二 |
| **D15** | 中 | 阶段三默认 `NEXUS_CAPTURE=dxgi` | **统一为皇帝 Q7 裁决：灰度期默认 `dxcam`**，并写明**切换为 `dxgi` 的时点与判据** | §6 阶段三、§8.1 |
| **D16** | 中 | 断言范围未限定 | 零拷贝断言**限「`NEXUS_CAPTURE=dxgi` 路径的编码链」**；处置优先级链固定为 **`dxgi 失败 → 降级 dxcam → 两路均失败 >5s → 拆除`** | §6 阶段三 |
| **D17** | 中 | §5.4「`TCP_NODELAY` 两端都设」 | 改为「**服务端两条连接均设**；客户端依赖 Chromium 默认行为」，**服务端侧入回归项** | §5.4 |
| **D18** | 中 | R22 断言「平板无任何软件解码器」 | **证据强度修正**：`prefer-software:false` 来自**已被铁律三证伪的 API**，**不能证明真无软解**。阶段一 Step 1 须用**真实码流实测 `prefer-software`**；若能解，R22 降级、软解兜底成立 | §2.3.1、§7.2 R22、§6 阶段一 |
| **D19** | 中 | 两处「120」擦边表述 | 改为「**单帧解码 ≤ 8ms、单帧绘制 ≤ 8ms**（各留 2 倍余量）」；USB 那行改写为「**MJPEG high 档满速推流下**」 | §2.2、§6 阶段一 |
| **D20** | 中 | 全文行号引用 | **改「函数名 + 代码片段」定位**。**皇帝亲核准值**：`base = frame.copy()` = **`:1953`**、`np.ascontiguousarray` = **`:1955`**、变化检测 = **`:1962-1966`**（门下省行号表有误，以皇帝亲核为准） | 全文、§9.1 |
| **D21** | 中 | 9.6ms / 10.92ms 两个口径混用 | **统一 9.6ms 口径**，并写明差在 `np.ascontiguousarray`（10.92 含该调用） | §2.2 |
| **D22** | 中 | 阶段 0 标「进行中」 | **更新为「四项已落地」**，刑部按新基线取数 | §6 阶段 0 |
| **D23** | 中 | §7.1 从「隐患 3」起 | 补录：**隐患 1/2 已消失**；工部已落地 `_classify_stuck_capture`、`_reap_stale_capture`、`start()` 拒绝启动；并明写 **`start()` 拒绝是行为变更，与阶段 0 验收 4「插上自动启用行为不变」冲突** | §7.1 |
| **D24** | 中 | 回滚写 `git revert` | **本目录 `git rev-parse` → `not a git repository`（皇帝亲核）** ⇒ 全部回滚改为**配置开关或文件级备份** | 全文、§9.2 |
| **D25** | 新增 | 阶段一压测码流「三选一」 | **唯一合法来源：自家 QSV 编码器产出**（工部 Task #14）；禁用外部下载/第三方码流作验收依据；样本规格固定；**样本未到位前铁律三压测不得宣称通过**；`pip install av` 列为**次选**，仅在工部 QSV 失败时才议 | §6 阶段一、§8.1 Q10 |
| **D26** | 新增 | 无 | `/api/screen/selftest` 三条硬约束：静态文件只读吐出、不实时编码、复用 8765 单端口不新增 reverse | §6 阶段一、CONTRACT v2 |
| **D27** | 不变 | 路线甲选型、礼部实测采信、铁律一/二/三、DXGI 清单主体、脏矩形三问、三种组合重算、阶段划分、风险清单主体、双栈设计 | **均不变**（门下省判定「均符合」，皇帝认可） | — |

---

## 0. 一句话结论

**目标 60fps（平板锁 60Hz，120Hz 不得作为指标）。路线：平板端 WebView 内 WebCodecs `VideoDecoder` 硬解 H.264 Annex-B + 光标走独立通道；电脑端 Intel QSV 硬编（与虚拟屏同适配器）+ 原生 DXGI Desktop Duplication 零拷贝 + 脏矩形替代像素比对。分四阶段，先平板后电脑。**

> **⚠️ v3 首要更正（皇帝自领其责）**：皇帝此前多次表述「微改 → 37fps」「叠加 → 50fps」「阶段三 → 60fps」，在 `TARGET_FPS=25` 未改前**一律不成立**，皇帝已公开更正。**微改的真实收益是「tick 耗时降低」，fps 收益为 0。** 详见 §4.7 与铁律四。

**皇帝已准奏 v2 整体（路线与实测部分），并裁定五个开放问题（§8）。v3 在此基础上补入：TARGET_FPS 专节、铁律四/五、ENC_BUDGET_MS 解耦、丢帧恢复语义、构造性反例、去 git 化回滚、行号改函数名定位。**

三条决定路线走向的关键事实（详见 §2）：

1. **【礼部实测，验收依据】路线甲成立**：**App 自有 WebView 116.0.5845.92** 内 `isSecureContext === true`（origin `http://127.0.0.1:8765`），UA 含 `wv`+`Chrome/116.0.0.0` 确为 App WebView；`VideoDecoder`/`VideoFrame` 可用；`avc1.640028/64002A/640032/640033/4D401F/42E01F` 与 `hvc1`/`hev1` 在 `prefer-hardware` 与 `no-preference` 下**全部 true**，无任何 `DataError`；**AVC Annex-B 裸流可直喂**；真实 `configure` → `state="configured"`。证据 `_probe/libu_shot1.png`、`libu_shot2.png`（皇帝亲验）。
2. **【皇帝裁定】主编码维持 H.264 Annex-B，不改 HEVC**。理由（已删除中书省先前错误的"HEVC 必须给 description"之说）：① **HEVC 同样没有软解兜底**（`prefer-software` 全 false），并不比 H.264 更安全；② 中书省在小米浏览器实测时 HEVC 报 `DataError`，而**礼部只测了 `isConfigSupported` 与 `configure`、没做真实码流解码，真实解码是否报 `DataError` 至今无人验证**；③ H.264 生态更稳且 Annex-B 已由礼部实测可直喂。
3. **QSV 硬编运行时在本机可用且与虚拟屏同适配器**：`MFXInit` status=0，`MFXQueryIMPL` Impl=514=0x202（`MFX_IMPL_HARDWARE|MFX_IMPL_VIA_D3D11`），API 1.34。NVENC 需跨适配器（采集在 Intel、编码在 GTX 1650）且 `nvEncodeAPI64.dll` 仅导出 2 个符号，**降为备选**。（锦衣卫 `jw_qsv_probe.py`，中书省独立复核一致）

**⚠️ 三条由礼部实测暴露、必须写进设计的硬事实**：
- **`prefer-software` 在全部 8 个 codec 上一律 `false`** ⇒ 降级链只有两级（`prefer-hardware` → `no-preference`），第三级是死路。**⚠️ 但按皇帝 P9 裁决，该证据来自已被铁律三证伪的 API，不能证明"真无软解"** ⇒ 阶段一 Step 1 必须用**真实码流实测 `prefer-software`**；若能解，**R22 降级、软解兜底成立**。在此之前，设计上仍按"无软解兜底"从保守处理，但**不得把"平板无任何软件解码器"当作已证实的结论写入验收**。
- **`isConfigSupported` 只校验 codec 字符串里的 level 标记**：`avc1.640028`（High@**L4.0**，规格上限 1920×1080@30）在 1280×720 / 1920×1200 / 2560×1600 / **3840×2160 全部 `true`**。⇒ **凡据此推断性能一律无效（铁律三），真实吞吐必须用真实码流压测。**
- **`VideoEncoder` 三种 `hardwareAcceleration` 全部 `false`** ⇒ **平板只能解不能编。本 SPEC 不得有任何"平板侧编码"设计。**

**投入产出（v2 已重算，v3 加闸门修正）**：仅微改 27.0ms；仅 QSV 29.5ms；**微改+QSV 19.9ms**；**微改+QSV+原生DXGI+脏矩形 5~8ms**。**⚠️ 这些是 tick 口径；对应 fps 在 `TARGET_FPS` 闸门打开前一律不成立（§4.7）。阶段三必做，QSV 不是可选优化。**

---

## 1. 硬约束（违反即封驳）

### 1.1 平板侧禁止清单（皇帝明发，一字不改）

| # | 禁止 |
|---|---|
| 1 | `settings put`（任意命名空间、任意键） |
| 2 | `wm size` / `wm density` / `wm overscan`；`wm dismiss-keyguard` 为唯一白名单例外 |
| 3 | root / 解锁 bootloader / 刷 recovery / Magisk / 任何系统分区写入 |
| 4 | 装系统级组件到平板（`/system` `/vendor` `/product`）；`pm install` 第三方 APK；自研 `com.wb.monitor` 的 `adb install -r` 白名单 |
| 5 | `setprop` 改系统属性 |
| 6 | 引导用户进 MIUI 刷新率设置页改 60→120 |
| 7 | 改 WebView Provider（`com.google.android.webview` 不得卸载/替换/降级） |
| 8 | 只读排查白名单：`dumpsys` / `getprop` / `pm list` / `ls` / `cat` |

**推论**：平板屏幕硬件支持 120Hz 但系统锁 60Hz（SurfaceFlinger `refresh-rate: 60.00 Hz`），且禁止修改 ⇒ **本 SPEC 的帧率上限与验收指标一律为 60fps，全文不出现 120fps/120Hz 作为指标。**

### 1.2 工程约束

| 项 | 约束 |
|---|---|
| 平板 APK 构建 | 只能用 `app/build.ps1`（aapt2 + javac + d8 + zipalign + apksigner），**无 Gradle** |
| javac | `-source 8 -target 8` ⇒ **禁 lambda / var / 方法引用**，须写匿名内部类（现有 `MainActivity.java` 的 `Bridge` 即此风格） |
| 依赖 | **禁引入 androidx**（无 Gradle、无 AAR 合并能力）；单 dex（`app/add_dex.py`）。MediaCodec / SurfaceView / SurfaceHolder 全在 `android.jar`(android-33) 内，零外部依赖、无需新增权限 |
| `dashboard.html` | **必须单文件、无外链**（禁 mp4box.js 等任何 CDN/本地多文件） |
| 行为不退化 | 现有三页导航（P0 监控 / P1 副屏 / P2 天气+启动）与"插上自动启用、断开自动退出"**不得退化** |
| 环境坑 | 常驻进程不要 `subprocess` 反复调 adb（rc=5）；拉起服务走 `nexus_launch.launch_wmi()`；Python `os.remove` 有安全钩子；PowerShell 不能从 bash 调用（要用 PowerShell 工具） |
| 进程边界 | 中书省只出方案，**不改任何代码文件**；探测脚本只允许落在 `tablet/_probe/` 且必须只读 |

### 1.3 全局铁律（皇帝立）

#### 铁律一：等价替换必须含构造性反例

> **凡"等价替换"类改动，验收必须含构造性反例，不得仅凭真实帧抽样。**

理由（已发生）：灰度方案在真实帧上与原版计数**恰好都是 15000**，抽样必过，上线后才在单通道变化场景丢帧。此类"抽样恰好掩盖错误"是本项目最危险的失败模式。**刑部验收时对每一处"等价替换"必须构造反例**（见 §6 各阶段验收）。

#### 铁律二：探测/基准必须在"生产实际运行的那个环境"里测

> **凡探测/基准类结论，必须在"生产实际运行的那个环境"里测，不得在同类替代环境里测。**
> 浏览器内核版本差一位、WebView 与浏览器、目标机与开发机，**都算"替代环境"**。

**本 SPEC 已因此受审并已修正**：§2.3 的 WebCodecs 探测跑在**小米浏览器（Chrome 135）**，而生产实际运行的是 **App 自己的 WebView 116**（`com.google.android.webview` 116.0.5845.92）——这正是铁律二所禁的"替代环境"。**中书省在该环境下测出的三项结论已被礼部推翻**（`prefer-software` 实为全 false、"HEVC 必须给 description" 实为不需要、帧率数字在生产环境未复验），详见 §2.3.2 与 §7.2 R2/R19。**礼部已奉旨完成 WebView 116 实测，路线甲成立**；原"Step 0 阻断项"已降级为**上线前回归自检**（§6 阶段一 Step 0），但**铁律二本身不因阻断项解除而放宽**。

**推论（各部须遵守）**：
- 平板侧结论必须在 App 的 WebView 116 内测，不得用小米浏览器/Chrome 替代。
- 电脑侧结论必须在**虚拟屏已激活、副屏服务实际运行**的状态下测，不得在主屏或未激活状态测。
- 硬编结论必须在**虚拟屏实际所在的 Intel 适配器**上测，不得换适配器。
- 任何"同类替代环境"的探测结果，**只能作为方向性参考，不得写入验收标准**。

#### 铁律三：`isConfigSupported() === true` 不证明能解

> **`isConfigSupported() === true` 只证明"API 认得这个 codec 字符串"，不证明"真能解这个分辨率/帧率"。凡据此推断性能，一律无效。真实吞吐必须用真实码流压测。**

**实证依据（礼部实测，皇帝亲验截图 `_probe/libu_shot2.png`）**：`avc1.640028`（**High@L4.0**，规格上限 1920×1080@30）在 **1280×720 / 1920×1200 / 2560×1600 / 3840×2160 全部 `supported:true`**。**4K 绝不可能被 L4.0 解码** ⇒ 该 WebView 的 `isConfigSupported` **只校验 codec 字符串里的 level 标记，完全不做真实的分辨率/level 约束校验**。

**推论（各部须遵守）**：
- 任何"某 codec 在某分辨率下 supported，故性能可用/够用"的推断**一律无效**，必须改为**待压测项**。
- 礼部只测了 `isConfigSupported` 与 `configure`，**未做真实码流解码** ⇒ 平板端真实解码吞吐**至今无生产环境数据**。
- 阶段一验收必须包含**真实 H.264 码流解码压测**（由电脑端产码流，见 §6 阶段一 Step 1 修正版）。
- 同理，**`configure()` 返回 `state="configured"` 也只证明配置被接受，不证明能持续解码**。

#### 铁律四：先核全局闸门，再算单点耗时（皇帝立）

> **凡性能路线图，必先核「全局闸门」——节流常量、预算常量、上限值、采样率、队列深度、发送节奏——再算单点耗时。闸门未开时，单点耗时优化不产生任何吞吐收益。**

**本项目已因此受审（v2.0 被封驳）**：SPEC v2.0 把 36.6ms 逐项拆解、算出「微改 27.0ms / 叠加 19.9ms / 原生 5~8ms」并据此承诺 37/50/60fps，**却全文 0 次提及 `TARGET_FPS=25` 这个全局闸门**（§4.7）。工部微改后单 tick 实测已降到 22.38ms，**帧率一分不涨**——被 `TARGET_INTERVAL` 的 sleep 补回 40ms。

**推论（各部须遵守）**：
- 任何"耗时降低 X ms ⇒ fps 提升到 Y"的换算，**必须先证明闸门已打开**（节流常量、预算常量、队列深度、发送节奏逐项核过）。
- 任何 fps 类验收，**必须同时给出闸门值与实测值**（本项目：`quality.target_fps` + 实测 fps），否则该数字无效。
- 预算常量与节流常量若存在**代数绑定**（本项目 `ENC_BUDGET_MS = TARGET_INTERVAL * 1000`），改其一必须评估对另一的连带影响（见 §4.7.2 的降档锁死灾难）。

#### 铁律五：「已生效」断言必须核进程启动时间（皇帝立）

> **凡「改动已上线 / 已生效」之断言，必须核验「进程启动时间晚于文件 mtime」；不得仅凭文件已改、不得仅凭日志有新行。**

**皇帝亲核实证**：`service.log` 最后一次 `=== monitor service started ===` 是 **22:07:00**，而 `screen_bridge.py` 的 mtime 是 **23:13:28** ⇒ **线上进程跑的是微改前的旧代码**。23:21 那批 `cap stat`（`enc_avg=24~34ms`、fps 8~19、`cursor=False`）**不是微改后的数据，不得作为微改效果的证据**。

**推论（各部须遵守）**：
- 刑部取数前必须先核 `service.log` 的启动行时间 > 被测文件 mtime；不满足则**先重启服务再取数**（重启方式见 CONTRACT v1 §1：杀 8765 的 python 进程，**不要杀 8766 看门狗**，看门狗 10~14s 内 WMI 拉起）。
- 任何"已修复/已生效"的呈报，**必须附「启动时间 vs mtime」的核验结果**。

---

## 2. 环境事实与实测基线

### 2.1 设备与软件

| 项 | 值 | 来源 |
|---|---|---|
| 平板 | Xiaomi Pad 5 Pro `M2105K81AC`，Android 13，骁龙 870/kona | 皇帝 |
| 平板 WebView | `com.google.android.webview` **116.0.5845.92**（multiprocess，targetSdk 34） | 中书省 `dumpsys webviewupdate` |
| 平板 CSS 视口 / dpr | 1138×712 / 2.25 | 皇帝 |
| 平板硬解器 | `OMX.qcom.video.decoder.hevc`、`OMX.qcom.video.decoder.avc`（最高 3840×2160） | 皇帝 |
| 平板刷新率 | 硬件支持 30/60/120，**系统锁 60.00 Hz**，禁改 | 皇帝 |
| 电脑 GPU | Intel UHD 630（**采集与虚拟屏所在，device_idx=0**）+ GTX 1650（驱动 621.14，NVENC 在此） | 皇帝 + 中书省 `zs_dxcam_breakdown.py` |
| 虚拟屏 | Parsec VDD，1920×1200@60，rect `[1920,0,1920,1200]`，在主屏右侧 | 皇帝 |
| Python | `C:\Users\ao'ao'ao'ao'ao'\AppData\Local\Programs\Python\Python313\python.exe`（3.13.7），cv2 5.1.0、dxcam、numpy、pynvml、win32pdh、comtypes 齐备 | 中书省 |
| 缺失依赖 | **无 ffmpeg**；`av`(PyAV) / `torch` / `pycuda` / `cuda` 全部缺失；`pynvml` 只能读状态不能编码 | 锦衣卫 + 中书省复核 |
| pip 网络 | **可用**（`pip index versions av` 返回 19.1.0） | 中书省实测 |
| adb | `tablet\scrcpy\scrcpy-win64-v5.2\adb.exe`，设备 `165df54d` | 皇帝 |
| USB 链路 | `adb reverse` 实测 36 MB/s（≈287 Mbit/s）；MJPEG high@120fps 目标下平板 curl 12s 收 378MB（31.5 MB/s 跑满）⇒ **带宽不是瓶颈** | 皇帝 |

### 2.2 当前生产链路 tick 耗时分解（36.6ms → 22fps）

来源：皇帝复核实测 + 锦衣卫离线分解 + 中书省交叉验证。生产代码只有一处 grab 调用：`screen_bridge.py:1849` `cam.grab(copy=False, new_frame_only=True)`。

| 环节 | 位置 | 耗时 | 可优化 |
|---|---|---|---|
| dxcam grab（staging + Map + BGRA→BGR cvtColor） | `:1849` | ~5.6ms | ❌ dxcam 固有 |
| `last_frame = frame.copy()` | `:1872` | 3.14ms | ⚠️ 与 `:1683` 合并 |
| `np.ascontiguousarray(frame[::4,::4])` | `:1873` | 1.23ms | ⚠️ 可省 |
| 变化检测 `cv2.absdiff().max(axis=2)` + `count_nonzero` | `:1878-1879` | **7.64ms** | ✅ → 1.09ms |
| `_encode_tier` 内 `img = frame.copy()` | `:1683` | 3.14ms | ⚠️ 与 `:1872` 合并 |
| `cv2.imencode(".jpg", q80)` | `:1691` | 15.9ms | ❌ 软编固有 |
| **合计** | | **≈36.6ms** | **可省 ~9.6ms** |

**中书省交叉验证的补充事实**（脚本 `_probe/zs_dxcam_breakdown.py`、`_probe/zs_cv_bench.py`）：

- `grab(copy=False)` 两次返回**同一内存地址**（`0x183345d7040` 两次相同）⇒ **`frame` 是复用缓冲，`:1872` 的 `copy()` 必需、不可删**（皇帝已发急旨纠正工部）。
- `grab(copy=False)` 静态桌面下 med **0.12ms**（无新帧、走缓存）；有桌面变化时 ~5ms（真正 staging 回读）。`grab(copy=True)` med **6.24ms**（含新分配 + 回读）。
- `frame.copy()` 1920×1080×3（5.9MB）med **3.44ms**；1920×1200×3（6.9MB）med **3.21~3.44ms**。
- 变化检测三写法（480×300 小图，中书省实测）：`absdiff().max(axis=2)` **7.44ms** / `absdiff+split+cv2.max` **1.27ms** / `absdiff+cvtColor(BGR2GRAY)` **0.15ms**。**注意：`cvtColor` 灰度在语义上不等价于 `max(axis=2)`（单通道变化会被灰度加权稀释），必须用构造性反例验证，见 §6 阶段 0。**
- `cv2.cvtColor(BGR2YUV_I420)` 1920×1200：中书省测 med **6.41ms**，皇帝复测 med **3.97ms**（差异在画面内容）。**结论：CPU 侧 BGR→NV12 不是免费，必须实测。**
- **GIL 不是瓶颈**：同进程 `read_gpu_engines()` 单次 199.5ms，但对 1ms 探针线程的最大阻塞间隙仅 **2.4ms**；`sample_top()` 14.1ms / 最大间隙 6.6ms。（中书省 `_probe/zs_gil_probe.py`）
- **定时精度不是瓶颈**：`Event.wait(10ms)` med 10.89ms、`time.sleep(10ms)` med 10.52ms，误差 ~1ms。（中书省实测）
- 生产日志佐证：`service.log` `cap stat` 全部 `ticks≈pub`、`enc_avg=14~25ms`、`fps 17.2~24.0`。

### 2.3 平板端 WebCodecs 实测

#### 2.3.1 【权威】礼部实测 —— App 自有 WebView 116.0.5845.92（2026-12-24，验收依据）

**探测方式（合规，已由皇帝嘉许为六部表率）**：未重打包 APK、未改 `MainActivity.java`、未加任何 reverse 端口；探测完把 `dashboard.html` 从备份完整还原（md5 `60d283cbea1e345c3d9cede06d92b316`，size 126855B，与探测前一致）、临时文件已删、已 force-stop 重启 App 并截屏确认面板恢复正常渲染（`_probe/libu_shot3_restored.png`）。**未触碰 `screen_bridge.py`、未改任何系统设置。** 证据截图：`_probe/libu_shot1.png`、`libu_shot2.png`、`libu_shot3_restored.png`。

**环境确认**：`isSecureContext === true`（origin `http://127.0.0.1:8765`）；`VideoDecoder`/`VideoEncoder`/`VideoFrame` 均为 `function`；UA 含 `wv` + `Chrome/116.0.0.0` ⇒ **确为 App 自有 WebView，非小米浏览器**。

**`VideoDecoder.isConfigSupported` @1920×1200（逐 codec × 逐 `hardwareAcceleration`）**：

| codec | prefer-hardware | no-preference | **prefer-software** |
|---|---|---|---|
| `avc1.640028`（High@L4.0） | ✅ true | ✅ true | ❌ **false** |
| `avc1.64002A`（High@L4.2） | ✅ true | ✅ true | ❌ **false** |
| `avc1.640032`（High@L5.0） | ✅ true | ✅ true | ❌ **false** |
| `avc1.640033`（High@L5.1） | ✅ true | ✅ true | ❌ **false** |
| `avc1.4D401F`（Main@L3.1） | ✅ true | ✅ true | ❌ **false** |
| `avc1.42E01F`（Baseline@L3.1） | ✅ true | ✅ true | ❌ **false** |
| `hvc1.1.6.L120.90` | ✅ true | ✅ true | ❌ **false** |
| `hev1.1.6.L120.90` | ✅ true | ✅ true | ❌ **false** |

**无任何 `DataError` / `NotSupportedError`。**

**HEVC 是否需要 `description`(hvcC) —— 礼部实测结论：不需要。**

| 探测 | prefer-hardware | no-preference | prefer-software |
|---|---|---|---|
| `DEC hvc1.1.6.L120.90`（**不带** description） | ✅ true | ✅ true | ❌ false |
| `DEC+DESC hvc1.1.6.L120.90`（**带** description） | ✅ true | ✅ true | ❌ false |
| `DEC hev1.1.6.L120.90`（**不带**） | ✅ true | ✅ true | ❌ false |
| `DEC+DESC hev1.1.6.L120.90`（**带**） | ✅ true | ✅ true | ❌ false |

⇒ **带与不带 `description` 结果完全相同，均为 true。HEVC 不需要 description。**

**AVC Annex-B 裸流可直喂**：`DEC+ANNEXB avc1.640028 / avc1.4D401F / avc1.42E01F` @1920×1200 在 prefer-hardware 与 no-preference 下**全部 true**。

**真实 `configure` 验证**：`new VideoDecoder().configure({codec:'avc1.640028', codedWidth:1920, codedHeight:1200, hardwareAcceleration:'prefer-hardware'})` → **`state="configured"`，无异常**；`close()` 正常。

**⚠️ 礼部实测发现的两个陷阱（皇帝已据此立铁律三）**：

1. **`prefer-software` 在全部 8 个 codec 上一律 `false`** ⇒ **平板 WebView 116 没有任何软件 H.264/HEVC 解码器。第三级降级是死路，永远走不到。**
2. **`isConfigSupported` 只校验 codec 字符串里的 level 标记，完全不做真实的分辨率/level 约束校验**：礼部扫 `avc1.640028`（**High@L4.0**，规格上限 1920×1080@30）在 **1280×720 / 1920×1200 / 2560×1600 / 3840×2160 全部 `supported:true`**。**4K 绝不可能被 L4.0 解码。**

**⚠️ `VideoEncoder` 在平板 WebView 侧不可用**：`ENC avc1.640028` 与 `ENC hvc1.1.6.L120.90` 在三种 `hardwareAcceleration` 下**全部 `supported:false`** ⇒ **平板只能解不能编。本 SPEC 不得有任何"平板侧编码"设计。**

**礼部实测的边界（须写入验收）**：
- `isConfigSupported` 只校验 level 字符串（4K 也报 true）⇒ **真实吞吐仍需用真实码流压测**。
- 礼部只测了 `isConfigSupported` 与 `configure`，**未做真实码流解码**。

#### 2.3.2 【已作废】中书省早期探测 —— 小米浏览器 Chrome 135（替代环境，结论已被礼部推翻）

> ⚠️ **本小节全部结论已作废，仅留档备查，不得作为任何设计或验收依据（铁律二）。**
> 中书省已在 §1.3 铁律二下自我修正：这些探测跑在**小米浏览器（Chrome 135）**而非 App 自有 WebView 116，属"替代环境"。

| 中书省在替代环境测得的结论 | 礼部在生产环境（WebView 116）的实测 | 判定 |
|---|---|---|
| AVC 各档 `prefer-software` = **true** | `prefer-software` **全部 false** | **中书省错**（替代环境有软解，生产环境没有） |
| **HEVC 必须给 `description`(hvcC)，Annex-B 报 `DataError`** | **带/不带 description 结果相同，均 true；无 DataError** | **中书省错（事实错误）** |
| AVC Annex-B 全链路可用，硬编 113.9fps / 硬解 257.7fps / `drawImage` 346.5fps | 礼部只测 `isConfigSupported`+`configure`，**未测真实码流** | **中书省的帧率数字在生产环境未复验，仅作方向性参考** |

**中书省的失误复盘（皇帝指出）**：中书省自己发现了"探测跑在小米浏览器而非 App WebView"这个疑点，却**没有追到底**，把替代环境测出的错误结论（HEVC 需 description）写进了 SPEC 与呈报。**自我怀疑若无行动，等于未疑。**

**中书省测出 HEVC `DataError` 的可能原因**（未验证，仅供工部排障参考）：小米浏览器 Chrome 135 的 WebView/浏览器实现差异，或中书省回环脚本的 HEVC 码流本身缺首个 IDR（`DataError` 原文含 "A key frame is required after configure() or flush()"）。**真实原因至今无人验证。**

#### 2.3.3 主编码选型：**维持 H.264 Annex-B（皇帝裁定，理由已更正）**

**皇帝裁定：维持 H.264，不改 HEVC。** 理由（**已删除中书省先前错误的"HEVC 必须给 description"之说**）：

1. **HEVC 同样没有软解兜底**（`prefer-software` 全 false），**并不比 H.264 更安全** —— 中书省先前"选 H.264 是因为 HEVC 无软解兜底"的理由**不成立**，因为两者都无软解兜底。
2. **中书省在小米浏览器实测时 HEVC 报 `DataError`** —— 礼部虽证明 App WebView 的 `isConfigSupported` 说 HEVC 可用，但**礼部只测了 `isConfigSupported` 与 `configure`，没做真实码流解码。真实解码是否报 `DataError`，至今无人验证。**
3. **H.264 生态更稳，且 Annex-B 裸流已由礼部实测可直喂**（`DEC+ANNEXB avc1.640028 => supported:true`）。

⇒ **H.264 Annex-B 维持为主编码。HEVC 列为"待真实码流压测后再议"，不在本 SPEC 范围内。**

### 2.4 电脑端硬编运行时实测

| 路线 | 结论 | 来源 |
|---|---|---|
| **Intel QSV（MFX C API）** | ✅ `libmfxhw64.dll` 存在（`DriverStore\FileRepository\iigd_dch.inf_amd64_89f4a3b41a71db0c\`，25,608,936 B，FileVersion 10.20.11.17，驱动 27.20.100.9168）；`MFXInit(AUTO, 1.0)` **status=0**；`MFXQueryIMPL` **Impl=514=0x202=HARDWARE\|VIA_D3D11**；`MFXQueryVersion` **API 1.34**。`MFXInit`/`MFXVideoENCODE_Init`/`MFXVideoENCODE_EncodeFrameAsync`/`MFXVideoCORE_SetHandle` 四个符号 `GetProcAddress` 验证存在 | 锦衣卫 `jw_qsv_probe.py`；中书省独立复核一致 |
| **Media Foundation / MFT** | ❌ **死路**。`MFTEnumEx(MFT_CATEGORY_VIDEO_ENCODER, MFT_ENUM_FLAG_ALL)` 带/不带类型过滤**均返回 count=0**；`HKLM\SOFTWARE\Classes\CLSID\{F6EE6CB0-...}`（VIDEO_ENCODER 类别键）不存在 | 锦衣卫 `jw_mft_probe.py` |
| **NVENC 直调** | ❌ `nvEncodeAPI64.dll`（FileVersion 32.0.16.2114，1,088,744 B）**仅导出 2 个符号**：`NvEncodeAPICreateInstance` / `NvEncodeAPIGetMaxSupportedVersion`。`NvEncOpenEncodeSessionEx` / `NvEncGetEncodeCaps` / `NvEncInitializeEncoder` / `NvEncCreateInputBuffer` **全部 MISSING** ⇒ 必须经 `NvEncodeAPICreateInstance` 取函数表间接调用。**任何"直接 GetProcAddress 调 NvEncOpenEncodeSessionEx"的方案即为错误方案。** 且采集在 Intel、编码在 NVIDIA ⇒ 跨适配器 | 锦衣卫 |
| **ffmpeg / PyAV** | 本机无 ffmpeg；`av` 未安装但 **pip 可联网安装（19.1.0）**。**新增依赖需皇帝拍板**（见 §8 Q3） | 中书省 |

**QSV 编码器 CLSID（禁止硬编码 DLL 路径，必须用注册表 CLSID 定位，因 `iigd_dch.inf_amd64_<hash>` 的 hash 随驱动版本变化）**：
- `{4BE8D3C0-0515-4A37-AD55-E4BAE19AF471}` = Intel Quick Sync Video H.264 Encoder MFT
- `{BC10864D-2B34-408F-912A-102B1B867B6C}` = Intel Hardware H265 Encoder MFT

### 2.5 三档画质：分辨率 + 码率组合（硬编后）

**皇帝裁定 Q4：硬编下继续按分辨率分档**（"清晰/均衡/流畅"对应分辨率，用户已习惯；按码率分档会让这三个词的含义变抽象）。**但每档必须同时绑定码率上限**，防止高分辨率 + 高码率撑爆 USB 带宽。

**现状（MJPEG，`screen_bridge.py:101` `QUALITY_PRESETS`，保持不变）**：

| 档位 | 分辨率 | JPEG q | 体积预算 | 实测帧体积 | 实测码率 |
|---|---|---|---|---|---|
| `high` | 1920×1200 | 80 | 640KB | **~413KB/帧**（实测） | **~74 Mbit/s @22fps**（实测，`service.log` `kbps=74227`） |
| `mid` | 1600×1000 | 72 | 240KB | **~204KB/帧**（实测） | — |
| `low` | **1280×800** | 60 | 165KB | **~108KB/帧**（实测） | — |

`DEFAULT_QUALITY_MODE="high"`（`:109`）。

**目标（QSV H.264 硬编，60fps，**以下码率为起始值，全部待实测调优**）**：

| 档位 | 分辨率 | `TargetKbps` | `MaxKbps` | 折算 MB/s | 折算 KB/帧 @60fps | 占 USB 36MB/s | 状态 |
|---|---|---|---|---|---|---|---|
| `high` | 1920×1200 | **12000** | **15000** | 1.88 | ~25 | 5.2% | **待实测** |
| `mid` | 1600×1000 | **6000** | **7500** | 0.94 | ~12.5 | 2.6% | **待实测** |
| `low` | 1280×800 | **3500** | **4400** | 0.55 | ~7.3 | 1.5% | **待实测** |

**⚠️ 皇帝 Q8 批注（必须随文执行）：上表 `TargetKbps` / `MaxKbps` 为起始值。`high` 档允许上调至 20~25 Mbps（仍仅占 USB 36MB/s 的 8.7%，不构成带宽风险），但「上调须经实测对比 JPEG q80 锐度后决定，不得预先假定」。即：工部须先产出「码率 vs 文字锐度」对照（与现状 `high` 档 JPEG q80 **同屏比对**），拿到实测数据后方可上调；不得因"带宽够"就预先把 12Mbps 改写成 20~25Mbps。**

**已实测 / 待实测的明确划分**：

| 项 | 状态 | 依据 |
|---|---|---|
| 三档分辨率（1920×1200 / 1600×1000 / 1280×800） | **已实测**（沿用现有） | `QUALITY_PRESETS`，真机验证过 |
| MJPEG 三档帧体积与码率 | **已实测** | `service.log` `cap stat size=413KB/204KB`、`kbps=74227` |
| H.264 三档 `TargetKbps` / `MaxKbps` | **待实测** | 工部须在阶段二实测"文字锐度 vs 码率"曲线后定稿 |
| H.264 12Mbps 下的文字锐度是否等同 JPEG q80 | **待实测** | 若不足则上调至 20~25 Mbps（仍仅占 USB 36MB/s 的 8.7%） |
| 码率上限对带宽的保护作用 | **已实测（链路侧）** | USB `adb reverse` 实测 36 MB/s；MJPEG high@120fps 目标下平板 curl 12s 收 378MB（31.5MB/s 跑满）⇒ **带宽不是瓶颈，但硬编后占用降到 5% 量级** |

**约束**：
1. `MaxKbps` 是**硬上限**，不得被单帧峰值突破（`MFX_RATECONTROL_CBR` + `MaxKbps`）。
2. 切档需要 `MFXVideoENCODE_Reset`（分辨率变化），代价高于码率切换 ⇒ 切档时允许一次 `Reset` + 强制下一帧为 IDR，**客户端必须能容忍一次解码器重配**。
3. `/api/screen/quality` 的响应体必须**同时回报分辨率与码率**（`frame_w/frame_h` 已有，新增 `target_kbps` / `max_kbps`）。
4. **隐患 3 的处置**（见 §7.1）：硬编下"编码跟不上"体现在码率自适应（CBR + MaxKbps），**不再表现为掉帧**；且即使 `mode` 为固定档，`enc_ms` 连续超预算时必须**记录告警日志**，不得静默降档改变用户选择。

---

## 3. 平板端硬解路线选型

### 3.1 三条路线

| | 路线甲：WebView 内 WebCodecs `VideoDecoder` | 路线乙：原生 SurfaceView + MediaCodec | 路线丙：WebRTC |
|---|---|---|---|
| 形态 | 仍在现有 WebView 架构内，`<canvas>` 替代 `<img>` | 独立 Activity/View，与 WebView 并存 | 引入 RTCPeerConnection |
| 平板硬解 | WebCodecs → 底层 MediaCodec（`prefer-hardware`） | MediaCodec 直调 | 浏览器内置 |
| 改动面 | **只改 `dashboard.html` 的 P1 渲染层 + 新增一个流端点** | 触摸注入、三页滑动、菜单、光圈全部重写 | 需信令 + STUN/ICE + DTLS |
| 与现有行为冲突 | **无**（三页导航/触摸/自动启用全不动） | **高**（`dashboard.html` 的 P1 手势逻辑要迁到 Java） | 中 |
| 构建约束 | 无（纯 JS） | 严（`-source 8` 禁 lambda、禁 androidx、单 dex） | 需第三方 JS 库 ⇒ **违反"单文件无外链"** |
| 实测支撑 | ✅ **礼部已在 App 自有 WebView 116 实测（验收依据）**：`isSecureContext=true`、8 个 codec 在 `prefer-hardware`/`no-preference` 全 true、AVC Annex-B 可直喂、真实 `configure` → `state="configured"`。**⚠️ 但真实码流解码吞吐未测（铁律三）** | ❌ 未实测（无最小 Demo） | ❌ 未实测 |
| 失败面 | 需运行时断言 + `VideoFrame.close()` + 背压 + error 重连（5 条纪律）；**⚠️ 无软件解码兜底，硬解失败即黑屏** | MediaCodec 生命周期、SurfaceView 与 WebView 叠放层级、旋转 | 依赖体积、延迟不确定、USB 回环下无收益 |

### 3.2 推荐：**路线甲（WebView 内 WebCodecs）—— 礼部实测已确认成立**

**理由（可验证）**：
1. **✅ 礼部已在生产环境（App 自有 WebView 116）实测确认路线甲成立**（§2.3.1，皇帝亲验截图）：`isSecureContext === true`、UA 含 `wv` 确为 App WebView、8 个 codec 在 `prefer-hardware`/`no-preference` 下全部 true、AVC Annex-B 可直喂、真实 `configure` → `state="configured"`、无任何 `DataError`。**阶段一 Step 0 阻断项已通过。**
2. **路线乙的"性能上限更高"在本项目不成立**——瓶颈在电脑端编码与采集，不在平板解码。**⚠️ 但按铁律三，平板端真实解码吞吐仍无生产环境数据，必须在阶段一用真实码流压测（§6 阶段一 Step 1 修正版）。**
3. **零行为退化风险**：三页导航、触摸注入、`mapXY` 归一化、断连 2.4s 自动 finish、插上自动启用**全部不动**，只把 P1 的 `<img id="scrImg">` 换成 `<canvas>`。路线乙要重写这些，直接威胁"行为不退化"硬约束。
4. **不受 APK 构建约束限制**：路线乙要在 `-source 8` / 禁 androidx / 单 dex 下写 SurfaceView + MediaCodec + 手势，工作量与失败面显著更大，且无实测支撑。
5. **路线丙排除**：需引入第三方 JS 库 ⇒ 违反"`dashboard.html` 单文件无外链"；且在 USB `adb reverse` 点对点链路上，WebRTC 的 NAT/ICE/DTLS 全部是纯开销，无任何收益。

**路线乙保留为回退方案**，仅在阶段一真实码流压测中平板端**硬解彻底不可用**（`configure` 失败或真实解码持续报错）时启用（见 §6 阶段一）。**注意：`isSecureContext === false` 这一原触发条件已被礼部实测排除。**

### 3.3 WebCodecs 五条强制纪律（缺一即退回）

1. **页面内 `window.isSecureContext` 运行时断言**——不得凭 WebView 版本号推断（礼部已实测为 `true`，但断言仍须保留，因为 `adb reverse` 端口/环境可能变）。断言失败 ⇒ 立刻回退 MJPEG 通道并在 UI 上报"副屏硬解不可用，已回退兼容模式"，**不得静默黑屏**。
2. **降级链只有两级：`prefer-hardware` → `no-preference`。`prefer-software` 分支必须删除。**
   - **依据（礼部实测）**：`prefer-software` 在**全部 8 个 codec 上一律 `supported:false`** ⇒ 平板 WebView 116 **没有任何软件 H.264/HEVC 解码器**，第三级降级是**死路，永远走不到**。
   - `hardwareAcceleration` 只是 hint，`prefer-hardware` 仍可能直接 `unsupported`（Chromium bug 1325659），故保留 `no-preference` 作为第二级。
   - **⚠️ 本方案无软件解码兜底。硬解一旦失败（设备占用、显存不足、解码器被回收），即为黑屏，无降级路径。** ⇒ 必须配套：① error 回调捕获 + 自动重 `configure`；② 服务端能在重连时立即发 IDR；③ UI 上给出可读的失败原因并提供"回退兼容模式（MJPEG）"按钮。
3. **`VideoFrame` 是 GPU 纹理引用，必须显式 `close()`**，并做 `decodeQueueSize` 背压（`decodeQueueSize > 2` 时暂停 `decode()`）。**不 close 是撑爆显存，不是占 JS 堆**——症状是运行数分钟后崩溃/黑屏，不会立刻报错。
4. **处理 error 回调与重连**：Chrome 会回收闲置 >1min 的解码器，报 `QuotaExceeded`；必须捕获 `error` 事件 → 重新 `configure` → 从下一个 IDR 重新起播。**同时服务端必须在客户端重连时能立即发 IDR。**
5. **【铁律三】不得用 `isConfigSupported()` / `configure()` 的成功推断性能。** `isConfigSupported === true` 只证明"API 认得这个 codec 字符串"——礼部实测 `avc1.640028`（High@**L4.0**）在 **3840×2160 也报 true**，而 L4.0 规格上限仅 1920×1080@30。**`configure()` 返回 `state="configured"` 同样只证明配置被接受，不证明能持续解码。** ⇒ 真实吞吐必须用**真实码流压测**（§6 阶段一 Step 1 修正版），且**不得**把任何 `isConfigSupported` 结果写入性能验收。

### 3.4 `dashboard.html` 侧实现要点（单文件、无外链）

- AVC 用 **Annex-B**，直接 `new EncodedVideoChunk({type, timestamp, data})`，**不需要 `description`(avcC)**（礼部实测 `DEC+ANNEXB avc1.640028 => supported:true`）。⇒ 不需要 mp4box.js，不违反单文件约束。
- **⚠️ 平板侧不得有任何编码逻辑**——礼部实测 `VideoEncoder` 在 `avc1.640028` 与 `hvc1.1.6.L120.90` 上三种 `hardwareAcceleration` **全部 `supported:false`**，**平板只能解不能编**。任何"平板侧编码/回环自测/备用编码"设计必须删除。
- **HEVC 本 SPEC 不采用**（主编码维持 H.264 Annex-B，皇帝裁定，理由见 §2.3.3）。**⚠️ 理由不是"HEVC 需 hvcC `description`"** —— 该说法已被礼部实测推翻（带/不带 `description` 结果相同，均 true）；真实理由是：① HEVC 同样无软解兜底，并不比 H.264 更安全；② 真实 HEVC 码流解码是否报 `DataError` 至今无人验证；③ H.264 生态更稳且 Annex-B 已实测可直喂。**HEVC 列为"待真实码流压测后再议"。**
- **⚠️ 无软件解码兜底**（R22）：`prefer-software` 全部 false ⇒ 硬解失败即黑屏，**必须**实现 §3.3 纪律 2 的配套三条（error 回调捕获、服务端立即发 IDR、UI 给可读原因 + 回退 MJPEG 按钮）。
- 渲染：`<canvas id="scrCv">` 2D context（`{alpha:false, desynchronized:true}`），`ctx.drawImage(videoFrame, 0, 0, W, H)` 后立刻 `videoFrame.close()`。
- **触摸坐标映射必须改**：`mapXY()`（`dashboard.html:1777`）现在依赖 `img.naturalWidth/naturalHeight` + `getBoundingClientRect()`；换成 canvas 后必须改为读取流的实际 `frame_w/frame_h`（从流配置帧拿），并保持 `object-fit: contain` 的黑边扣减语义不变。**这是路线甲唯一的非平凡改动，必须由刑部专项回归。**
- **光标独立通道**：平板本地绘制光标（一个绝对定位的 `<img>`/`<canvas>` 叠在副屏 canvas 之上），收到光标消息就更新位置与位图。**这样"光标移动但桌面无变化"不再需要电脑端重新编码整帧**（现有 `_cursor_key` 强制出帧路径可退役）。

---

## 4. 电脑端硬编方案

### 4.1 主线：Intel QSV（同适配器）

**为什么是 QSV 而不是 NVENC**：

| | Intel QSV | NVENC |
|---|---|---|
| 编码器所在适配器 | **Intel UHD 630 = 虚拟屏所在适配器（device_idx=0）** | GTX 1650 |
| 跨适配器 staging | **无** | **必须 CPU staging 回读再上传，开销未实测** |
| 运行时 | `libmfxhw64.dll` 已随 Intel 驱动在机，**无需下载** | `nvEncodeAPI64.dll` 仅 2 个导出符号，须经函数表间接调用 |
| 依赖 | 零新增（ctypes 直调 MFX C API） | 同 |
| 路线状态 | **主线** | **备选**（若 QSV 对 1920×1200@60 不支持或实测更慢） |

### 4.2 关键陷阱：dxcam 已做 CPU 回读（皇帝第三节，SPEC 正面回答）

**事实**：`dxcam` 的 `grab()` 内部走 `staging surface + Map + cvtColor(BGRA→BGR)`，返回的是 **numpy BGR 数组**——帧**已经离开显存**。中书省实测：`grab(copy=True)` med **6.24ms**（含 staging 回读 + 新分配），`grab(copy=False)` 有桌面变化时 ~5ms。

**⇒ "QSV 零拷贝"这个优势在现有采集路径下拿不到。** 两条子路：

| | 子路 A：保留 dxcam + QSV `IN_SYSTEM_MEMORY` | 子路 B：原生 DXGI + QSV `IN_VIDEO_MEMORY` |
|---|---|---|
| 采集 | dxcam（numpy BGR） | 自实现 `IDXGIOutputDuplication` 拿 `ID3D11Texture2D` |
| 送编码器 | CPU 侧 BGR→NV12（**实测 3.97~6.41ms**）+ 上传 | `MFXVideoCORE_SetHandle(MFX_HANDLE_D3D11_DEVICE)`，纹理直接进编码器 |
| 色彩转换 | CPU（cv2 或 MFX VPP） | **QSV VPP 硬转换**（输入 `MFX_FOURCC_RGB4`） |
| 缩放（mid/low 档） | CPU cv2.resize | **QSV VPP 硬缩放** |
| 变化检测 | 现有像素比对（微改后 1.09ms） | **DXGI 脏矩形，近乎免费** |
| 采集开销 | ~5.6ms | **~1ms**（仅 AcquireNextFrame + 元数据） |
| 工作量 | 小（只加编码器） | **大（重写级，见 §4.4 完整清单）** |
| 预期 tick | **19.9ms（50fps）** | **5~8ms（60fps 有余量）** |

**结论：子路 A 是阶段二的过渡方案（50fps），子路 B 是阶段三的必做项（60fps）。**

**关于 `MFX_FOURCC_RGB4` 与 DXGI `B8G8R8A8` 的字节序**：MFX 的 `RGB4` 在小端内存布局上为 B,G,R,A，与 DXGI `DXGI_FORMAT_B8G8R8A8` 一致。**但这必须由工部实测确认**（若不一致则需 VPP 交换通道或用 `MFX_FOURCC_BGR4`），**不得凭推断**。

### 4.3 QSV 低延迟参数集（工部须实测调优，下为起始值）

```
MFXVideoENCODE_Init:
  mfx.CodecId            = MFX_CODEC_AVC
  mfx.TargetUsage        = MFX_TARGETUSAGE_SPEED      (1，最快)
  mfx.TargetKbps         = high 12000 / mid 6000 / low 3500
  mfx.MaxKbps            = 同上 ×1.25
  mfx.RateControlMethod  = MFX_RATECONTROL_CBR（或 VBR + MaxKbps）
  mfx.GopPicSize         = 120            # 2s @60fps
  mfx.GopRefDist         = 1              # 无 B 帧
  mfx.NumRefFrame        = 1
  mfx.IdrInterval        = 0              # 每个 GOP 头都是 IDR
  mfx.GopOptFlag         = MFX_GOP_STRICT  # 【皇帝 P7 更正】严格 GOP，保证 IDR 按周期精确出现
  mfx.EncodedOrder        = 0              # 不重排
  mfx.LowPower           = 1
  mfx.FrameInfo          = 1920×1200, MFX_FOURCC_RGB4（或 NV12）, 60/1
  IOPattern              = MFX_IOPATTERN_IN_VIDEO_MEMORY（子路 B）/ IN_SYSTEM_MEMORY（子路 A）
  mfx.CodecProfile       = MFX_PROFILE_AVC_HIGH, Level = 50 (5.0)
延伸：
  MFXVideoENCODE_Reset   在档位/分辨率切换时
  MFXVideoENCODE_EncodeFrameAsync + MFXVideoCORE_SyncOperation
  强制 IDR：mfx.Ctrl.FrameType = MFX_FRAMETYPE_IDR（客户端重连 / 丢帧恢复时）
```

**⚠️ 皇帝 P7 更正（样本与生产必须完全一致）**：皇帝先前给工部的「无限 GOP」是**错的**。生产与离线样本**一律**采用 `IdrInterval=0` + `GopPicSize=120`（60fps 下 2s）+ **`GopOptFlag=MFX_GOP_STRICT`** + `GopRefDist=1`（无 B 帧，SPS/PPS 内联于每个 IDR）。**样本必须与生产使用同一套 QSV 参数集**，否则样本不能代表生产码流（正是中书省与门下省共同追问"码流来源"的要点）。

**验收要点**：`GopRefDist=1`（无 B 帧）+ `EncodedOrder=0` ⇒ 解码端无重排延迟；`IdrInterval=0` + `GopPicSize=120` + `MFX_GOP_STRICT` ⇒ 严格保证最坏 2s 内必出 IDR；**`mfx.Ctrl.FrameType` 只作用于下一个编码帧，已在 pipeline / socket 中在飞的帧不受影响**（见 §5.3 丢帧恢复语义）。

### 4.4 原生 DXGI 采集：完整自实现清单（**漏列即为低估工作量**）

现有 `dxcam` 承担的职责，改为原生后必须自己实现。**共 13 项**（v2.0 原列 8 项；**锦衣卫审查补入 5 项，已核验属实**）。

> **⚠️ 定位方式变更**：工部 23:13 改动后 `screen_bridge.py` 行号大面积漂移（见 §9.1 映射表）。**本节及全文一律用「函数名 + 代码片段」定位，不再依赖行号。**

| # | 职责 | 现有实现位置（函数名） | 原生实现要点 |
|---|---|---|---|
| 1 | **输出匹配** | `_find_output(fac, devname)`，按 GDI 设备名（`\\.\DISPLAY15`）匹配，**绝不硬编码 device/output 下标** | `IDXGIFactory1::EnumAdapters` → `EnumOutputs` → `IDXGIOutput::GetDesc().DeviceName` 比对。**必须保留"绝不硬编码下标"的性质**（拓扑会变） |
| 2 | **拓扑变化重建** | `_acquire_factory(refresh)`（dxcam 0.3.0 `DXFactory` 是 Singleton，只在 `__init__` 枚举一次 DXGI） | 自己持有 `IDXGIFactory1` + 适配器/输出列表；VDD ADD/REMOVE 后重新枚举。**注意隐患 6（见 §7）** |
| 3 | **旋转对齐** | dxcam `Output.rotation_mapping` / `surface_size` | `DXGI_OUTPUT_DESC.Rotation`（0/90/180/270）决定纹理尺寸与坐标变换；虚拟屏当前 Rotation=0，但**必须实现并测试**，不能假设恒为 0 |
| 4 | **光标叠加** | `_cursor_info` / `_cursor_bitmap` / `_cursor_bitmap_scaled` / `_overlay_cursor` / `_draw_cursor`（BGR numpy 上 alpha 合成） | **改为独立光标通道**（§3.4）：`DXGI_OUTDUPL_FRAME_INFO.PointerPosition` + `GetFramePointerShape()` 取位图，随流发给平板本地绘制。**这同时消灭"光标移动强制整帧重编码"路径** |
| 5 | **ACCESS_LOST / 桌面切换恢复** | dxcam `dxgi_errors.py` / `display_recovery.py` / `output_recovery.py` | `DXGI_ERROR_ACCESS_LOST`（锁屏、分辨率变更、全屏独占、另一进程抢占 Duplication）→ 重建 Duplication；`DXGI_ERROR_WAIT_TIMEOUT` 是正常的"无新帧"。**现有 `_fatal_capture` 的 5s 兜底拆除逻辑必须保留** |
| 6 | **脏矩形**（皇帝追加） | 无（现为像素比对） | `AcquireNextFrame` 返回的 `DXGI_OUTDUPL_FRAME_INFO.TotalMetadataBufferSize` + `GetFrameDirtyRects()` / `GetFrameMoveRects()`。**dxcam 的 `_libs/dxgi.py` 已声明这些 vtable 方法但 `core/` 从不调用** ⇒ 可复用类型声明，不可复用逻辑 |
| 7 | **staging / pitch 对齐**（中书省追加） | dxcam `stagesurf.py` | `ID3D11DeviceContext::Map` 返回的 `RowPitch` **≠ width×4**，逐行处理必须按 pitch 走；`D3D11_USAGE_STAGING` + `D3D11_CPU_ACCESS_READ`；`Unmap` 时机 |
| 8 | **设备与线程安全**（中书省追加） | dxcam `Device.im_context` + `_multithread_guard()` | 自建 `ID3D11Device` 需 `D3D11_CREATE_DEVICE_BGRA_SUPPORT`；多线程访问需 `ID3D11Multithread` 保护；`AcquireNextFrame`/`ReleaseFrame` 时机（dxcam 注释指出**早 release 会导致 frame pacing 问题**）；COM 对象生命周期（`comtypes` 或手写 vtable） |
| **9** | **【锦衣卫补】DPI 感知** | `_ensure_dpi_aware()`（`PER_MONITOR_AWARE_V2 = -4`），在 `_serve_mjpeg` / 虚拟屏创建 / 输入注入等**四处**调用 | 原生路径**必须在创建 Duplication 之前、且在所有涉及坐标换算的线程入口**调用同一套 DPI 感知设置。**漏则光标坐标与虚拟屏 rect 换算全错**（光标会整体偏移，且偏移量随系统缩放变化）⇒ 验收必须含"缩放 125%/150% 下光标命中"构造场景 |
| **10** | **【锦衣卫补】错误码全集** | dxcam `dxgi_errors.py` 已处理全部码 | 除 `ACCESS_LOST` / `WAIT_TIMEOUT` 外，**必须一并处理**：`DXGI_ERROR_DEVICE_REMOVED`、`DXGI_ERROR_NOT_FOUND`（输出消失/VDD 被移除）、`DXGI_ERROR_SESSION_DISCONNECTED`（RDP/会话切换）、`DXGI_ERROR_UNSUPPORTED`（该输出不支持 Duplication）。**每个码都要有明确处置：重建 / 降级回 dxcam / 如实回报 `status.error`，不得吞掉** |
| **11** | **【锦衣卫补】与 QSV 共享同一 `ID3D11Device`** | 无（现无 QSV） | `MFXVideoCORE_SetHandle(MFX_HANDLE_D3D11_DEVICE, ...)` **必须传入 Duplication 所用的同一个 `ID3D11Device`**。若两者各建一个 device，纹理无法在零拷贝路径上传递，**"零拷贝"当场不成立**（会退化为跨 device 拷贝）。⇒ 采集层与编码层必须共用 device，且**在代码层加断言**（同一指针），验收项见 §6 阶段三 2 |
| **12** | **【锦衣卫补】`GetFrameMoveRects` 语义** | 无 | **move rect ≠ dirty rect**：move rect 表示"某矩形从源区搬到了目标区"，**源区与目标区都必须视为脏区**（源区要补背景、目标区要画新内容）。只把 move rect 当 dirty rect 处理会漏掉源区 ⇒ 出现残影/拖尾。构造性反例见 §6 阶段三 3 |
| **13** | **【锦衣卫补】pts 推导** | 无（MJPEG 无 pts） | `DXGI_OUTDUPL_FRAME_INFO.AccumulatedFrames`（本次更新累积的帧数）与 `LastPresentTime` 用于推导 pts 与"是否漏帧"：若 `AccumulatedFrames > 1`，说明中间有帧被合并，**不得当作单帧推进 pts**；pts 语义须与 §5.2 的 `pts_us` 一致（微秒、单调递增） |

**未列入以上 13 项的工作量即为低估。** 阶段三的排期必须按"重写级"估。

**【皇帝新裁 · 阶段三强制项】** 除上述 13 项外，阶段三还必须满足两条**接口断言**（工部已在 `_encode_tier` 落地 `owned` / `keep_clean`，原生路径不得破坏）：
1. **`frame.shape[2] == 3` 断言 / BGRA 显式处理**：编码入口必须显式校验通道数——BGR 三通道走 `MFX_FOURCC_BGR4`/`RGB4` 对应路径，**BGRA 四通道必须显式处理**（丢弃 alpha 或走 VPP），**不得靠"通常都是 3 通道"的隐含假设**。原生 DXGI 的 staging 纹理天然是 `B8G8R8A8`（4 通道），**与现有 dxcam BGR 三通道不同** ⇒ 这是阶段三最易出错的一处。
2. **`owned` + `keep_clean` 接口断言**：调用编码器时必须显式传 `owned=` / `keep_clean=`，且原生路径下 `owned` 语义必须重新确认——**原生路径的帧若不再是"可安全原地修改的私有副本"，就必须传 `owned=False` 或先拷贝**，否则会写坏 Duplication 的 staging 纹理。

### 4.5 脏矩形方案三问（皇帝第四节，SPEC 正面回答）

**问 1：脏矩形 vs `cv2.max` 逐通道归并（1.09ms），收益是否值得？**

**值得，且收益不止于耗时。** 理由：

| | 像素比对（微改后） | DXGI 脏矩形 |
|---|---|---|
| 耗时 | 1.09ms（480×300 小图） | **~0.1ms**（读元数据 buffer） |
| 前提 | 需要 CPU 侧拿到帧（**强制 staging 回读**） | **不需要 CPU 回读**——这是零拷贝的前提 |
| 精度 | 采样步长 4，可能漏检亚采样级变化（现有 `CHANGE_STEP=4`/`CHANGE_DIFF=10`/`CHANGE_PIXELS=2`） | **驱动给的真值，无漏检** |
| 额外收益 | — | 脏矩形可用于**局部重编码**（只编码变化区域），进一步降低码率与编码耗时 |

**关键**：脏矩形的真正价值不是省 1ms，而是**它是"不需要 CPU 回读"的必要条件**——没有脏矩形就必须回读帧才能判断是否变化，零拷贝就不成立。**两者不是二选一：阶段二（保留 dxcam）用像素比对，阶段三（原生 DXGI）必须用脏矩形。**

**问 2：脏矩形为空但光标动了，怎么处理？**

**答：光标走独立通道（§3.4、§4.4 第 4 项），因此"光标动了"根本不需要出视频帧。**

具体：
- `DXGI_OUTDUPL_FRAME_INFO.PointerPosition.Visible` + `Position` + `LastMouseUpdateTime` 变化 ⇒ **只发一条光标消息**（type=2，见 §5.2），不编码、不出视频帧。
- 平板收到光标消息后移动本地光标图层。**光标延迟因此与视频帧率解耦**，光标可以按输入事件速率跟手（只要输入通道够快），即使视频只有 60fps。**注意：这是输入事件速率，不是屏幕刷新率指标；平板系统仍锁 60Hz，本 SPEC 不把任何高于 60fps 的数字作为验收指标。**
- 现有"光标移动强制出帧"的三条路径全部退役：`_cursor_key` / `force`、`FORCE_AFTER_INPUT_S=0.25`（常量区）、`_capture_loop` 中 `elif force and last_frame is not None` 分支。
- **注意**：若脏矩形非空且含光标旧位置区域，仍正常出帧；光标图层独立叠加，不依赖视频帧是否重绘该区域。
- **过渡期（阶段二，保留 dxcam）**：光标仍走现有 CPU 合成路径，但**光标位图按 `(hcursor, sx, sy)` 加缓存**（修隐患 4，见 §7）。

**【锦衣卫补 · 两条边界，缺一即出残影/错位】**：

1. **光标移出虚拟屏 rect 时必须隐藏。** `PointerPosition.Position` 落在虚拟屏 rect 之外（或 `Visible == FALSE`）时，服务端必须发 `visible=0` 的光标消息，平板端**隐藏本地光标图层**。
   - **现有 `_cursor_key(cur, rect)` 在光标出界时返回 `None` 的逻辑必须保留**（这是既有正确行为，原生化时极易被"简化"掉）。**构造性反例**：把光标从虚拟屏内拖到虚拟屏外，平板端光标必须消失，不得停在最后位置、不得飞到黑边上。
2. **光标形状变化也必须检测并下发。** 光标位置没动但形状变了（箭头→手型→I 形→沙漏），`PointerPosition` **不会**有任何变化。必须用 `IDXGIOutputDuplication::GetFramePointerShape()`（配合 `PointerPosition` 的 `lastPointerShapeId` / shape 大小变化）检测形状变化，并发 `type=2` 光标消息携带新位图（`shape_id` 递增）。
   - **构造性反例**：在虚拟屏上把鼠标从普通区域移到可点击区域（箭头→手型），位置变化 ≤2 像素 ⇒ 平板端光标形状必须同步改变，**不得因"位置没变"而漏发**。

**问 3：原生 DXGI + QSV + 脏矩形的理论 tick 估算？**

| 环节 | 估算 | 依据 |
|---|---|---|
| `AcquireNextFrame` + 元数据 | ~1.0ms | 中书省实测 `grab(copy=False)` 静态 med 0.12ms（含完整 staging+Map+cvtColor），纯 AcquireNextFrame 应更低；**保守取 1ms** |
| 脏矩形读取 | ~0.1ms | 元数据 buffer 拷贝 |
| QSV 编码（VPP 色彩转换 + 缩放 + H.264 编码） | ~3.0ms | **未实测**，按 SideScreen 公开数据 NVENC HEVC 3.6ms/帧类推，QSV UHD 630 应同级或略慢；**须工部实测** |
| 码流写出（HTTP chunked） | ~1.0ms | 12Mbps@60fps ≈ 25KB/帧 |
| **合计** | **≈5.1ms** | **60fps 预算 16.7ms，余量 3.3 倍** |

**⇒ 60fps 有充足余量。** 但这是**估算**，三个环节（QSV 编码耗时、VPP 转换、HTTP 写出）均未实测；阶段三验收以实测 tick 为准（§6）。

### 4.6 备选：NVENC（仅在 QSV 实测不达标时启用）

**启用前置条件（缺一不可）**：
1. 工部实测 QSV 对 1920×1200@60 的 H.264 支持或编码耗时**不达标**（`MFXVideoENCODE_Query` 返回不支持，或编码耗时 > 8ms）。
2. **必须先实测跨适配器 staging 开销**：Intel 适配器 staging 回读（CPU）→ 上传到 GTX 1650 显存。**若 staging > 10ms，NVENC 收益被吃掉甚至为负，直接放弃。**
3. 必须经 `NvEncodeAPICreateInstance` 取函数表间接调用（§2.4），**不得 GetProcAddress 直调**。
4. 需皇帝拍板是否接受跨适配器的额外 CPU 拷贝。

### 4.7 【锦衣卫补 · 致命项】`TARGET_FPS = 25` 是硬上限，击穿全文所有 fps 指标

**事实（中书省已独立核验，属实）**：`screen_bridge.py` 常量区（紧随 `KEEPALIVE_DUP`）：

```python
TARGET_FPS = 25                # 动态目标帧率（内容变化 / 光标移动 / 刚注入时按此节奏出帧）
TARGET_INTERVAL = 1.0 / TARGET_FPS          # = 40ms
ENC_BUDGET_MS = TARGET_INTERVAL * 1000.0    # = 40ms
```

`_capture_loop` 尾部节流：

```python
elapsed = time.perf_counter() - tick_start
remain = TARGET_INTERVAL - elapsed
if remain > 0:
    stop_evt.wait(remain)
```

**⇒ tick 无论降到多低，都会被 sleep 补回 40ms，帧率硬封顶 25fps。**

**生产实证**：`service.log` 的 `cap stat` 行 `ticks=117 pub=116 (23.1 fps)` / 5.0s 窗口 ⇒ 42.7ms/tick；皇帝亲核 23:21:46 那行 `ticks=122 pub=41 enc_avg=0ms`（无变化、纯 keepalive）⇒ 122/5.0s = **24.4 ticks/s，正贴 25 节奏**——节流真实生效。工部微改后单 tick 已降到 **22.38ms**，但**帧率一分不涨**（被 sleep 补回 40ms）。

**被击穿的指标（全部不可达，必须改口径或改节流）**：

| 位置 | 原文指标 | 判定 |
|---|---|---|
| §6 阶段 0 验收 2 | `fps_actual ≥ 35` | **不可达**（封顶 25） |
| §6 阶段二验收 2 | tick ≤ 20ms ⇒ `fps_actual ≥ 48` | **不可达** |
| §6 阶段三验收 1 | `fps_actual` 稳定 ≥ 58 | **不可达** |
| §0 / §6 排期表 | 「目标 60fps」「22→37 / 37→50 / 50→60」「19.9ms/50fps」「5~8ms/60fps」 | **在 `TARGET_FPS` 闸门打开前全部不成立** |

### 4.7.2 `ENC_BUDGET_MS` 代数绑定的第三重灾难（皇帝亲核，两省均未点破）

`ENC_BUDGET_MS = TARGET_INTERVAL * 1000.0`（`screen_bridge.py` 常量区）⇒ **改 `TARGET_FPS` 不是改一个数**：

- 若 `TARGET_FPS` 硬改为 **60** ⇒ `ENC_BUDGET_MS` → **16.67ms**。
- 而 high 档 `_encode_tier` 实测：**刑部离线 19.25ms**、**生产 `enc_avg` 24~34ms** ⇒ 远超 16.67ms。
- ⇒ `_auto_adapt` 连续 3 帧判 `over`（`enc_ms > ENC_BUDGET_MS`）⇒ **立即降档 high → mid**。
- 回升条件 `avg_enc < ENC_BUDGET_MS * 0.5 = 8.33ms`，mid 档远达不到 ⇒ **永久锁死在 mid 乃至 low**。
- **后果：画质从 1920×1200 无声跌到 1600×1000 / 1280×800，且永不回升。**

**皇帝裁决①：`ENC_BUDGET_MS` 必须与帧率彻底解耦。**
- 改为「**各档位编码耗时上限**」的**独立常量/配置**，**不得由 `1/TARGET_FPS` 推导**。
- 取值须由**工部实测各档 `enc_ms` 分布后定**（例如 high/mid/low 各自独立上限），在实测完成前**保持原默认 40ms 不变**（不改生产行为）。
- `_auto_adapt` 的降档/回升判定改用该独立上限，**并按档位取不同阈值**。
- **刑部回归项**：解耦前后 `mode=auto` 在相同输入下降档/回升行为一致；固定档（`high`/`mid`/`low`）不受影响。

### 4.7.3 动态目标 + CPU 保护设计（皇帝裁决②）

**`TARGET_FPS` 不得硬改为 60。**

理由：若 tick 仍 30~40ms 而 `TARGET_INTERVAL` 改为 16.7ms，则 `remain` 恒 < 0 ⇒ **完全取消 sleep** ⇒ 采集线程 CPU 空转抢 GIL，输入通道被饿死。**用户曾报「电脑卡死、鼠标动作缓慢」，此患不可重演。**

**设计**：
- `TARGET_FPS` 改为**动态目标**（可配置上限 `NEXUS_TARGET_FPS`，**默认仍为 25**；阶段二解耦后开放配置，阶段三灰度期按实测 tick 逐步上调，最高 60）。
- **动态追退守规则**：
  - tick 低（有充足余量）⇒ 目标上调追 60；
  - tick 高（接近或超过预算）⇒ **退守**目标帧率（提高 `TARGET_INTERVAL`），**保留最小 sleep 用于 CPU 保护**，绝不取消 sleep 空转。
  - 退守必须有**下限**（最小 sleep，例如 ≥ 1ms）与**回滞**（避免目标在 25↔60 间抖动），具体阈值由工部实测后定稿。
- **CPU 保护断言**：任何情况下 `_capture_loop` 每轮**不得 0 等待全速空转**；`status` 如实回报当前生效目标帧率。

### 4.7.4 三处显示/回报口径（统一，不得各说各话）

| 位置 | 字段/口径 | v3 要求 |
|---|---|---|
| `_status_view`（`/api/screen/status`） | 如实回报当前生效采集路径与降级状态（`stream` / `capture` / `capture_thread`，见 CONTRACT v2） | **既有字段语义一字不改，只增新字段** |
| `_quality_view`（`/api/screen/quality`） | **现有 `target_fps` 字段语义不变**（回报当前生效目标帧率）；新增 `enc_budget_ms`（解耦后的独立上限）、`target_kbps` / `max_kbps` | 不得用 `target_fps` 冒充实测 fps |
| `dashboard.html` 的 `fps_actual` 显示 | 必须标明**实测帧率**，并与 `quality.target_fps` 并列显示（或验收报告并列给出） | **任何 fps 验收报告必须同时给出 `target_fps` 与实测 fps，否则该数字无效** |

**禁止项**：
- ❌ **不得为通过验收私自调 `TARGET_FPS`**（属"为验收便利修改生产配置"，R20）。
- ❌ **不得用"关掉节流 / 取消 sleep"的方式刷 fps**（CPU 空转抢 GIL，饿死输入通道，违反 §5.4，重演"电脑卡死"）。
- ❌ **不得由 `1/TARGET_FPS` 推导 `ENC_BUDGET_MS`**（会导致画质无声降档锁死，D2）。
- ✅ **阶段 0 只测 tick，不测 fps**（微改的真实收益是 tick 降低，**fps 收益为 0**）；fps 类验收统一归阶段二（与 `TARGET_FPS` 解耦同批）。

**⇒ 本节是全文所有 fps 指标的**前置条件**。在闸门按本节开启前，任何"实测 fps 提升"都只是 tick 下降的副作用，不得写入验收。**

---

## 5. 传输协议

### 5.1 为什么替换 MJPEG

MJPEG `multipart/x-mixed-replace` 的问题：
- 每帧 400KB 级（high 档实测 413KB），60fps = 24.8MB/s，**逼近 USB 链路 31.5MB/s 实测上限**；H.264 12Mbps 只要 1.5MB/s。
- 每帧独立编码，无帧间预测 ⇒ 静态桌面也在持续发 400KB（现有 `KEEPALIVE_DUP=0.10` 保活机制就是为此）。
- `h.wfile.write(head + data + b"\r\n")`（`:2580`）每帧拼接 400KB bytes（工部已在修）。

### 5.2 新协议 NXS2（Nexus Stream v2）

**承载**：复用现有 `ThreadingHTTPServer`（`pc_agent.py` `Handler` 所在模块），新增 `GET /api/screen/stream`，`Content-Type: application/octet-stream`，`Transfer-Encoding: chunked`（或 `Connection: close` + 无 Content-Length 的裸流）。**不使用 WebSocket**（需在 `BaseHTTPRequestHandler` 上实现握手，且本方案是单向流，WebSocket 的双向能力用不上）。**不新增端口** ⇒ 规避隐患 5（见 §7）。

**客户端→服务端的控制请求另立独立端点**：`POST /api/screen/idr`（复用 8765 单端口、不新增 reverse），**不得在 NXS2 单向流里定义客户端→服务端的 type（见下）**。

**帧格式（24 字节定长头 + 变长 payload，小端）**：

```
offset size  field
0      4     magic      = b"NXS2"
4      1     type       1=AVC AU(Annex-B)  2=光标  3=参数集(SPS/PPS)  4=流配置  5=保活
                        【v3 删除 type=6】原「IDR 请求(客户端→服务端,保留)」自相矛盾：
                        GET chunked 是单向流，无回传通道；改由 POST /api/screen/idr 承担
5      1     flags      bit0=IDR/key  bit1=可丢弃(droppable)  bit2=最后一帧
6      2     reserved   = 0
8      4     seq        u32, 单调递增
12     8     pts_us     u64, 微秒
20     4     len        u32, payload 字节数
24     len   payload
```

**type=2 光标消息 payload**：
```
u16 x, u16 y, u16 hotx, u16 hoty, u8 visible, u8 shape_id, u16 w, u16 h, [BGRA w*h*4 仅当 shape_id 首次出现]
```

**【v3 补 · shape_id 无 ACK 的修正（皇帝 P9/严重五）】**：服务端无客户端 ACK ⇒ **不能靠"客户端回 ACK"决定是否发位图**。改为：
1. **形状状态按连接重置**：每条 `/api/screen/stream` 连接建立时，服务端把该连接的 `last_shape_id = None`（**隐式状态 = 客户端尚未收到任何形状**）⇒ **重连后第一条光标消息必带 BGRA 位图**，不论形状是否与上一条连接相同。
2. **`u8` 256 回绕处理**：`shape_id` 为 `u8`，从 255 回绕到 0 时**不得误判为"形状未变"**。服务端必须维护 `shape_id` 与当前位图字节的映射/哈希，**回绕时强制视为新形状并发位图**；客户端不得仅用 `shape_id > last_shape_id` 比较。
3. **构造性反例（铁律一）**：① 重连后首条 `type=2` 消息必须携带完整 BGRA 位图；② 人为令 `shape_id` 从 255 回绕到 0 且形状不同 ⇒ 客户端光标必须更新，不得保持旧形状。

**type=4 流配置 payload**：`u16 frame_w, u16 frame_h, u8 fps, u8 codec_id(1=AVC), u8 profile, u8 level, u32 bitrate_kbps`

### 5.3 丢帧策略（链路最多 1 帧在飞行）

**服务端**：
1. **单槽最新帧**：编码线程只保留最新一个 AU，viewer 线程读到就发，不排队（沿用现有 `_frame` 单槽 + `_frame_cond` 模型）。
2. **背压丢帧**：若 viewer 线程上一次 `write()` 尚未返回（socket 忙），**丢弃新到的非 IDR AU**；若新到的是 IDR，则**替换**待发帧（IDR 可独立解码）。
3. **【v3 修正 · 丢帧后恢复的正确语义】**：**一旦发生丢弃，必须「丢弃直到 IDR 实际产出并送达客户端」**。
   - **原 v2 说法作废**：「立即把下一帧强制为 IDR（`mfx.Ctrl.FrameType = MFX_FRAMETYPE_IDR`），保证客户端最多等 1 帧即可恢复」**不成立**。
   - **理由**：`mfx.Ctrl.FrameType` **只作用于下一个编码帧**；编码器 pipeline 与 socket 缓冲中**已在飞的帧仍引用被丢帧**，后续 P 帧不可解。丢一个 P 帧后，其后所有 P 帧都不可解，直到 IDR 真正产出并送达。
   - **正确执行**：触发强制 IDR 后，**标记"恢复中"并丢弃所有尚未送达的非 IDR AU（含已在途的 P 帧对应的 AU）**，**直到带 `flags & bit0(IDR)` 的 AU 实际写出并 flush**，才恢复发送。
   - **⇒ 阶段二验收的「丢 30 帧后 ≤ 2 帧恢复」不可达，已改为「恢复时间 ≤ 一个 GOP 周期且恢复前无花屏/错帧」**（§6 阶段二）。
4. **绝不发过期帧**：沿用 `FRAME_STALE_AGE=1.5`，新 viewer 不推超过该秒数的旧帧。
5. **GOP 规格（皇帝 P7 更正）**：`GopRefDist=1`（无 B 帧）+ `IdrInterval=0` + `GopPicSize=120`（60fps 下 2s）+ `GopOptFlag=MFX_GOP_STRICT`，**不再写"无限 GOP"**（§4.3）。

**客户端**：
1. `decodeQueueSize > 2` 时**暂停 `decode()`**（背压，不是丢帧）。
2. 收到 `flags & 可丢弃` 的 AU 且当前队列满 ⇒ 丢弃；**进入"等待 IDR"状态，丢弃所有非 IDR AU 直到收到 IDR**。
3. 连续丢帧 > N 或解码 error ⇒ **`POST /api/screen/idr` 请求服务端立即产 IDR**（复用 8765，不新增 reverse；**原 type=6 已删除**），然后继续等待 IDR 送达。

**超时**：viewer 写超时沿用 2.0s；`_peer_closed` 的 `select + MSG_PEEK` 断连探测沿用（0.25s 粒度）。

### 5.4 输入与视频的优先级

**输入必须优先于视频。** 措施：

1. **独立连接 + 独立线程**：`/api/input`（POST）与 `/api/screen/stream`（GET）是两条 TCP 连接，`ThreadingHTTPServer` 每连接一线程 ⇒ 视频写阻塞不会阻塞输入。
2. **视频写不得持锁**：`_serve_mjpeg` 现有实现已在 `with _frame_cond` 之外做 `h.wfile.write` ⇒ **该性质必须保留并写入回归**（若视频写持 `_frame_cond`，输入线程会在 `_publish` 上被拖死）。
3. **`TCP_NODELAY`（皇帝 P8 裁决口径）**：**服务端两条连接（`/api/input` 与 `/api/screen/stream`）均设 `TCP_NODELAY`**，避免 Nagle 与 delayed-ACK 叠加（40ms 级延迟）；**客户端依赖 Chromium 默认行为，不另设**。**服务端侧入回归项**（抓包或 socket 选项核查）。
4. **输入队列不堆积**：沿用 `INJECT_QUEUE_MAX=16` / `INJECT_TIMEOUT=0.30` / `INJECT_HANG_S=0.50`；满了回 200 `{"ok":false,"error":"input busy"}`，**绝不拖死请求线程**。
5. **视频流不得饿死输入线程的 GIL**：QSV `EncodeFrameAsync` 是异步的，编码等待期间必须释放 GIL（ctypes 调用默认释放 GIL）；**不得在 Python 层做 busy-wait 轮询**。

### 5.5 双栈并存（阶段一/二的关键设计）

**平板端必须同时支持 MJPEG 与 NXS2**，服务端同时保留 `/screen.mjpg` 与 `/api/screen/stream`：

- 平板启动时 `GET /api/screen/status`，读新增字段 `stream: {"nx2": true|false, "codec": "avc1.640032"}`。
- `nx2 === true` 且 `isSecureContext === true` 且两级 `isConfigSupported`（`prefer-hardware` / `no-preference`，**无 `prefer-software`**）至少一级通过 ⇒ 走 NXS2；**否则自动回退 `/screen.mjpg`，行为与今天完全一致。**
- 服务端在硬编未就绪（阶段一）时 `nx2: false`，平板走 MJPEG。**⇒ 阶段一可以独立上线、独立回滚，不依赖阶段二。**
- **⚠️ 运行期硬解失败必须也能回退**（R22，**但证据强度已按皇帝 P9 修正**）：当前 `prefer-software:false` 来自被铁律三证伪的 API，**不能证明真无软解**；阶段一 Step 1 须用**真实码流实测 `prefer-software`**。在实测完成前按保守设计：`VideoDecoder` 的 `error` 回调一旦触发，除重 `configure` + `POST /api/screen/idr` 外，**UI 必须给出可读原因并提供"回退兼容模式（MJPEG）"入口**，让用户可一键切回 `/screen.mjpg`；**不得静默黑屏**。若实测证明软解可用，则启用 `prefer-software` 兜底，R22 降级。

---

## 6. 分阶段实施（先平板、后电脑）

### 阶段 0 · 路线 A：微改（工部进行中，原生化的**强制前置**）

**为什么是前置**：36.6ms 的开销会吃掉硬编全部收益。皇帝已定：原生化改造必须排在微改之后。

**范围**：只改 `screen_bridge.py`，不动架构。

| # | 改动 | 位置 | 预期 |
|---|---|---|---|
| 0.1 | 变化检测改 cv2（`absdiff` + `split` + `cv2.max` 逐通道归并，**严格等价于 `max(axis=2)`**） | `:1878-1879` | 7.64 → 1.09ms |
| 0.2 | `:1872` 与 `:1683` 两次全帧 copy **合并为一次**（**不是删除**——`copy=False` 是复用缓冲，copy 必需） | `:1872`/`:1683` | 省 3.14ms |
| 0.3 | teardown 不丢线程引用 | `_teardown_task` | 修隐患 6 |
| 0.4 | MJPEG 不拼接 400KB（分次 `write` 或 `sendall`） | `:2580` | 降 GC 与拷贝 |

**验收标准（可量化）**：
1. `service.log` 的 `cap stat` 中 **`enc_avg` ≤ 12ms**（当前 14~25ms）。
2. 连续移动光标 3s，**`fps_actual` ≥ 35**（当前 17.2~24.0）。
3. **构造性反例（铁律）**：构造「仅单通道（R）差值 20、其余通道 0」的 4×4 测试帧，新旧实现的 `chg_n` **必须都是 16**。参考 `tablet/_probe/jw_changedet_equiv.py`。**仅凭真实帧抽样（两边都是 15000）不算通过。**
4. 三页导航、插上自动启用、断开自动退出**行为不变**（刑部回归）。
5. `copy=False` 复用缓冲的语义未被破坏：连续两次 grab 返回同一地址 ⇒ `:1872` 的 copy 仍存在。

**回滚**：`git revert` 单个 commit；改动仅限 4 处、无架构变更，回滚零风险。

### 阶段一 · 平板副屏硬解（**用户明令优先**）

> **⚠️ 开工前置（皇帝裁定）**：阶段一**暂不开工**。须待 ① 本 SPEC 三处必改 + 铁律三补入完成（**已完成**）、② 尚书省 **CONTRACT v2** 出台（含 `/api/screen/stream` 与 `/api/screen/selftest`）、③ 工部阶段 0 微改经刑部复验通过，之后方由**工部与礼部并行**开工。

**Step 0 — WebView 116 内运行时自检（✅ 阻断项已由礼部实测通过，本步降级为"上线前回归自检"）**

> **礼部已在 App 自有 WebView 116 实测确认（§2.3.1，皇帝亲验截图）**：`isSecureContext === true`（origin `http://127.0.0.1:8765`）、UA 含 `wv` 确为 App WebView、8 个 codec 在 `prefer-hardware` / `no-preference` 下全部 true、AVC Annex-B 可直喂、真实 `configure` → `state="configured"`、无任何 `DataError`。
> **⇒ 路线甲成立，Step 0 阻断项已解除。** 本步保留为**上线前回归自检**（防止 WebView 版本/ROM 升级后行为变化），**不再是阻断项，也不再包含已作废的 `prefer-software` 分支**。

在 `dashboard.html` 内加一个 `?probe` 自检分支（单文件、无外链），页面内执行并把结果渲染到 UI + `console.log`：

```js
// 必须逐项断言，不得凭版本号推断
var R = {secure: window.isSecureContext, hasVD: typeof VideoDecoder !== 'undefined'};
var cfgs = [['avc1.640032',1920,1200],['avc1.64002A',1920,1200],['avc1.640028',1920,1200]];
// ⚠️ 只探两级：prefer-hardware → no-preference。
// 礼部实测 prefer-software 在全部 8 个 codec 上均为 false（平板无任何软件解码器），
// 保留该分支属于死路代码，SPEC 明令删除（§3.3 纪律 2、§10）。
var modes = ['prefer-hardware','no-preference'];
```

**自检通过标准（全部满足）**：
1. `R.secure === true`
2. `R.hasVD === true`
3. `avc1.640032` @1920×1200 在**两级** `hardwareAcceleration` 中**至少一种** `supported === true`
4. 自检在 **App 自己的 WebView 116** 内执行（不是小米浏览器）——**铁律二**

**⚠️ 自检通过 ≠ 解码性能达标（铁律三）**：`isConfigSupported() === true` 只证明 API 认得 codec 字符串，**不证明能解该分辨率/帧率**（礼部实测 `avc1.640028` 即 L4.0 在 3840×2160 也报 true）。**任何性能结论必须来自 Step 1 的真实码流压测，不得来自 `isConfigSupported` / `configure` 成功。**

**自检不通过的处理**：`secure === false` 或两级模式**全部** `false` ⇒ 转路线乙（原生 SurfaceView + MediaCodec），并重新评估工作量与"行为不退化"风险，报皇帝裁决。

**已作废 / 已驳回的对策（不得再提）**：
- ❌ **(a) 改用 `http://localhost:8765`** —— 已作废：`isSecureContext` 已被礼部实测确认为 `true`，此问题不存在。
- ❌ **(b) 在 `pc_agent` 侧加 HTTPS 自签端点** —— **皇帝驳回**，且已无必要（同上）。
- ✅ **(c) 转路线乙** —— 保留为"真实解码彻底不可用"时的兜底（触发条件见 §3.2）。
- ❌ **(d) `prefer-software` 第三级降级** —— **死路**，礼部实测全部 false，SPEC 明令删除。
- ❌ **(e) 用平板自己的 `VideoEncoder` 造测试码流** —— **不可行**，礼部实测 `VideoEncoder` 在 avc1/hvc1 三种模式下全部 `supported:false`（平板只能解不能编）。

**注意**：平板 WebView 需 `usesCleartextTraffic="true"`（`AndroidManifest.xml` 已有）。

**Step 1 — 【铁律三强制】真实 H.264 Annex-B 码流解码压测（取代原"平板端回环自测"）**

> **原设计的"平板端回环自测（平板 `VideoEncoder` → `VideoDecoder` → canvas）"已整段删除**：礼部实测 `VideoEncoder` 在平板 WebView 116 的 avc1/hvc1 三种 `hardwareAcceleration` 下**全部 `supported:false`**，平板**只能解不能编**（§2.3.1、§3.4）。该自测在物理上无法执行。
> **中书省此前在小米浏览器测得的"硬解 257.7fps / drawImage 346.5fps"属替代环境结果（铁律二），已从本节删除，不得写入验收。**

**压测码流的来源（三选一，须在验收报告中注明用的是哪一种）**：
1. **离线预生成码流资产（推荐，阶段一不依赖阶段二）**：由工部/锦衣卫在**开发机**上用任意可用工具离线生成一段 H.264 Annex-B 测试码流（**1920×1200、含首个 IDR + 连续 P 帧、时长 ≥ 20s、60fps**），作为**只读二进制资产**提交到仓库，由服务端以新端点 `/api/screen/selftest` 吐出。**该端点复用 8765 单端口，不新增 `adb reverse` ⇒ 不触发隐患 5**（§7.1）。
2. **阶段二 QSV 就绪后**：用 QSV 实时产出的真实码流压测（口径与生产完全一致，为最终验收依据）。
3. ❌ **不得**用平板 `VideoEncoder` 生成（不可用）；❌ **不得**用 `isConfigSupported` / `configure` 成功代替压测（铁律三）。

**压测内容（在 App 自有 WebView 116 内执行，只有此处数字可写入验收）**：
- `VideoDecoder` 连续喂码流，统计**实际解出的帧数 / 秒**、**解码排队深度**、`error` 回调触发次数。
- 逐帧 `drawImage` 到 `<canvas>`，统计**实际绘制帧数 / 秒**与主线程最长阻塞。
- **同时喂 1920×1200 与 1280×800 两档**（对应 `high` / `low`）。
- 连续压测 ≥ 60s，记录显存/内存曲线（`adb shell dumpsys meminfo com.wb.monitor` **只读观测**，不改系统设置）。

**Step 2 — NXS2 客户端 + 双栈**

- 新增 `<canvas id="scrCv">` + NXS2 解析 + `VideoDecoder` 管线（**§3.3 五条纪律**）+ 光标独立图层。
- `mapXY()` 改用流配置帧的 `frame_w/frame_h`。
- `status.stream.nx2` 为 `false` 时**自动走 `/screen.mjpg`，行为与今天完全一致**。
- 服务端只需在 `_status_view()` 加 `stream` 字段（`nx2: false`），**不改采集/编码**。

**验收标准（可量化）**：
1. **【真实码流压测，铁律三】** WebView 116 内喂真实 1920×1200 H.264 Annex-B 码流，`VideoDecoder` **实际解出 ≥ 60 帧/秒**且 `drawImage` **实际绘制 ≥ 60 帧/秒**，`error` 回调触发 0 次。**不得以 `isConfigSupported === true` 或 `configure` 成功替代本项。**
2. **【处理余量】** 同上压测下，1280×800 档解码与绘制吞吐须 **≥ 60fps 目标的 2 倍**（作为余量验证；**不是**屏幕刷新率或显示帧率指标——平板锁 60Hz 且禁止修改刷新率）。
3. **【双栈回退】** 把 `status.stream.nx2` 强制置 `false` ⇒ P1 画面、三页导航、触摸注入、断连自动退出**全部与今天一致**（刑部逐项回归）。
4. **【压力】** 连续运行 10 分钟，`VideoFrame` 全部 `close()`，**无黑屏、无崩溃、无显存增长**（`dumpsys meminfo` 只读观测）。
5. **【解码器回收】** 静置 > 90s 后恢复操作，`error` 回调能触发重连并恢复出图；服务端在重连时**立即发 IDR**。
6. **【触摸精度】** 改造后 `mapXY` 在 1920×1200 与 1600×1000 两档下，归一化坐标与改造前的偏差 ≤ 1 虚拟屏像素（构造性反例：四角 + 中心 + 黑边内 5 点）。
7. **【无软解兜底的可观测性】** 人为制造硬解失败（见 §3.3 纪律 2 配套三条）时，UI **必须给出可读原因**并提供"回退 MJPEG"入口，**不得静默黑屏**。

**回滚**：`status.stream.nx2` 置 `false`（服务端一行），平板自动回退 MJPEG；或 `git revert` 平板端 commit。**双栈设计保证回滚不需要重装 APK。**

### 阶段二 · 电脑端 QSV 硬编（保留 dxcam，子路 A）

**范围**：新增 QSV 编码器模块 + `/api/screen/stream` 端点；**保留 dxcam 采集与 MJPEG 通道**。

**必须先实测的三项（皇帝准许转工部，不得凭推断写入验收）**：
1. **`MFXVideoENCODE_Query` 对 1920×1200@60 的 H.264 支持**（锦衣卫未创建编码器故未测）。
2. **dxcam BGR numpy → NV12 的色彩转换开销**（中书省实测 cv2 `BGR2YUV_I420` med 3.97~6.41ms）与 `IOPattern` 取 `IN_SYSTEM_MEMORY` / `IN_VIDEO_MEMORY` 的取舍。
3. **QSV 实际编码耗时 vs JPEG 软编 15.9ms 的净收益**。

**验收标准（可量化）**：
1. `MFXVideoENCODE_Query` 对 1920×1200@60 H.264 High@L5.0 返回支持。
2. **tick ≤ 20ms**（预期 19.9ms）⇒ `fps_actual` ≥ 48。
3. QSV 编码单帧 ≤ 5ms（相对软编 15.9ms 净收益 ≥ 10ms）。
4. **码流正确性**：平板端 NXS2 硬解出图，与 MJPEG 通道**同屏对比**（同一时刻截图，画面内容一致，无花屏/绿条/错位）。
   - **【皇帝裁定 Q5】不得为验收便利修改生产配置。** 刑部验收时**临时**把 `MAX_VIEWERS` 从 2 调到 3、**测完立即改回 2**，并在 QA 报告里注明"验收期间曾临时调整 `MAX_VIEWERS=3`，已恢复为 2"。**皇帝会亲自核查是否恢复。**
5. **IDR 恢复**：强制丢 30 帧后，画面在 **≤ 2 帧**内恢复（依赖 §5.3 的强制 IDR）。
6. **光标**：光标消息驱动的本地绘制，光标位置与电脑端实际位置偏差 ≤ 2 虚拟屏像素；光标位图按 `(hcursor, sx, sy)` 缓存（修隐患 4）。
7. MJPEG 通道仍可用（双栈），`/api/screen/quality` 的三档仍生效，且**回报分辨率与码率双字段**（`frame_w/frame_h` + 新增 `target_kbps`/`max_kbps`，见 §2.5）。
8. **三档码率实测**：按 §2.5 的 12/6/3.5 Mbps 起始值实测"文字锐度 vs 码率"曲线并定稿；`MaxKbps` 为硬上限，单帧峰值不得突破。

**回滚**：`status.stream.nx2` 置 `false` ⇒ 平板回退 MJPEG；QSV 编码器模块通过 feature flag 关闭，dxcam + JPEG 链路原样保留。

### 阶段三 · 原生 DXGI + 脏矩形 + 零拷贝 QSV（**必做，否则 60fps 无望**）

**范围**：按 §4.4 的 **8 项完整清单**重写采集层；QSV 改 `IN_VIDEO_MEMORY`；脏矩形替代像素比对；光标走独立通道。

#### 【强制项】阶段三必须"可切换"，不得删除 dxcam 路径（皇帝加为硬约束）

> **原生 DXGI 采集路径与 dxcam 采集路径必须并存，由配置开关控制，阶段三不得删掉 dxcam 路径。**

**理由**：阶段三是重写级改动，一旦原生路径在某个场景失效（如 ACCESS_LOST 恢复没做好、某显卡驱动下脏矩形行为异常），用户必须能**立刻退回能用的旧路径**，而不是等一个补丁。

**实现要求**：
1. 配置开关 `NEXUS_CAPTURE=dxgi|dxcam`（环境变量，或 `config` 文件），**默认 `dxgi`**，但 `dxcam` 必须随时可用。
2. **两条路径共用同一套下游**（QSV 编码器、NXS2 输出、光标通道、status/quality 接口），切换只影响"帧从哪来"。
3. 运行时切换必须**无需重启服务**（或至少：改开关后 `POST /api/screen/stop` → `start` 即可生效）。
4. `/api/screen/status` 必须如实回报当前采集路径（新增字段 `capture: "dxgi"|"dxcam"`），**不得假报**。
5. **回归项**：两条路径都必须通过 §6 阶段三的 8 项职责验收中与自身相关的部分（dxcam 路径免检脏矩形与零拷贝）。
6. 若原生路径连续失败（`OPEN_FAIL_LIMIT` 类逻辑），**自动降级回 dxcam** 并在 `status.error` 中如实说明"原生采集失败，已降级 dxcam"，**不得直接拆除副屏**。

**验收标准（可量化）**：
1. **tick ≤ 10ms**（估算 5.1ms）⇒ **`fps_actual` 稳定 ≥ 58**，且 60s 内无低于 55 的窗口。
2. **零拷贝可证**：编码路径上不存在 CPU 侧全帧拷贝（用 `MFXVideoCORE_SetHandle` + `IN_VIDEO_MEMORY`，并在代码层断言无 `frame.copy()` / `ascontiguousarray` 全帧调用）。
3. **脏矩形正确性（构造性反例，铁律）**：
   - 构造「只有 1 个 4×4 像素块变化」的帧 ⇒ 脏矩形必须恰好覆盖该块，出帧。
   - 构造「全屏变化」的帧 ⇒ 脏矩形覆盖全屏，出帧。
   - 构造「完全无变化」的帧 ⇒ 脏矩形为空，**不出帧**（只发保活）。
   - **不得仅凭真实帧抽样。**
4. **光标独立**：桌面静止、仅移动光标 ⇒ **不出视频帧**（只发光标消息），平板光标跟手；光标延迟 ≤ 1 帧。
5. **8 项职责逐项验收**：输出匹配（拓扑变化后仍能匹配 `\\.\DISPLAY15`）、拓扑重建、旋转（强制测 Rotation=90 的构造场景）、ACCESS_LOST 恢复（锁屏/改分辨率后自动恢复）、staging pitch、线程安全。
6. **拓扑鲁棒**：VDD ADD/REMOVE 循环 10 次，每次都能在 2.6s 内稳定出帧（沿用 `_wait_settled`）。
7. **故障收敛**：相机打不开持续 > 5s ⇒ 自动拆除并 `status.error` 如实回报（沿用 `OPEN_FAIL_LIMIT=5.0`，**不假活**）。
8. **【可切换性】**：把 `NEXUS_CAPTURE` 从 `dxgi` 切到 `dxcam` 再切回，**两条路径都能正常出帧**；`status.capture` 如实回报；切换过程不崩溃、不留悬挂线程、不泄漏 D3D/COM 对象（连续切换 10 次，`status` 无异常、`service.log` 无异常堆栈）。

**回滚**：**配置开关切回 `NEXUS_CAPTURE=dxcam` 即恢复阶段二状态（强制项，非可选项）。** 阶段三必须与阶段二并存，**不得删除 dxcam 路径**。

### 阶段排期与依赖

```
阶段0（微改）──▶ 阶段一（平板硬解，双栈）──▶ 阶段二（QSV，子路A）──▶ 阶段三（原生DXGI+脏矩形）
   ↑ 强制前置            ↑ 用户明令优先              ↑ 依赖阶段一的 NXS2 客户端        ↑ 60fps 唯一路径
```

| 阶段 | 预期 tick | 预期 fps | 风险 | 回滚成本 |
|---|---|---|---|---|
| 0 | 36.6 → 27.0ms | 22 → **37** | 零架构风险 | 极低（4 处微改） |
| 一 | — | 解码侧不再是瓶颈 | **中高**（Step 0 阻断项已由礼部实测解除；**真实码流解码吞吐仍未实测（铁律三）**；且**无软解兜底，硬解失败即黑屏（R22）**） | 低（`nx2:false`） |
| 二 | 27.0 → 19.9ms | 37 → **50** | 中（QSV 能力未实测） | 低（feature flag） |
| 三 | 19.9 → **5~8ms** | 50 → **60** | **高（重写级，8 项自实现）** | 中（保留 dxcam 路径） |

**三种组合的投入产出（皇帝第三节，SPEC 已重算）**：

| 方案 | tick | fps |
|---|---|---|
| 仅微改 | 27.0ms | 37 |
| 仅 QSV（保留 dxcam） | 29.5ms | 34 |
| **微改 + QSV（保留 dxcam）** | **19.9ms** | **50** |
| **微改 + QSV + 原生 DXGI + 脏矩形** | **5~8ms** | **60** |

**⇒ 阶段三必做，否则 60fps 无望。** QSV 不是"可选优化"。

---

## 7. 风险清单

### 7.1 既有隐患（皇帝明令必须写入）

| # | 隐患 | 位置 | 缓解 |
|---|---|---|---|
| **隐患 3** | `DEFAULT_QUALITY_MODE="high"`（`:109`），而 `_auto_adapt` 仅在 `mode=="auto"` 时调用（`:1909`）⇒ **默认配置下 `ENC_BUDGET_MS`(40ms) 的"编码跟不上就降档"保护从不触发，high 档掉帧无兜底** | `:109`/`:1909` | 阶段 0 增加：即使 `mode` 为固定档，也在 `enc_ms` 连续超预算时**记录告警日志**（不改变用户选定档位）；阶段二改为码率自适应（CBR + MaxKbps），使"跟不上"体现在码率而非掉帧。**不得静默降档改变用户选择。** |
| **隐患 4** | `_cursor_bitmap_scaled`（`:1564`）对 mid/low 档**每次都重算** `cv2.resize` + float32 预乘，**无按 `(hcursor, sx, sy)` 的缓存**；high 档因 sx=1.0 提前返回故未暴露，**一旦降档/切档即每帧重算** | `:1564` | 阶段 0/二 增加 `(hcursor, round(sx,4), round(sy,4))` → 缩放后位图的 LRU 缓存（容量 16）。**构造性反例：切到 mid 档后连续 100 帧，`_cursor_bitmap_scaled` 的重算次数必须为 1。** |
| **隐患 5** | 现仅 `tcp:8765` 一条 reverse（`monitor_service.py:227` `ensure_reverse`）。原生化若新增视频流端口，**必须同步在 `ensure_reverse` 补建 + 丢失重建**，否则"插上自动启用"退化 | `monitor_service.py:227` | **本 SPEC 的 NXS2 复用 8765 单端口（§5.1），从设计上规避此风险。** 若未来确需新端口，必须同时改 `ensure_reverse` 并加"reverse 丢失自动重建"回归项。 |
| **隐患 6** | `_acquire_factory(refresh=(attempt > 0))`（`:1243`）—— 第 0 次不刷新，若上一轮 teardown 留下陈旧 `_dx_factory`，**首次必失败并浪费 0.25s** | `:1243` | 阶段 0 修正：teardown 时置 `_dx_factory = None`（不留陈旧单例），使第 0 次不刷新也安全。**构造性反例：连续 start/stop 10 次，第 1 次就成功。** |

### 7.2 本 SPEC 新增风险

| # | 风险 | 影响 | 缓解 |
|---|---|---|---|
| R1 | ~~WebView 116 内 `isSecureContext` / `isConfigSupported` 与小米浏览器不一致~~ | **【已关闭】** 礼部已在 App 自有 WebView 116 实测：`isSecureContext === true`、8 codec 在 `prefer-hardware`/`no-preference` 全 true、真实 `configure` → `configured`（§2.3.1）。**残留面**：WebView/ROM 升级后行为可能变化 ⇒ 保留 `?probe` 为**上线前回归自检**（§6 阶段一 Step 0），**不再是阻断项** |
| R2 | **HEVC 在 WebCodecs 下需 hvcC `description`** —— **【已推翻】** 礼部实测带/不带 `description` 结果**完全相同，均 true，无 `DataError`**（中书省先前结论系在小米浏览器 Chrome 135 替代环境测得，违反铁律二，已作废，§2.3.2） | 不影响主线 | **主编码维持 H.264 Annex-B**（皇帝裁定，理由见 §2.3.3 三条）。**残留未验证项**：**真实 HEVC 码流解码是否报 `DataError`，至今无人验证**（礼部只测了 `isConfigSupported` + `configure`）⇒ HEVC 列为"待真实码流压测后再议"，本 SPEC 不采用 |
| R3 | **QSV 对 1920×1200@60 的支持未实测** | 阶段二阻断 | `MFXVideoENCODE_Query` 作为阶段二 step 0；不支持则降分辨率或转 NVENC（§4.6，含 staging 实测前置） |
| R4 | **QSV 编码耗时未实测**（估算 3ms） | 60fps 目标落空 | 阶段二/三验收以实测 tick 为准；不达标则先优化参数（`TargetUsage=1`、`LowPower`），仍不达标转 NVENC |
| R5 | **NVENC 跨适配器 staging 开销未知** | NVENC 收益可能为负 | §4.6 前置条件 2：**staging > 10ms 直接放弃 NVENC** |
| R6 | **原生 DXGI 的 8 项自实现工作量被低估** | 阶段三排期失控 | §4.4 完整清单 + 逐项验收（§6 阶段三 5）；阶段三必须保留 dxcam 路径可回滚 |
| R7 | **脏矩形语义误用**（如把 `DXGI_ERROR_WAIT_TIMEOUT` 当错误、或把空脏矩形当"无变化"却漏发保活） | 漏帧/假活 | 构造性反例验收（§6 阶段三 3）；保活帧（type=5）独立于脏矩形 |
| R8 | **`VideoFrame` 未 `close()` 撑爆显存** | 运行数分钟后黑屏/崩溃，不立刻报错 | 纪律 3 + 10 分钟压力测试（§6 阶段一 4）+ `dumpsys meminfo` 只读观测 |
| R9 | **Chrome 回收闲置 >1min 的解码器，报 `QuotaExceeded`** | 静置后黑屏 | 纪律 4 + 验收项 5；服务端必须能在重连时立即发 IDR |
| R10 | **`mapXY` 改造引入触摸偏移** | 副屏点击错位 | 验收项 6：5 点构造性比对，偏差 ≤ 1 虚拟屏像素 |
| R11 | **QSV DLL 路径随驱动更新变化** | 静默失效 | **禁止硬编码路径**，用注册表 CLSID 定位（§2.4）；启动时校验并在 `status.error` 如实回报 |
| R12 | **`MFX_FOURCC_RGB4` 与 DXGI `B8G8R8A8` 字节序不一致** | 画面红蓝互换 | 工部必须实测确认（§4.2）；不一致则用 VPP 交换或 `MFX_FOURCC_BGR4` |
| R13 | **双栈并存引入状态机复杂度** | 回退路径失效 | 验收项：强制 `nx2:false` 后行为与今天完全一致（刑部逐项回归） |
| R14 | **GIL/定时精度被误判为瓶颈** | 优化方向错误 | 已实测排除：中书省测 `read_gpu_engines` 199.5ms 但最大阻塞间隙仅 2.4ms；`Event.wait(10ms)` med 10.89ms。**不要在这两处花时间。** |
| R15 | **QSV 异步编码期间 Python 层 busy-wait 抢 GIL** | 输入通道被饿死 | §5.4 第 5 条：必须用 `MFXVideoCORE_SyncOperation` 或条件变量，**不得 Python 层轮询** |
| R16 | **`prefer-hardware` 可能直接 `unsupported`（Chromium bug 1325659）** | 硬解不可用 | **纪律 2：两级降级（`prefer-hardware` → `no-preference`），任一可用即 configure。** ⚠️ **第三级 `prefer-software` 已被礼部实测证伪为死路（8 个 codec 全部 false），SPEC 明令删除该分支**（§3.3 纪律 2、§10） |
| **R22** | **【新增·高】平板 WebView 116 没有任何软件解码器 —— 硬解失败即黑屏，无降级路径** | 一旦硬解失败（设备被占用、显存不足、解码器被回收、ROM 升级后驱动异常），**没有任何软件兜底**，用户看到的是纯黑屏 | 礼部实测：`prefer-software` 在全部 8 个 codec 上一律 `false`（§2.3.1）。**缓解三条（缺一即退回）**：① `error` 回调必须捕获并**在 UI 给可读原因**（不得静默黑屏）；② 服务端收到重连/异常信号时**立即发 IDR**；③ UI 提供**"回退 MJPEG"入口**，并保证 `status.stream.nx2=false` 的双栈回退路径始终可用（§5.5）。**验收项见 §6 阶段一 7。** |
| **R23** | **【新增·高】误用 `isConfigSupported` / `configure` 成功推断解码性能（违反铁律三）** | 阶段一"验收通过"但真实 1920×1200@60 码流解不动，上线即卡死 | **铁律三（§1.3）**。`isConfigSupported()===true` 只证明 API 认得 codec 字符串，**不证明能解该分辨率/帧率**（礼部实测 L4.0 在 3840×2160 也报 true）。**缓解**：§6 阶段一验收标准 1 强制为**真实码流压测**；Step 1 明确码流来源与禁令；**任何基于 `isConfigSupported` 的性能推断一律无效** |
| R17 | **视频写持 `_frame_cond` 阻塞输入** | 输入延迟飙升 | §5.4 第 2 条写入回归项（现有实现已在锁外写，必须保持） |
| R18 | **阶段三删除 dxcam 路径或开关失效**（皇帝强制项） | 原生路径一旦失效，用户无退路，副屏直接不可用 | **§6 阶段三「【强制项】可切换」6 条实现要求 + 验收项 8**；`status.capture` 如实回报；原生路径连续失败自动降级回 dxcam，**不得直接拆除副屏** |
| R19 | **把"替代环境"的探测结果写入验收**（违反铁律二） | 验收通过但生产失效 | 铁律二（§1.3）；§2.3 结论 3 与 §9 已明确标注中书省的小米浏览器探测"仅作方向性参考"；**只有礼部 WebView 116 实测结果可写入验收** |
| R20 | **为验收便利修改生产配置**（如长期把 `MAX_VIEWERS` 改 3） | 生产约束被污染 | 皇帝裁定 Q5：刑部临时改、**测完立即改回**、QA 报告注明；**皇帝会亲自核查是否恢复** |
| R21 | **硬编三档码率（12/6/3.5 Mbps）文字锐度不足** | "清晰"档名不副实 | §2.5 标注"待实测"；实测后允许 `high` 上调至 20~25 Mbps（仍仅占 USB 36MB/s 的 8.7%）；`MaxKbps` 为硬上限 |

---

## 8. 开放问题与皇帝裁定

**五个开放问题已全部裁定，本节保留裁定结果作为执行依据。**

| # | 问题 | **皇帝裁定** | 落实位置 |
|---|---|---|---|
| **Q1** | 若阶段一 step 0 实测 `isSecureContext === false`（127.0.0.1 经 adb reverse 在 **WebView 116** 内不被视为 secure），如何应对？ | **【已解决 · 前提不成立】** 礼部在 App 自有 WebView 116 实测 **`isSecureContext === true`**（origin `http://127.0.0.1:8765`，UA 含 `wv` 确为 App WebView）。**路线甲成立，Step 0 阻断项解除。**<br>**(a) 改 `http://localhost` —— 已作废**（问题不存在）。<br>**(b) 加 HTTPS 自签端点 —— 皇帝驳回**（新增 reverse 端口触发隐患 5 + 自签证书信任链问题，代价大于收益），且**已无必要**。<br>**(c) 转路线乙 —— 保留为"真实解码彻底不可用"时的兜底**（触发条件见 §3.2）。 | §6 阶段一 Step 0（已降级为上线前回归自检）、§2.3.1 |
| **Q2** | 是否允许 `pip install av`(PyAV 19.1.0)？ | **【裁定】不装。** 主线走 ctypes 直调 MFX，**零新增依赖**。软编对照基线已有（`imencode` 15.9ms 实测值），**不需要为对照装依赖**。 | §2.4 |
| **Q3** | 阶段三（原生 DXGI 重写，8 项自实现）是否确认排期？ | **【裁定】必做。** 并**加为强制项**：阶段三必须**可切换**——原生 DXGI 路径与 dxcam 路径**并存**、由配置开关控制、**不得删除 dxcam 路径**。理由：阶段三是重写级，一旦原生路径在某个场景失效（如 ACCESS_LOST 恢复没做好），用户必须能立刻退回能用的旧路径。 | **§6 阶段三「【强制项】可切换」**（新增 6 条实现要求 + 验收项 8） |
| **Q4** | 硬编下三档画质按分辨率分档还是按码率分档？ | **【裁定】保留按分辨率分档。** 理由：用户已习惯"清晰/均衡/流畅"对应分辨率；按码率分档会让这三个词的含义变抽象。**但每档必须同时绑定码率上限**（防高分辨率+高码率撑爆 USB 带宽）。 | **§2.5 三档画质：分辨率 + 码率组合表**（含实测/待实测标注） |
| **Q5** | 阶段二"MJPEG vs NXS2 同屏对比"验收由谁执行？是否把 `MAX_VIEWERS` 从 2 提到 3？ | **【裁定】驳回"改生产配置"。** 理由：**为验收便利而放宽生产约束，验收手段不该污染生产配置。**<br>**改为**：刑部验收时**临时**改配置、测完**立即改回**，并在 QA 报告里注明"验收期间曾临时调整 `MAX_VIEWERS=3`，已恢复为 2"。**皇帝会亲自核查是否恢复。** | §6 阶段二验收项 4 |

### 8.1 新增事项与皇帝裁决（Q6–Q9）

| # | 事项 | **皇帝裁决** | 落实位置 |
|---|---|---|---|
| **Q6** | ~~礼部 WebView 116 实测结果出来后，若 `isSecureContext === true` 但 `avc1.640032` 在 WebView 116 内全部 `unsupported`，是否直接转路线乙？~~ | **【作废】** 礼部已答：`isSecureContext === true`，且 `avc1.640032`（High@L5.0）在 `prefer-hardware` 与 `no-preference` 下**均为 true**。**路线甲成立，本问不存在。** | — |
| **Q7** | 阶段三"可切换"开关的默认值：上线时默认 `dxgi` 还是默认 `dxcam`？ | **【准】灰度期默认 `dxcam`**；实测稳定后再切默认为 `dxgi`。`status.capture` 必须如实回报当前路径。 | §6 阶段三「【强制项】可切换」 |
| **Q8** | 硬编三档码率（12/6/3.5 Mbps）实测后若文字锐度不足，是否允许 `high` 档上调至 20~25 Mbps？ | **【准】允许上调至 20~25 Mbps**（仍仅占 USB 36MB/s 的 8.7%，不构成带宽风险）。<br>**皇帝批注（必须随文执行）：上调须经实测对比 JPEG q80 锐度后决定，不得预先假定。** 即：工部须先出"码率 vs 文字锐度"对照（与现状 `high` 档 JPEG q80 同屏比对），**拿到实测数据后才能上调**；不得因为"带宽够"就预先把 12Mbps 写成 20~25Mbps。 | **§2.5 目标表下方批注**、R21 |
| **Q9** | CONTRACT v2 需增补 `/api/screen/stream` 端点与 `status.stream` / `status.capture` / `quality.target_kbps` / `quality.max_kbps` 字段，由尚书省主导 | **【准】皇帝即派尚书省出 CONTRACT v2，采纳中书省提出的字段清单。**<br>**中书省补充提请**：阶段一 Step 1 的压测端点 `/api/screen/selftest`（离线预生成 H.264 Annex-B 码流，**复用 8765 单端口，不新增 `adb reverse`**）亦须一并写入 CONTRACT v2，否则工部无法落地真实码流压测（铁律三）。 | §9、§6 阶段一 Step 1 |

**⚠️ 阶段一暂不开工（皇帝裁定）**：待 SPEC 三处必改 + 铁律三补入完成、尚书省 CONTRACT v2 出台、工部微改经刑部复验后，方由工部与礼部**并行**开工阶段一。

---

## 9. 与既有文档的关系

- 本文**不修改** `docs/CONTRACT.md`。若阶段一/二引入新端点（`/api/screen/stream`、**`/api/screen/selftest`**）与新 `status` 字段（`stream`、`capture`）及 `quality` 新字段（`target_kbps`、`max_kbps`），由尚书省在 CONTRACT v2 中增补，中书省不自行改 CONTRACT（**皇帝已准 Q9，即派尚书省出 CONTRACT v2**）。
  - **⚠️ `/api/screen/selftest` 必须一并写入 CONTRACT v2**：阶段一 Step 1 的真实码流压测（铁律三）依赖该端点吐出离线预生成的 H.264 Annex-B 码流。**复用 8765 单端口，不新增 `adb reverse` ⇒ 不触发隐患 5。**
- `docs/SPEC.md`(v1) 的 §4.2 采集与编码参数在阶段二/三落地后需同步更新（MJPEG → H.264 Annex-B）。
- 探测脚本清单（只读，可复现，刑部验收时要用）：
  - 锦衣卫：`tablet/_probe/jw_qsv_probe.py`、`jw_mft_probe.py`、`jw_changedet_equiv.py`、`jw_bench.py`、`jw_grab_cost.py`、`jw_grab_cost2.py`、`jw_color_cost.py`
  - 中书省：`tablet/_probe/zs_dxcam_breakdown.py`、`zs_webcodecs_probe.py`、`zs_codec_probe.py`、`zs_loopback_probe.py`、`zs_gil_probe.py`、`zs_cv_bench.py`
  - 工部：`tablet/_probe/gong_bench.py`
  - **礼部（验收依据）**：`tablet/_probe/libu_shot1.png`、`libu_shot2.png`、`libu_shot3_restored.png`（App 自有 WebView 116 实测截图；礼部探测完已把 `dashboard.html` 完整还原 md5 `60d283cbea1e345c3d9cede06d92b316` / 126855B）
- **按铁律二**：中书省的 `zs_webcodecs_probe.py` / `zs_codec_probe.py` / `zs_loopback_probe.py` 跑在**小米浏览器（Chrome 135）**，属"替代环境"，其结论**仅作方向性参考，不得写入验收**（其三项结论已被礼部推翻，见 §2.3.2）；**礼部的 WebView 116 实测结果才是验收依据**。
- **按铁律三**：礼部也只测了 `isConfigSupported` 与 `configure`，**未做真实码流解码** ⇒ **性能类验收目前无任何有效数据**，须由 §6 阶段一 Step 1 的真实码流压测补齐。

---

## 10. 附：全文不得出现的指标与方案

- **120fps / 120Hz 不得作为验收指标**（平板系统锁 60Hz 且禁止修改）。全文帧率上限为 60fps。
- 不得出现"直接 GetProcAddress 调 `NvEncOpenEncodeSessionEx`"（该符号不存在）。
- 不得出现"走 Media Foundation / MFT 路线"（`MFTEnumEx` 返回 count=0）。
- 不得出现"硬编码 `libmfxhw64.dll` 路径"（hash 随驱动变化，须用注册表 CLSID）。
- 不得出现"删除 `:1872` 的 `frame.copy()`"（`copy=False` 是复用缓冲，copy 必需）。
- 不得出现"改 `output_color`/BGRA 省 cvtColor"（实测 BGR 已是最快，BGRA mean 反慢 0.8ms）。
- 不得出现 `mp4box.js` 或任何外链（`dashboard.html` 必须单文件）。
- **不得出现"HTTPS 自签端点"方案**（皇帝驳回：新增 reverse 端口触发隐患 5 + 自签证书信任链问题，代价大于收益）。
- **不得出现"为验收便利修改生产配置"**（如把 `MAX_VIEWERS` 长期改为 3；皇帝驳回，改为刑部临时改、测完立即改回并在 QA 报告注明）。
- **不得出现"删除 dxcam 采集路径"**（皇帝强制项：阶段三必须可切换，两路径并存）。
- **不得把"替代环境"（小米浏览器 / 主屏 / 非 Intel 适配器 / 未激活虚拟屏）的探测结果写入验收标准**（铁律二）。
- **不得出现 `prefer-software` 降级分支**（礼部实测 8 个 codec 全部 `false`，平板 WebView 116 无任何软件解码器；保留该分支即为死路代码）。降级链只有两级：`prefer-hardware` → `no-preference`。**并须明写"本方案无软件解码兜底，硬解失败即黑屏"**（R22）。
- **不得出现任何"平板侧编码"设计**（`VideoEncoder` 在平板 WebView 116 的 avc1/hvc1 三种 `hardwareAcceleration` 下全部 `supported:false`，平板**只能解不能编**）。原"平板端回环自测"已整段删除。
- **不得用 `isConfigSupported() === true` 或 `configure()` 成功推断解码性能**（铁律三：只证明 API 认得 codec 字符串，不证明能解该分辨率/帧率；礼部实测 L4.0 在 3840×2160 也报 true）。**真实吞吐必须用真实码流压测**，且压测码流不得由平板 `VideoEncoder` 生成。
- **不得把 HEVC 写入本 SPEC 的实施范围**（主编码维持 H.264 Annex-B；HEVC 列为"待真实码流压测后再议"，因真实 HEVC 码流解码是否报 `DataError` 至今无人验证）。
- **不得出现"以 `isSecureContext` 为由改 `localhost` 或加 HTTPS 自签端点"的对策**（礼部实测 `isSecureContext === true`，问题不存在；Q1 已解决）。
