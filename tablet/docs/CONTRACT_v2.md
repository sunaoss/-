# NEXUS 副屏契约 v2 · NXS2 硬解增补（中书省，2026-12-25）

> 版本：**v2.0**　承办：中书省（Task #15）　审议：门下省　执行：工部（服务端）/ 礼部（平板端）　验收：刑部
> **权威依据**：`docs/SPEC_v3_副屏硬解与性能.md`（下称 SPEC v3）。本契约凡与 SPEC 冲突，以 SPEC 为准并须报尚书省修订本文件。
> **基线**：`docs/CONTRACT.md`（v1）**全文继续有效，一字不改、一字不删**。本文件只做增量。
> 皇帝裁定依据：Q9（派尚书省出 CONTRACT v2，采纳字段清单）、D9（删 `type=6`，另立 `POST /api/screen/idr`）、D26（selftest 三条硬约束）、Q7（灰度期 `capture` 默认 `dxcam`）。

---

## 1. 版本与生效范围

### 1.1 三条不可违反的版本纪律

1. **只增不改**：v1 已定义的端点**路径、方法、请求体字段名与类型、响应字段名与含义**，v2 一个字都不改、不删、不换名、不改单位。v2 只允许新增端点、新增响应字段、新增错误码。
2. **不新增端口、不使用 WebSocket**：全部新增能力复用 **`http://127.0.0.1:8765`** 单端口，经既有的单条 `adb reverse tcp:8765` 抵达平板（SPEC §5.2、§7.1 隐患 5）。任何"新开端口/新增 reverse"的设计一律驳回。
3. **回退不需要重装 APK**：`status.stream.nx2=false` 是唯一的总闸门（SPEC §5.5、§6 阶段一「回滚」）。任何让回退依赖"改 APK / 重启服务"的设计一律驳回。

### 1.2 相对 v1 的纯新增清单

| # | 类型 | 名称 | 所属阶段 | SPEC 依据 |
|---|---|---|---|---|
| N1 | 新端点 | `GET /api/screen/stream`（NXS2 单向视频流） | 阶段一落地承载与 `nx2:false` 语义；阶段二接真硬编 | §5.2、§5.5、§6 阶段二 |
| N2 | 新端点 | `POST /api/screen/idr`（请求立即产 IDR） | 阶段二（阶段一可返回 `nx2:false`，不产 IDR） | §5.2 D9、§5.3 客户端 3 |
| N3 | 新端点 | `GET /api/screen/selftest`（离线自测码流资产） | 阶段一 | §6 阶段一 Step 1、§9 Q9、D26 |
| N4 | 新字段 | `status.stream`：`{nx2, codec, profile, level}` | 阶段一（`nx2:false`）/ 阶段二（`nx2:true`） | §5.5、§9、§6 阶段一 Step 2 |
| N5 | 新字段 | `status.capture`：`"dxgi"｜"dxcam"` | 阶段一回报常量 `"dxcam"`；阶段三真切换 | §6 阶段三第 4 条、§9、Q7 |
| N6 | 新字段 | `quality.target_kbps` | 阶段二 | §2.5 约束 3、§4.7.4、§9 |
| N7 | 新字段 | `quality.max_kbps` | 阶段二 | §2.5 约束 3、§4.7.4、§9 |
| N8 | 新字段 | `quality.enc_budget_ms` | 阶段二（`ENC_BUDGET_MS` 与帧率解耦之后） | §4.7.2、§4.7.4 |
| N9 | 新错误码 | `416`（Range 不支持，仅 `/api/screen/selftest`） | 阶段一 | §6 阶段一 Step 1、D26 |

> 除上表 9 项，本文件不引入任何其他端点、字段、错误码。凡 SPEC 未定义而本文件必须定稿的行为/取值，全部集中在 §7「待皇帝裁定」，并在正文对应位置标 **【未明示 R*n*】**。

### 1.3 v1 冻结清单（任何人不得改动）

`GET /api/screen/status`、`POST /api/screen/start`、`POST /api/screen/stop`、`GET|POST /api/screen/quality`、`GET /screen.mjpg`、`POST /api/input`、`/api/apps*`、`/api/app/icon`、`POST /api/launch`、`/api/weather`、`/api/stats`、`/api/ping`、`GET /`。
其中 `/screen.mjpg` 的 `Content-Type: multipart/x-mixed-replace; boundary=nexusframe`、每帧头 `--nexusframe\r\nContent-Type: image/jpeg\r\nContent-Length: <N>\r\n\r\n`、`Connection: close`、`Cache-Control: no-store`、`viewers` 语义、`FRAME_STALE_AGE=1.5`、`MAX_VIEWERS=2` **全部原样保留**（SPEC §5.5「行为与今天完全一致」）。

---

## 2. 新增端点契约

### 2.1 `GET /api/screen/stream` —— NXS2 单向视频流

#### 2.1.1 方法与请求

| 项 | 规定 |
|---|---|
| 方法 | **仅 `GET`**。`POST` ⇒ `405 {"ok":false,"error":"method not allowed"}`（与 v1 各端点同风格） |
| 路径 | `/api/screen/stream`（大小写敏感，无尾斜杠） |
| 请求头 | `Accept: application/octet-stream`（建议）；`Cache-Control: no-store`（建议）。**客户端 MUST NOT 发 `Range`**，服务端忽略该头 |
| 请求体 | 无。有 `Content-Length` 也忽略 |
| Query | 忽略全部 query（客户端可带 `?t=<ms>` 防缓存，服务端不解其语义） |
| 鉴权 | 无（同源 `127.0.0.1`，与 v1 一致） |

#### 2.1.2 成功响应头（`nx2=true` 且就绪）

```
HTTP/1.1 200 OK
Content-Type: application/octet-stream
Cache-Control: no-store, max-age=0
Pragma: no-cache
Connection: close
〔Transfer-Encoding: chunked〕或〔无 Content-Length 的裸流，二者择一〕
```

- **MUST NOT 下发 `Content-Length`**；**MUST NOT** 使用 `h._send()`（`Handler._send` 强制写 `Content-Length`，见 `pc_agent.py:625`），必须自行 `send_response/send_header/end_headers` 后直接写 `h.wfile`。
- 服务端 MUST 置 `h.close_connection = True`；MUST 对本连接设 `TCP_NODELAY`（SPEC §5.4 第 3 条，服务端两条连接均设）。
- 客户端 MUST 把响应体当作**连续字节流**解析 NXS2 帧，MUST NOT 依赖 `Content-Length`/chunk 边界（chunk 边界与帧边界**无任何对应关系**）。

#### 2.1.3 帧格式（逐字照抄 SPEC v3 §5.2）

**24 字节定长头 + 变长 payload，全部字段小端（little-endian），无对齐填充。**

| offset | size | field | 类型 | 取值/约束 |
|---|---|---|---|---|
| 0 | 4 | `magic` | 4 字节 ASCII | 恒等于 `b"NXS2"`（`4E 58 53 32`）。不等于 ⇒ 客户端 MUST 断流并重连 |
| 4 | 1 | `type` | `u8` | `1`=AVC AU(Annex-B)　`2`=光标　`3`=参数集(SPS/PPS)　`4`=流配置　`5`=保活。**`6` 已在 v3 删除，客户端 MUST 忽略 ≥6 的未知 `type`（按 `len` 跳过）** |
| 5 | 1 | `flags` | `u8` | bit0=IDR/key　bit1=可丢弃(droppable)　bit2=最后一帧。bit3~7 保留，MUST 为 0，客户端忽略 |
| 6 | 2 | `reserved` | `u16` | 恒 `0`；客户端 MUST 忽略其值 |
| 8 | 4 | `seq` | `u32` | 单调递增。重连后从 `0` 重新开始 **【未明示 R2】**；客户端只用于丢帧/乱序诊断，MUST NOT 用其判定 IDR |
| 12 | 8 | `pts_us` | `u64` | 微秒时间戳，**同一连接内单调不减**；基准为服务端单调时钟 **【未明示 R2】**。客户端 MUST 原样传给 `EncodedVideoChunk.timestamp`（单位同为微秒，无需换算） |
| 20 | 4 | `len` | `u32` | payload 字节数（不含 24 字节头）。客户端 MUST 校验"已读字节数 == len"后再解析 payload |
| 24 | `len` | `payload` | 变长 | 按 `type` 定义，见下 |

断言用最小实现（客户端可直接照抄）：

```python
HDR = struct.Struct("<4sBBHIQI")   # 24 字节，无填充
magic, typ, flags, reserved, seq, pts_us, n = HDR.unpack(hdr24)
assert magic == b"NXS2" and 1 <= typ <= 5 and reserved == 0
payload = read_exactly(n)
```

**头字节示例**（`type=1`、`flags=0b00000001`(IDR)、`seq=0`、`pts_us=0`、`len=0x1234`）：

```
4E 58 53 32 | 01 | 01 | 00 00 | 00 00 00 00 | 00 00 00 00 00 00 00 00 | 34 12 00 00
magic       type flags  reserved      seq                 pts_us                  len
```

#### 2.1.4 各 `type` 的 payload

**`type=1` · AVC AU（Annex-B）**

- payload = **一个完整的 H.264 Annex-B 访问单元**（含起始码 `00 00 01` 或 `00 00 00 01`；可含多个 NAL）。
- SPS/PPS **内联于每个 IDR 的 AU 内**（SPEC §4.3 皇帝 P7 更正：`GopRefDist=1` 无 B 帧、`IdrInterval=0`、`GopPicSize=120`、`GopOptFlag=MFX_GOP_STRICT`）⇒ 客户端**不需要** `description`(avcC)（SPEC §3.4）。
- `flags` bit0：该 AU 为 IDR 时 = 1，否则 = 0。
- `flags` bit1（可丢弃）：非 IDR 的 AU 允许 = 1；IDR 的 AU MUST = 0（客户端不得丢弃 IDR）。
- `flags` bit2（最后一帧）：仅当服务端主动正常终止该流时置 1 并随即关闭连接 **【未明示 R2】**；客户端收到即视作本会话结束。

**`type=2` · 光标消息**（SPEC §5.2 原样）

```
u16 x, u16 y, u16 hotx, u16 hoty, u8 visible, u8 shape_id, u16 w, u16 h, [BGRA w*h*4 仅当 shape_id 首次出现]
```
固定部分 **14 字节**，因此 `len = 14` 或 `len = 14 + w*h*4`。

| 字段 | 类型 | 单位/口径 |
|---|---|---|
| `x`,`y` | `u16` | 光标热点在**当前流画面**内的像素坐标（画面原点 = `type=4` 的 `frame_w/frame_h` 左上角，即虚拟屏画面坐标，非虚拟桌面坐标）；越界值由客户端 clamp |
| `hotx`,`hoty` | `u16` | 位图热点偏移 |
| `visible` | `u8` | `1`=可见、`0`=隐藏（SPEC D13：光标移出虚拟屏 rect 必须隐藏）。`visible=0` 时 `w=h=0`、不带 BGRA **【未明示 R2】** |
| `shape_id` | `u8` | 形状标识，**每个连接内由服务端自 0 起编号，可 256 回绕** |
| `w`,`h` | `u16` | 位图像素尺寸（BGRA 非预乘，行序自上而下，`w*h*4` 字节） |

**`shape_id` 回绕 / 重连规则（SPEC §5.2 D10，服务端与客户端双向强约束）**：

1. **形状状态按连接重置**：每条 `/api/screen/stream` 连接建立时服务端 `last_shape_id = None` ⇒ **重连后第一条 `type=2` 消息 MUST 携带完整 BGRA 位图**，不论形状是否与上一条连接相同。
2. **256 回绕**：`shape_id` 为 `u8`，255→0 回绕 MUST NOT 被当作"形状未变"。服务端 MUST 维护 `shape_id → 位图哈希` 映射，回绕且形状不同时**强制视为新形状并发位图**。
3. **客户端规则**：MUST NOT 用 `shape_id > last_shape_id` 判定新旧；MUST 以"本连接内是否已收过该 `shape_id` 的位图 + 本次是否带位图"为准，带位图即更新。
4. 构造性反例（铁律一，刑部必测）：① 重连后首条 `type=2` 必带 BGRA；② 令 `shape_id` 255→0 且形状不同 ⇒ 平板光标必须更新。

**`type=3` · 参数集（SPS/PPS）**

- **v2 不定义其 payload 格式，服务端 SHALL NOT 发送 `type=3`**（依据 §4.3：SPS/PPS 内联于 IDR AU）。客户端 MUST 能识别 `type=3` 并按 `len` 跳过，MUST NOT 因此断流。**【未明示 R2】**

**`type=4` · 流配置**（SPEC §5.2 原样，固定 12 字节）

```
u16 frame_w, u16 frame_h, u8 fps, u8 codec_id(1=AVC), u8 profile, u8 level, u32 bitrate_kbps
```

| 字段 | 类型 | 口径 |
|---|---|---|
| `frame_w`,`frame_h` | `u16` | 当前生效采集分辨率（如 `1920`/`1200`）。**平板 `mapXY()` MUST 以此为准**（替代 `img.naturalWidth/Height`，SPEC §3.4） |
| `fps` | `u8` | 当前生效**目标**帧率（`quality.target_fps` 同值），**不是实测 fps** |
| `codec_id` | `u8` | `1` = AVC（H.264 Annex-B）。其他值当前不产生 |
| `profile` | `u8` | H.264 `profile_idc`。当前生产 = `100`（`0x64` High，SPEC §4.1 `MFX_PROFILE_AVC_HIGH`） |
| `level` | `u8` | H.264 `level_idc`。当前生产 = `50`（`0x32` = L5.0，SPEC §4.1/§6 阶段二验收 1） |
| `bitrate_kbps` | `u32` | 当前档位 `TargetKbps`（§2.5：high 12000 / mid 6000 / low 3500，起始值待实测调优） |

> `profile=100`、`level=50` 与 `status.stream.codec="avc1.640032"` 三者必须一致（`64`=High、`32`=hex 的 50）。任何一处改动必须三处同改。

**`type=5` · 保活**

- `len = 0`，payload 为空 **【未明示 R2】**。服务端在不发帧时 SHOULD 至少 **1 次/秒** 发一条保活（`pts_us`/`seq` 正常递增）。
- 客户端收到 `type=5` 只用于刷新"流存活"计时，**MUST NOT** 当作出帧信号，也 MUST NOT 重置解码器。

#### 2.1.5 连接建立时序（服务端强约束）

1. 立即发 1 条 `type=4` 流配置（`seq=0`）。
2. 随后**首帧视频 MUST 为 IDR**（`type=1` 且 `flags&1`），且该 AU 内联 SPS/PPS。
3. 之后按 §5.3 单槽最新帧推送；光标变化可按 `type=2` 单独发送（桌面静止、仅光标移动时**不出视频帧**，SPEC §3.4、§6 阶段三第 4 条）。
4. 客户端重连 ⇒ 服务端 MUST 立即产 IDR（SPEC §5.3 客户端 3、§6 阶段一验收 5）。

#### 2.1.6 丢帧与背压（照抄 SPEC §5.3，不得自行简化）

**服务端**：① 单槽最新帧，不排队；② 上一次 `write()` 未返回时**丢弃新到的非 IDR AU**，若新到的是 IDR 则**替换**待发帧；③ **一旦发生丢弃，必须「丢弃直到 IDR 实际产出并送达客户端」**——触发强制 IDR 后标记"恢复中"，丢弃所有未送达的非 IDR AU（含已在途的 P 帧），**直到带 `flags&bit0` 的 AU 实际写出并 flush** 才恢复；④ 绝不发超过 `FRAME_STALE_AGE=1.5s` 的旧帧。
**客户端**：① `decodeQueueSize > 2` 暂停 `decode()`（背压，不是丢帧）；② 队列满且 AU 带 `flags&2` ⇒ 丢弃并进入"等待 IDR"，直到收到 IDR；③ 连续丢帧超阈值或解码 error ⇒ `POST /api/screen/idr`，然后继续等 IDR。

#### 2.1.7 幂等性 / 超时 / 副作用

| 项 | 规定 |
|---|---|
| 幂等性 | `GET` 可安全重试、无累积副作用：每次连接 = 一个新会话（`seq` 归零、光标形状状态归零、首帧必 IDR）。重复连接不会累积状态，可安全重试 |
| viewer 计数 | 连接成功 ⇒ 计数 +1；断开/异常 ⇒ **必须**在 `finally` 里 -1，且只减一次（v1 同款语义） |
| 并发上限 | 与 `/screen.mjpg` **共用同一 `viewers` 计数与 `MAX_VIEWERS=2`** ⇒ MJPEG 与 NXS2 合计 ≤ 2，超出 ⇒ `503 {"ok":false,"error":"viewer limit reached","viewers":N,"max_viewers":2}` **【未明示 R4】** |
| 未就绪 | `nx2=false` ⇒ `503 {"ok":false,"error":"NXS2 未启用"}`；`nx2=true` 但 `active=false` ⇒ 与 `/screen.mjpg` 对齐：**先隐式尝试 `start()`**，仍失败则 `503 {"ok":false,"error":<status.error>}` **【未明示 R4】** |
| 写超时 | `h.connection.settimeout(2.0)`；超时视为慢客户端，干净退出并归还 viewer 名额 |
| 断连探测 | 等待新帧期间每 0.25s 用 `select + MSG_PEEK` 探测（v1 同款） |
| 副作用 | **MUST NOT** 改动画质档位、**MUST NOT** 触发 `quality` 状态变更、**MUST NOT** 影响 `/api/input` 线程（视频写不得持 `_frame_cond`，SPEC §5.4 第 2 条） |

### 2.2 `POST /api/screen/idr` —— 请求立即产出 IDR

> **这是 `POST`，不是 `GET`。** 依据 SPEC D9：`GET` chunked 单向流无回传通道，原 `type=6` 已删除，改由本端点承担。

| 项 | 规定 |
|---|---|
| 方法 | **仅 `POST`**。`GET` ⇒ `405 {"ok":false,"error":"method not allowed"}` |
| 路径 | `/api/screen/idr` |
| 请求头 | `Content-Type: application/json`（建议）；`Cache-Control: no-store` |
| 请求体 | 可空。接受 `{}` 或空 body |
| 成功响应 | `200` + **v2 `status` 视图全文**（与 §3.2 同结构），其中 `ok:true` |
| 幂等 | **连续 N 次调用 ⇒ 至多产出 1 次额外 IDR**（"待产 IDR"标记合并）。反复调用不报错、不排队、不累积 |
| 是否阻塞 | **不阻塞**。立即返回，不等待 IDR 产出（HTTP 响应 P95 ≤ 100ms）。客户端 MUST NOT 认为"响应 200 ⇒ IDR 已送达" |
| 无 viewer 时 | **仍返回 `200 ok:true`**（不得报错）；服务端保留"下次出帧即为 IDR"标记，效果等同"重连首帧必 IDR"。无消费者时不得为此空转编码 |
| 未启用 NXS2 | `nx2=false` ⇒ `200 {"ok":false,"error":"NXS2 未启用",...status}`（与 v1「失败不抛 5xx」风格一致） |
| 未就绪 | `active=false` ⇒ `409 {"ok":false,"error":"副屏未就绪"}`（与 v1 `/api/input` 同码同文案） |
| 副作用 | 至多让下一帧变为 IDR（体积略增、`seq` 多走一帧）；不改画质档位；`service.log` 记 1 行 |

请求/响应示例：

```http
POST /api/screen/idr HTTP/1.1
Content-Type: application/json

{}
```
```json
{"ok":true,"supported":true,"driver_installed":true,"active":true,"width":1920,"height":1200,
 "fps":25,"viewers":1,"driver":"parsec-vdd","mode":"1920x1200@60","error":null,
 "...":"（其余字段同 §3.2 完整示例）","stream":{"nx2":true,"codec":"avc1.640032","profile":100,"level":50},
 "capture":"dxcam"}
```

### 2.3 `GET /api/screen/selftest` —— 离线自测码流资产

用途（SPEC §6 阶段一 Step 1、D26）：给平板 WebView 116 用**真实 H.264 Annex-B 码流**做解码压测（铁律三：`isConfigSupported` 不算证据）。

| 项 | 规定 |
|---|---|
| 方法 | **仅 `GET`**。`POST` ⇒ `405 {"ok":false,"error":"method not allowed"}` |
| 路径 | `/api/screen/selftest` |
| 请求体 | 无 |
| 资产路径 | `tablet\assets\selftest_1920x1200_60.h264`（**只读**静态文件，绝对路径由 `monitor/selftest_feed.py` 的 `ASSET` 决定：`<tablet>\assets\selftest_1920x1200_60.h264`） |
| `Content-Type` | **`video/h264`**（见下方理由） |
| `Content-Length` | **必须给**（静态整段文件，非流式） |
| 其他响应头 | `Cache-Control: no-store`、`Connection: close` |
| Range | **阶段一不支持**：请求带 `Range` ⇒ `416` + JSON 错误体，且**不返回 `Accept-Ranges`**。客户端 MUST 从头整段读取（`fetch(url).then(r=>r.arrayBuffer())`） |
| 幂等性 | 纯只读，任意次调用结果一致 |
| 副作用 | **MUST NOT** 实时编码、**MUST NOT** 触发采集/`start()`、**MUST NOT** 改 `viewers`、不要求 `active`（D26 三条硬约束） |
| 超时 | 资产 ≈ 1200 帧 ≈ 30MB（12000kbps×20s）；USB 实测 31.5MB/s ⇒ 整段读取建议客户端超时 **≥ 30s** |

**`Content-Type` 选 `video/h264` 而非 `application/octet-stream` 的理由**：① 现有实装 `monitor/selftest_feed.py:21` 已定为 `CTYPE = "video/h264"`，本契约与实装对齐、避免无意义改动；② 语义准确——数据确实是 Annex-B 裸流，`curl -o x.h264` 等排查工具可按类型命名落盘；③ 平板端用 `fetch → arrayBuffer → EncodedVideoChunk` 消费，`Content-Type` 不参与解码路径，选它无兼容风险；④ 浏览器不会因 `video/h264` 尝试内置播放器（响应无时长、不支持 Range、且不用于 `<video>`）。

**成功响应**：`200`，body = 资产原始字节（Annex-B，起始码 `00 00 01` / `00 00 00 01`），服务器分 256KB 块写出，客户端断开即停。

**失败响应**：

| 场景 | 状态码 | 响应体 |
|---|---|---|
| 资产文件缺失/不可读 | **404** | `{"ok":false,"error":"自测码流资产不存在（请先生成 tablet/assets/selftest_1920x1200_60.h264）","asset":"<绝对路径>"}`，`Content-Type: application/json; charset=utf-8` |
| 请求头带 `Range` | **416** | `{"ok":false,"error":"阶段一不支持 Range 请求，请整段读取"}`，`Content-Type: application/json; charset=utf-8` |
| 写到一半客户端断开 | — | 服务端静默结束流并记 1 行日志，不写 5xx |

**资产规格（工部 Task #14 产出，缺一不可）**：H.264 **Annex-B** 裸流；**1920×1200**、**60fps**、**时长 ≥ 20s**；**首个 AU 为 IDR 并内联 SPS/PPS**；连续 P 帧；参数与生产一致（`GopRefDist=1` 无 B 帧、`IdrInterval=0`、`GopPicSize=120`、`GopOptFlag=STRICT`）；编码器为自家 QSV（D25 唯一合法来源，禁用外部下载码流）。

**现状（实测核查）**：`tablet\assets\` 目录**当前不存在**，仓库内无任何 `selftest_*.h264` ⇒ 现在请求该端点**必然返回 404**，这正是 §6 契约测试 C14 要验证的分支。资产到位前，阶段一 Step 1 压测**不得宣称通过**（D25）。

---

## 3. `status` / `quality` 新增字段

### 3.1 新增字段定义表

| 字段 | 类型 | 缺省值 | 语义与约束 | 阶段 |
|---|---|---|---|---|
| `stream` | object | 必现 | 见下 4 个子字段；`nx2=false` 时**仍必须出现**（不得省略该对象） | 一 |
| `stream.nx2` | bool | `false` | `true` = 硬编 + NXS2 链路可用，`/api/screen/stream` 才会给 200；`false` = 平板必须走 `/screen.mjpg` | 一（恒 false）/ 二 |
| `stream.codec` | str | `"avc1.640032"` | WebCodecs 用的 codec 字符串，MUST 恒为合法 `avc1.*` 串（`nx2=false` 也照常返回，供平板预判能否解）；与 `profile`/`level` 必须一致 | 一 |
| `stream.profile` | int | `100` | H.264 `profile_idc`（100=High），与 `type=4` 的 `profile` 同值 | 一 |
| `stream.level` | int | `50` | H.264 `level_idc`（50=L5.0），与 `type=4` 的 `level` 同值 | 一 |
| `capture` | str | `"dxcam"` | 当前采集路径，枚举 `"dxgi"`/`"dxcam"`；**必须如实回报，不得假报**；`active=false` 时返回当前**配置值**（不返回 `null`）**【未明示 R5】** | 一（恒 `"dxcam"`）/ 三 |
| `quality.target_kbps` | int | `0` | 档位目标码率（kbps，`MFXVideoENCODE_Init.TargetKbps` 同值）；`0` = 当前链路非 H.264（MJPEG）而无码率目标 **【未明示 R3】** | 二 |
| `quality.max_kbps` | int | `0` | 档位硬上限（kbps，`MaxKbps`，单帧峰值不得突破）；`0` 同上 | 二 |
| `quality.enc_budget_ms` | number | `40.0` | 该档位编码耗时上限（毫秒），**独立常量、不得由 `1/TARGET_FPS` 推导**（§4.7.2 裁决①）；解耦落地前保持 `40.0` 不变 | 二 |

`quality` 三字段落在 **`/api/screen/quality`** 的响应里（SPEC §2.5 约束 3、§4.7.4、§9 明确写在该端点）；`status.stream` / `status.capture` 落在 `/api/screen/status`。**status 是否需要镜像 `quality` 对象，见 R1，本契约暂不写入 status。**

### 3.2 `GET /api/screen/status` v2 完整响应示例（`active=true, nx2=false` 的今天形态）

```json
{
  "ok": true,
  "supported": true,
  "driver_installed": true,
  "active": true,
  "width": 1920,
  "height": 1200,
  "fps": 25,
  "viewers": 1,
  "driver": "parsec-vdd",
  "mode": "1920x1200@60",
  "error": null,
  "rect": {"x": 1920, "y": 0, "w": 1920, "h": 1200},
  "position_ok": true,
  "capturing": true,
  "fps_actual": 22,
  "quality_mode": "high",
  "quality_tier": "high",
  "frame_w": 1920,
  "frame_h": 1200,
  "jpeg_q": 80,
  "cursor_drawn": true,
  "kbps": 74227,
  "fallback": false,
  "ts": 1766570000.123,
  "stream": {"nx2": false, "codec": "avc1.640032", "profile": 100, "level": 50},
  "capture": "dxcam"
}
```

字段来源标注（**"不缺不多"的判定基准**）：

| 类别 | 字段 |
|---|---|
| **v1 契约明文**（`CONTRACT.md` §2.1） | `ok` `supported` `driver_installed` `active` `width` `height` `fps` `viewers` `driver` `mode` `error` |
| **v1 已有实装**（v1 期间已返回、`CONTRACT.md` 未列，**v2 不得改动/删除**） | `rect` `position_ok` `capturing` `fps_actual` `quality_mode` `quality_tier` `frame_w` `frame_h` `jpeg_q` `cursor_drawn` `kbps` `fallback` `ts` |
| **v2 新增** | `stream`（含 `nx2`/`codec`/`profile`/`level`）、`capture` |

- `active=false` 时：`width`/`height` 为 `0`，`mode`/`rect`/`position_ok` 为 `null`（v1 行为不变）；`stream`/`capture` **仍必须出现**且类型正确。
- 前端 MUST 容忍未知字段（不得因多字段报错），MUST NOT 因缺 `stream` 字段崩（旧服务端场景回退 MJPEG）。

### 3.3 `GET|POST /api/screen/quality` v2 新增字段示例

v1 字段（`ok` `mode` `tier` `available` `frame_w` `frame_h` `jpeg_q` `cursor_drawn` `kbps` `budget_bytes` `target_fps` `keepalive_fps` `presets`）**一字不改**，只追加：

```json
{"ok":true,"mode":"high","tier":"high","available":["auto","high","mid","low"],
 "frame_w":1920,"frame_h":1200,"jpeg_q":80,"cursor_drawn":true,"kbps":74227,
 "budget_bytes":655360,"target_fps":25,"keepalive_fps":10,
 "presets":{"high":{"w":1920,"h":1200,"q":80,"budget":655360},"mid":{},"low":{}},
 "target_kbps":12000,"max_kbps":15000,"enc_budget_ms":40.0}
```

`target_kbps`/`max_kbps` 取值来自 SPEC §2.5 目标表（**起始值，待实测调优**）：`high` 12000/15000、`mid` 6000/7500、`low` 3500/4400；`auto` 档回报**当前生效档位**（`tier`）的值。上调 `high` 须先出「码率 vs 文字锐度」对照实测（Q8 批注），不得预改。

---

## 4. 双栈并存与回退

### 4.1 服务端总闸门

- `status.stream.nx2` 是唯一开关：`false` ⇒ `/api/screen/stream` 返回 `503 {"ok":false,"error":"NXS2 未启用"}`，`/screen.mjpg` 一切照旧。
- 阶段一恒 `false`（服务端只需在 `_status_view()` 加字段，不改采集/编码，SPEC §6 阶段一 Step 2）。
- 回退手段：**配置开关或文件级备份**（本目录非 git 仓库，D24 —— 不得写"`git revert` 回滚"），且**不需要重装 APK**。

### 4.2 平板端握手判定顺序（MUST 按此顺序，任一步失败即回退）

```
1) GET /api/screen/status → 读 stream.nx2
   否 → 走 MJPEG（结束）
2) window.isSecureContext === true        （SPEC §3.3 纪律 1：运行时断言，不得凭版本号推断）
   否 → 回退 MJPEG + UI 提示"副屏硬解不可用，已回退兼容模式"
3) isConfigSupported(stream.codec @ frame_w×frame_h)
   仅探两级：prefer-hardware → no-preference（**禁止 prefer-software 分支**，SPEC §3.3 纪律 2）
   两级全 false → 回退 MJPEG
4) configure() → 打开 GET /api/screen/stream，按 §2.1.3 解析
```

### 4.3 `nx2=false` 时必须与今天完全一致（逐项）

`/screen.mjpg` 端点、multipart 帧格式、`viewers` 计数与 `MAX_VIEWERS=2`、`/api/screen/quality` 三档、`/api/input` 全部触摸语义、P1 的 `<img>` + `object-fit: contain` + `mapXY()` 归一化、断连自动退出（`/api/stats` 失败 8s 退出）——全部保持 v1 行为，**刑部逐项回归**（SPEC §6 阶段一验收 3）。

### 4.4 运行期硬解失败的回退（不许静默黑屏）

1. `VideoDecoder.error` 回调触发 ⇒ 先自动 `configure()` 重配 + `POST /api/screen/idr`，进入"等待 IDR"。
2. 同一会话内连续失败 ≥ 3 次，或 30s 内无法出图 ⇒ 降级为**兼容模式**：停掉 NXS2 会话，切 `/screen.mjpg`，行为回到 §4.3。
3. UI 必须给出**可读原因**（不允许黑屏/白屏/静默）：

| 触发 | UI 文案 |
|---|---|
| `QuotaExceededError` / 解码器被系统回收 | `平板解码器被系统回收，已切换兼容模式` |
| `NotSupportedError` / 两级 `isConfigSupported` 全 false | `平板不支持该硬解格式，已切换兼容模式` |
| 持续 decode error（码流不可解） | `码流解码失败，已切换兼容模式` |
| `isSecureContext === false` | `副屏硬解不可用，已回退兼容模式` |

4. 卡片上必须常驻 **「回退兼容模式」** 按钮：点击即切换到 `/screen.mjpg`（纯前端状态切换，**不发新请求、不改服务端、不需重装 APK、不需重启服务**），并在控制条标注当前模式（`NXS2` / `MJPEG`）。
5. 反过来，MJPEG 正常时不提供"升级到 NXS2"的手动按钮（避免用户把 `nx2=false` 的服务端逼进错误路径）。

### 4.5 回退矩阵

| 触发条件 | 服务端动作 | 平板动作 | 需要重装 APK？ |
|---|---|---|---|
| `stream.nx2=false`（阶段一默认） | `/api/screen/stream` 503 | 走 `/screen.mjpg` | 否 |
| 硬解运行期失败（见 §4.4） | 无（只回 `idr` 请求） | 切 MJPEG + 提示 + 按钮 | 否 |
| 编码器初始化失败 | `nx2=false` + `status.error` | 见 `nx2=false` 分支 | 否 |
| 采集持续失败 > 5s | 拆流、`status.error` 如实回报 | P1 显示"副屏未就绪"+ 重试 | 否 |

---

## 5. 错误码与失败语义总表

### 5.1 统一约定

- 非流式响应一律 `Content-Type: application/json; charset=utf-8`，`Cache-Control: no-store`，UTF-8，body 形如 `{"ok":bool,"error":"<中文或英文短语>", ...}`。
- **最大不变量：任何业务失败路径不得抛 500 / 不得泄栈**（v1 红线段）。`pc_ext` 的兜底 500 `{"ok":false,"error":"internal"}` 仅用于真正的未捕获异常。
- 二进制流端点（`/screen.mjpg`、`/api/screen/stream`、`/api/screen/selftest` 成功分支）不套 JSON 约定；**它们的失败分支仍返回 JSON 错误体**。

### 5.2 状态码总表

| 码 | 含义 | 出现端点 | 示例响应体 |
|---|---|---|---|
| `200` | 成功（含"业务失败但不抛错"的场景） | 全部 JSON 端点 | `{"ok":true,...}` |
| `400` | 请求体非法（坏 JSON / 字段类型错 / 枚举越界） | `/api/input`（`bad json`、`unknown input type`、`invalid x/y/button/dy`）、`/api/screen/quality`（`bad json`、`invalid mode`）、`/api/launch` | `{"ok":false,"error":"bad json"}` |
| `404` | 资源/资产不存在 | `/api/app/icon`、`POST /api/launch`（未知 id）、**`/api/screen/selftest`（资产缺失）** | `{"ok":false,"error":"..."}` |
| `405` | 方法不允许 | `GET /api/screen/start|stop|idr`、`POST /screen.mjpg|/api/screen/stream|/api/screen/selftest` | `{"ok":false,"error":"method not allowed"}` |
| `409` | 前提不满足（副屏未就绪） | `/api/input`、**`POST /api/screen/idr`** | `{"ok":false,"error":"副屏未就绪"}` |
| `413` | 请求体超限（> `MAX_BODY=4096`） | `/api/input`、`/api/screen/quality` | `{"ok":false,"error":"body too large"}` |
| `416` | **【v2 新增 N9】** Range 不支持 | **仅** `/api/screen/selftest` | `{"ok":false,"error":"阶段一不支持 Range 请求，请整段读取"}` |
| `503` | 服务不可用（未就绪 / 并发满 / NXS2 未启用） | `/screen.mjpg`、**`/api/screen/stream`** | `{"ok":false,"error":"副屏未就绪"}` / `{"ok":false,"error":"viewer limit reached","viewers":2,"max_viewers":2}` / `{"ok":false,"error":"NXS2 未启用"}` |

### 5.3 `ok` 语义例外表（务必对齐，别按 HTTP 码猜）

| 端点 | HTTP | `ok` 的准确含义 |
|---|---|---|
| `POST /api/screen/start` | 恒 `200` | **`ok=true` 表示"已就绪"（`active==true`）**，不是"请求被受理"（v1 原语义，沿用不改）。未就绪时 `ok=false` + `error`（如 `"虚拟显示驱动未安装"`），HTTP 仍 200 |
| `POST /api/screen/stop` | 恒 `200` | `ok=true` 恒成立（停止操作成功），`active` 如实为 `false` |
| `POST /api/screen/idr` | `200`/`409` | `ok=true` = IDR 请求已受理（**不代表已产出**）；`ok=false` + `error` = 未受理 |
| `POST /api/input` | `200`/`400`/`409`/`413` | `ok=true` = 已注入或已被限流丢弃（v1 原语义）；注入失败 `200 ok:false` |
| `GET|POST /api/screen/quality` | `200` | `ok=true` = 当前档位视图有效 |
| `PUT/`其他 | — | 无 |

### 5.4 `status.error` 文案口径（中文固定串，前端直接展示）

| 场景 | `error` 文案 | 依据 |
|---|---|---|
| 平台不支持虚拟显示器 | `当前系统不支持虚拟显示器` | v1 实装 |
| 驱动未安装 | `虚拟显示驱动未安装` | v1 契约 §2.2 |
| 原生采集失败已降级 | `原生采集失败，已降级 dxcam` | SPEC §6 阶段三第 6 条（**条文原文**） |
| 采集设备打开失败持续 > 5s（`OPEN_FAIL_LIMIT`） | `采集设备打开失败，副屏已停止` **【未明示 R6】** | §6 阶段三第 7 条（只要求"如实回报"，未给文案） |
| 虚拟屏被移除且重建中 | `虚拟显示器已消失，正在重建` **【未明示 R6】** | §2.6 / §7.1 |
| 虚拟屏重建彻底失败 | `虚拟显示器已消失` **【未明示 R6】** | 同上 |
| H.264 硬编码器不可用（初始化失败） | `H.264 硬编码器不可用，已回退 MJPEG` **【未明示 R6】**（同时 `stream.nx2=false`） | §5.5 回退语义 |
| 编码耗时连续超预算 | **不写 `error`**，只记告警日志 | SPEC §2.5 约束 4（不得静默降档、不改用户选择） |

`error` 为 `null` 表示无错误。**`error` 非空时 `ok` MUST 为 `false`**（除 `active=false` 且仅有历史错误提示的场景，仍按 v1 实装：`ok` 由 `supported`/`driver_installed` 决定）。

---

## 6. 契约测试清单（刑部/前后端逐条打勾）

> 全部在本机 `127.0.0.1:8765` 上可执行、可观测（服务端日志 `service.log`、HTTP 头、字节断言）。不改生产配置；如必须临时改（如 `MAX_VIEWERS`），测完立即改回并在 QA 报告注明（Q5）。

| ID | 验证项 | 操作 | 期望（可观测） |
|---|---|---|---|
| C1 | NXS2 头长度与 magic | 建立 `/api/screen/stream` 后读前 24 字节 | 恰好 24 字节可解，`magic==b"NXS2"`，`struct.Struct("<4sBBHIQI").size==24` |
| C2 | `type`/`flags`/`reserved` 合法 | 连续解析前 20 帧 | `1<=type<=5`（无 `6`）；`reserved==0`；`flags & 0xF8 == 0` |
| C3 | `len` 与实际字节一致 | 每帧按 `len` 读 payload | 无截断、无跨帧粘连；下一帧 magic 仍为 `NXS2` |
| C4 | 首帧为流配置 | 新连接第一帧 | `type==4`，`len==12`，`frame_w/frame_h` 与 `status.frame_w/frame_h` 一致 |
| C5 | 首个视频帧必 IDR | 新连接第一个 `type==1` | `flags & 1 == 1`，且 AU 内含 SPS(7)/PPS(8) NAL |
| C6 | `seq` 单调 / `pts_us` 单调不减 | 连续 100 帧 | `seq` 严格递增；`pts_us` 不减；`pts_us` 单位微秒（相邻差值 ≈ 帧间隔 40000±20%） |
| C7 | `type=4` 三处一致 | 对比 `type=4` payload 与 `status.stream` | `profile==100`、`level==50`、`codec` 可解析为 `avc1.640032`、`fps==quality.target_fps` |
| C8 | `type=2` 重连首条必带位图 | 断开重连后看第一条 `type=2` | `len == 14 + w*h*4`（带 BGRA） |
| C9 | `type=2` shape_id 回绕 | 构造 255→0 且形状不同（工部配合） | 平板光标形状更新；服务端日志有"new shape"记录 |
| C10 | `type=5` 保活 | 桌面静止 3s | 收到 `type=5` 且 `len==0`，≥1 次/秒；不产生 `<canvas>` 出帧 |
| C11 | 不使用 WebSocket / 不新增端口 | `curl -i` 看响应头；`adb reverse --list` | 响应头无 `Upgrade: websocket`；`adb reverse` 仍只有 `tcp:8765` 一条 |
| C12 | `nx2=false` 回退等价 | 将 `stream.nx2` 强制 `false` 后进 P1 | `/api/screen/stream` 返回 `503 {"ok":false,"error":"NXS2 未启用"}`；P1 走 `/screen.mjpg`，画面/三页导航/触摸/断连退出与改造前一致 |
| C13 | `POST /api/screen/idr` 幂等且非 GET | 连发 5 次 `POST`，再发 1 次 `GET` | 5 次均 `200 ok:true`，`service.log` 中新增 IDR ≤ 1；`GET` ⇒ `405` |
| C14 | idr 阻塞性 | 计时 10 次 `POST` | 响应 P95 ≤ 100ms，不等待帧产出 |
| C15 | idr 无 viewer / 未启用 | 无 viewer 时调用；`nx2=false` 时调用 | 无 viewer ⇒ `200 ok:true`；`nx2=false` ⇒ `200 ok:false` + `NXS2 未启用` |
| C16 | selftest 200 | 资产就位后 `curl -o t.h264 -D -` | `200`、`Content-Type: video/h264`、`Content-Length` 与文件大小一致、无 `Accept-Ranges`、`t.h264` 前 3 字节为 `00 00 01` |
| C17 | selftest 404 | 资产缺失时请求 | `404` + `{"ok":false,...}`，**HTTP 200 空流视为失败**（否则压测得"0 帧"假数据） |
| C18 | selftest 416 | 带 `Range: bytes=0-1023` 请求 | `416` + `{"ok":false,"error":"阶段一不支持 Range 请求，请整段读取"}`，且未发 `Accept-Ranges` |
| C19 | selftest 无副作用 | 请求前后对比 `status` | `active`/`viewers`/`quality` 全不变；`service.log` 无编码/采集动作 |
| C20 | status 字段"不缺不多" | 断言字段集合与类型 | 必含 §3.2 全部字段；`stream` 为对象且含 `nx2:bool/codec:str/profile:int/level:int`；`capture ∈ {"dxgi","dxcam"}`；无多余字段名与 §3.2 不一致 |
| C21 | quality 新字段 | `GET /api/screen/quality` | 含 `target_kbps`/`max_kbps`/`enc_budget_ms`，`high` 档 = `12000/15000/40.0`；v1 字段全部仍在且值语义不变 |
| C22 | 多 viewer 上限 | 同时开 MJPEG + NXS2 各 1 路，再开第 3 路 | 第 3 路 `503 viewer limit reached`（`max_viewers==2`）；断开后 `status.viewers` 归零 |
| C23 | 视频写不阻塞输入 | 慢速读流（限速客户端）同时打 `/api/input` | 输入响应 P95 不劣化；服务端未在 `_frame_cond` 内做 `wfile.write`（代码审查项） |
| C24 | `TCP_NODELAY` | 服务端自查 `getsockopt(TCP_NODELAY)`（`/api/input` 与 `/api/screen/stream` 两条连接） | 均为 1 |

---

## 7. 待皇帝裁定（SPEC 缺口与自相矛盾，未写入正式契约的部分）

> 以下 7 条均为我在 SPEC v3 与实装对照中发现的**缺口或位置分歧**。正文中已用 **【未明示 R*n*】** 标注其对应位置；请皇帝裁定后由尚书省修订本文件，我不自行改契约。

| # | 缺口 / 分歧 | 本文当前处置 | 我的建议 |
|---|---|---|---|
| **R1** | **码率字段归属**：任务书要求 `status` 里带 `quality.target_kbps`/`max_kbps`，而 SPEC §2.5 约束 3、§4.7.4、§9 均把它们写在 **`/api/screen/quality`**；status 现有平铺字段（`quality_mode`/`quality_tier`/`kbps`）也无 `quality` 嵌套对象 | 按 SPEC 放在 `quality` 端点；status **未加** `quality` 对象 | 若前端确实需要单次请求取全量，建议由 `status` **只读镜像** `quality:{mode,tier,target_kbps,max_kbps}`（阶段二追加 N10），但需皇帝准奏后再写入契约，避免与 §9 冲突 |
| **R2** | **帧头多个字段 SPEC 未定义**：① `type=3`（参数集）payload 格式未给；② `type=5` payload 未给（本文按 `len=0`）；③ `seq` 起始值/是否跨连接连续未定（本文按每连接自 0）；④ `pts_us` 时钟基准未定（本文按服务端单调时钟）；⑤ `flags` bit2「最后一帧」触发条件未定；⑥ `type=2` 中 `visible=0` 时 `w/h/BGRA` 的填充未定 | 已按上列建议值定稿并逐处标注【未明示 R2】 | 建议照本文件定稿；其中 `type=3` 建议明确"服务端不发（SPS/PPS 内联于 IDR）"，客户端仅跳过 |
| **R3** | **MJPEG 链路下 `target_kbps`/`max_kbps` 取值未定**：阶段一 `nx2=false` 时这两个字段返回什么？SPEC 只说"必须同时回报分辨率与码率" | 本文定 `0`（表示"当前链路非 H.264，无码率目标"） | 保留 `0`；或改 `null`。改 `null` 需同步前端判定，建议维持 `0`（类型稳定） |
| **R4** | **`/api/screen/stream` 的"未就绪"与并发语义未定**：① `nx2=false` 时该端点回什么？② `active=false` 时是否像 `/screen.mjpg` 那样隐式 `start()`？③ 是否与 MJPEG 共用 `MAX_VIEWERS=2` 与同一 `viewers` 计数？ | ①`503 + "NXS2 未启用"`；②对齐 MJPEG 隐式 start；③共用计数与上限 | 三条均建议照此定稿（共用计数可保证"合计不超过 2 路"的生产约束，也最省改造） |
| **R5** | **`status.capture` 在 `active=false` 时的取值未定**：SPEC 只说"如实回报当前采集路径，不得假报" | 本文定"返回当前配置值（`dxcam`），不返回 `null`" | 保留（前端不必处理 `null` 分支） |
| **R6** | **`status.error` 文案只有一条是 SPEC 原文**（`原生采集失败，已降级 dxcam`），其余（采集设备打开失败、虚拟屏消失、硬编码器不可用）SPEC 只要求"如实回报"，未给字符串；而前端要直接展示给用户 | 本文给出 4 条固定中文串（§5.4 标【未明示 R6】） | 建议照此定稿为**固定串**（禁止自由文案），便于刑部断言与前端展示 |
| **R7** | **两处实装与 SPEC 的偏差**（我只记录、未改代码）：① SPEC §4.7.4 提到 status 需回报 `capture_thread`，但 §6 阶段三只要求 `capture`，且 `capture_thread` **无类型/语义定义**；② 实装 `monitor/selftest_feed.py` 另开 `/api/screen/selftest/meta` 子端点（SPEC 未定义），且 404 响应体带服务器**绝对路径** `asset`（A9 安全项建议收敛） | ① 未写入契约（`capture_thread` 语义空白，无法定稿）；② 未写入契约（客户端不得依赖 `/meta`） | ① 要么补定义、要么从 SPEC 删除该字段；② 建议 `/meta` 保留但降级为调试用、客户端禁止依赖；404 响应去掉绝对路径或改为相对路径 |

---

## 8. 本文件的诚实性声明（未实测项）

以下内容**没有实测依据**，属"照 SPEC 条文推导/照实装对齐"，刑部验收时须以实测为准：

1. NXS2 帧头各字段的取值（`profile=100`/`level=50`/`codec="avc1.640032"`）来自 SPEC §4.1 参数集与 §5.5 codec 串的推导，**未在真实码流上逐个核对**（阶段二 QSV 就绪后才有真实流）。
2. `selftest` 端点行为（`video/h264`、416、404 文案、256KB 分块）来自**阅读 `monitor/selftest_feed.py`**，我**未实际发请求验证**（不得启停 8765 服务）；`tablet\assets\` 目录不存在是**文件系统核查结论**，故 404 分支是当下必然路径。
3. `status` 的 `rect`/`position_ok`/`capturing`/`fps_actual`/`quality_*`/`frame_w`/`frame_h`/`jpeg_q`/`cursor_drawn`/`kbps`/`fallback`/`ts` 的**具体类型与出现条件**来自阅读 `screen_bridge.py:_status_view()`，未实机取真值（示例中的 `kbps=74227` 取自 SPEC §2.5 引用 `service.log` 的历史值，仅作示例）。
4. §2.1.7 的 `TCP_NODELAY`、2.0s 写超时、0.25s 断连探测：前者为 SPEC §5.4 要求（服务端侧入回归），后两者为 v1 `_serve_mjpeg` 的既有实现，**`/api/screen/stream` 尚未实现**，属"应然"规定。
5. 所有 **【未明示 R*n*】** 标注的取值均为我的定稿建议，皇帝未准前不具约束力。

---

## 9. 皇帝裁定（2026-12-25，逐条对应 §7）

| # | 裁定 | 生效方式 |
|---|---|---|
| **R1** | **准**：`status` **暂不加** `quality` 镜像（阶段一/二都不加），前端要码率就读 `/api/screen/quality`。避免与 SPEC §2.5 双写冲突；若阶段二实测发现前端确实需要单请求取全量，再作为 N10 追加。 | 本文现状即最终 |
| **R2** | **准**：①`type=3` **服务端不发**（SPS/PPS 内联于每个 IDR），客户端仅需跳过；②`type=5` `len=0`；③`seq` **每连接自 0**；④`pts_us` 用服务端单调时钟；⑤`flags` bit2 仅用于"流即将结束"；⑥`visible=0` 时 `w/h=0`、不带 BGRA。 | 本文现状即最终 |
| **R3** | **准**：MJPEG 链路下 `target_kbps`/`max_kbps` 返 **`0`**（不返 `null`），保持类型稳定。 | 本文现状即最终 |
| **R4** | **准**三条：`nx2=false` ⇒ `503 "NXS2 未启用"`；`active=false` ⇒ 与 MJPEG 一样**隐式 start**；与 MJPEG **共用** `MAX_VIEWERS=2` 与同一 `viewers` 计数。 | 阶段二实装时执行 |
| **R5** | **准**：`capture` 在 `active=false` 时返回当前**配置值**（`dxcam`），不返 `null`。 | 本文现状即最终 |
| **R6** | **准**：`status.error` 用**固定中文串**，禁止自由文案（刑部据此断言，前端直接展示）。 | 本文现状即最终 |
| **R7** | ①**从 SPEC 删除** `capture_thread` 字段（语义空白，且与阶段三 `capture` 重复）；②`/api/screen/selftest/meta` **保留但降级为调试端点，客户端禁止依赖**；③404 响应体**已去掉绝对路径**（改为相对路径 `tablet/assets/…`，皇帝已核 `selftest_feed.py`）。 | ①待 SPEC 修订；②③已生效 |

**另裁**：自测码流资产按 **1200 帧（20s）@60fps** 生成（SPEC Step 1 要求"时长 ≥ 20s"优先于 Task #14 的"≥600 帧"，两者取交集），`high` 档 `TargetKbps=12000` ⇒ 资产约 **30MB**。

