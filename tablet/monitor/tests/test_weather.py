# -*- coding: utf-8 -*-
"""weather_api.py 自测（户部）。

用法：
    python tests/test_weather.py          # 纯离线单测（不发任何网络请求）
    python tests/test_weather.py --live   # 追加实测：真实调用一次 /api/weather 载荷逻辑（需外网）

覆盖：
  * WMO code -> 中文 desc + icon 全量映射（0..99 契约列出的全部代码）
  * 风向 8 方位、周几、日期补零、数值 1 位小数
  * parse_weather 字段类型（temp/feels/humidity/wind 数值型，daily 4 条）
  * 缓存命中（第二次不再联网）、失败回退 stale / ok:false、handle_get 路由
"""
import json
import os
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
_MONITOR = os.path.dirname(_HERE)
if _MONITOR not in sys.path:
    sys.path.insert(0, _MONITOR)

import weather_api as W  # noqa: E402

_PASS = 0
_FAIL = []


def check(cond, name):
    global _PASS
    if cond:
        _PASS += 1
    else:
        _FAIL.append(name)
        print("  FAIL: %s" % name)


def _reset_state(keep_cache=False):
    """重置模块内部状态，保证用例互不影响。"""
    with W._lock:
        if not keep_cache:
            W._cache = None
            W._cache_ts = 0.0
        W._last_attempt = 0.0
    W._ensure_thread = lambda: None     # 单测不启后台线程


SAMPLE = {
    "latitude": 41.78,
    "longitude": 123.43,
    "timezone": "Asia/Shanghai",
    "current": {
        "time": "2026-12-24T20:00",
        "interval": 900,
        "temperature_2m": -8.34,
        "apparent_temperature": -12.66,
        "relative_humidity_2m": 62,
        "weather_code": 71,
        "wind_speed_10m": 3.456,
        "wind_direction_10m": 305,
    },
    "daily": {
        "time": ["2026-12-24", "2026-12-25", "2026-12-26", "2026-12-27"],
        "weather_code": [71, 3, 0, 95],
        "temperature_2m_max": [-4.2, -1.0, 2.5, 0.04],
        "temperature_2m_min": [-15.0, -12.5, -9.96, -6.0],
    },
}
LOC = {"city": "沈阳市", "region": "辽宁", "lat": 41.7806, "lon": 123.4314}


def test_wmo_mapping():
    print("[1] WMO 映射")
    expected = {
        0: "sun", 1: "partly", 2: "partly", 3: "cloud",
        45: "fog", 48: "fog",
        51: "drizzle", 53: "drizzle", 55: "drizzle", 56: "drizzle", 57: "drizzle",
        61: "rain", 63: "rain", 65: "rain", 66: "rain", 67: "rain",
        71: "snow", 73: "snow", 75: "snow", 77: "snow", 85: "snow", 86: "snow",
        80: "rain", 81: "rain", 82: "rain",
        95: "thunder", 96: "thunder", 99: "thunder",
    }
    valid_icons = {"sun", "partly", "cloud", "fog", "drizzle", "rain", "snow", "thunder"}
    for code, icon in expected.items():
        desc, got_icon = W.wmo_info(code)
        check(got_icon == icon, "code %s icon=%s" % (code, got_icon))
        check(isinstance(desc, str) and desc and desc != "未知", "code %s desc=%r" % (code, desc))
        check(got_icon in valid_icons, "code %s icon valid" % code)
    for code, desc in [(0, "晴"), (3, "阴"), (45, "雾"), (61, "小雨"), (71, "小雪"), (95, "雷阵雨")]:
        check(W.wmo_info(code)[0] == desc, "code %s desc==%s" % (code, desc))
    # 全量覆盖：地图里每个 icon 都必须合法，每个 desc 非空
    for c, (d, i) in W.WMO_MAP.items():
        check(i in valid_icons and bool(d), "WMO_MAP[%s]" % c)
    # 未知/脏输入不抛异常
    check(W.wmo_info(1234) == ("未知", "cloud"), "unknown code 1234")
    check(W.wmo_info(None) == ("未知", "cloud"), "code None")
    check(W.wmo_info("abc") == ("未知", "cloud"), "code 'abc'")
    check(W.wmo_info("71") == ("小雪", "snow"), "code '71' 字符串可解析")


def test_wind_and_week():
    print("[2] 风向 / 周几")
    cases = {0: "北风", 22.4: "北风", 22.5: "东北风", 45: "东北风", 90: "东风", 135: "东南风",
             180: "南风", 225: "西南风", 270: "西风", 292: "西风", 292.5: "西北风", 315: "西北风", 337.4: "西北风",
             337.5: "北风", 359.9: "北风", 360: "北风", -45: "西北风", 305: "西北风", 247.4: "西南风", 247.5: "西风"}
    for deg, want in cases.items():
        got = W.wind_dir_cn(deg)
        check(got == want, "wind_dir_cn(%s)=%s want %s" % (deg, got, want))
    check(W.wind_dir_cn(None) == "", "wind_dir_cn(None) 空串")
    check(W.wind_dir_cn("x") == "", "wind_dir_cn('x') 空串")

    check(W.weekday_cn("2026-12-24") == "周四", "2026-12-24 周四")
    check(W.weekday_cn("2026-12-25") == "周五", "2026-12-25 周五")
    check(W.weekday_cn("2026-12-26") == "周六", "2026-12-26 周六")
    check(W.weekday_cn("2026-12-27") == "周日", "2026-12-27 周日")
    check(W.weekday_cn("2026-12-28") == "周一", "2026-12-28 周一")
    check(W.weekday_cn("2026-01-01") == "周四", "2026-01-01 周四")


def test_url_and_parse():
    print("[3] URL 与解析")
    url = W.build_weather_url(39.9042, 116.4074)
    for frag in ["https://api.open-meteo.com/v1/forecast?latitude=39.9042&longitude=116.4074",
                 "current=temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,"
                 "wind_speed_10m,wind_direction_10m",
                 "daily=weather_code,temperature_2m_max,temperature_2m_min",
                 "timezone=auto", "forecast_days=4", "wind_speed_unit=ms"]:
        check(frag in url, "url 含 %s" % frag)

    p = W.parse_weather(SAMPLE, LOC)
    check(p["ok"] is True, "parse ok")
    check(p["city"] == "沈阳市" and p["region"] == "辽宁", "city/region")
    check(p["temp"] == -8.3 and isinstance(p["temp"], float), "temp -8.3 float: %r" % p["temp"])
    check(p["feels"] == -12.7 and isinstance(p["feels"], float), "feels -12.7: %r" % p["feels"])
    check(p["code"] == 71 and isinstance(p["code"], int) and not isinstance(p["code"], bool), "code int 71")
    check(p["desc"] == "小雪" and p["icon"] == "snow", "desc/icon")
    check(p["humidity"] == 62 and isinstance(p["humidity"], (int, float)), "humidity 62 数值型")
    check(p["wind"] == 3.5 and isinstance(p["wind"], float), "wind 3.5: %r" % p["wind"])
    check(p["wind_dir"] == "西北风", "wind_dir 西北风")
    check(p["source"] == "open-meteo", "source")
    check(isinstance(p["updated"], float) and abs(p["updated"] - time.time()) < 5, "updated 为当前时间戳")
    for k in ("temp", "feels", "humidity", "wind", "code"):
        check(isinstance(p[k], (int, float)) and not isinstance(p[k], bool), "%s 数值型" % k)

    daily = p["daily"]
    check(isinstance(daily, list) and len(daily) == 4, "daily 长度 4: %d" % len(daily))
    check(daily[0]["date"] == "2026-12-24" and daily[0]["week"] == "周四", "daily[0] date/week")
    check(daily[0]["code"] == 71 and daily[0]["desc"] == "小雪" and daily[0]["icon"] == "snow", "daily[0] code")
    check(daily[1]["icon"] == "cloud" and daily[1]["desc"] == "阴", "daily[1] 阴")
    check(daily[2]["desc"] == "晴" and daily[2]["icon"] == "sun", "daily[2] 晴")
    check(daily[3]["icon"] == "thunder", "daily[3] 雷")
    check(daily[0]["tmax"] == -4.2 and daily[0]["tmin"] == -15.0, "daily[0] tmax/tmin: %r %r" % (daily[0]["tmax"], daily[0]["tmin"]))
    check(daily[2]["tmax"] == 2.5 and daily[2]["tmin"] == -10.0, "daily[2] tmax/tmin 舍入")
    check(all(isinstance(d["tmax"], float) and isinstance(d["tmin"], float) for d in daily), "tmax/tmin 均为 float")
    for d in daily:
        check(set(d.keys()) == {"date", "week", "code", "desc", "icon", "tmax", "tmin"}, "daily keys")
        check(len(d["date"]) == 10 and d["date"][4] == "-" and d["date"][7] == "-", "date 补零 YYYY-MM-DD")
        check(d["week"] in ("周一", "周二", "周三", "周四", "周五", "周六", "周日"), "week 中文")
    # 可 JSON 序列化且无 NaN
    s = json.dumps(p, ensure_ascii=False, allow_nan=False)
    check('"ok": true' in s or '"ok":true' in s, "json 可序列化")

    # 脏数据 / 残缺数据
    for bad, label in [({}, "空 dict"), ({"error": True, "reason": "bad"}, "open-meteo error"),
                       ({"current": {}, "daily": SAMPLE["daily"]}, "缺温度"),
                       ({"current": SAMPLE["current"], "daily": {}}, "缺 daily"),
                       ("oops", "非 dict")]:
        try:
            W.parse_weather(bad, LOC)
            check(False, "应拒绝: %s" % label)
        except Exception:
            check(True, "拒绝 %s" % label)

    # 缺体感/湿度时仍能产出（不抛）
    sample2 = json.loads(json.dumps(SAMPLE))
    sample2["current"].pop("apparent_temperature")
    sample2["current"].pop("relative_humidity_2m")
    sample2["current"].pop("wind_direction_10m")
    p2 = W.parse_weather(sample2, LOC)
    check(p2["feels"] == p2["temp"] and p2["humidity"] is None and p2["wind_dir"] == "", "缺字段兜底")


def test_env_override():
    print("[4] 环境变量覆盖")
    keys = ("NEXUS_CITY_LAT", "NEXUS_CITY_LON", "NEXUS_CITY_NAME")
    old = {k: os.environ.get(k) for k in keys}
    try:
        for k in keys:
            os.environ.pop(k, None)
        check(W._env_location() is None, "未设置 -> None")
        os.environ["NEXUS_CITY_LAT"] = "31.2304"
        os.environ["NEXUS_CITY_LON"] = "121.4737"
        os.environ["NEXUS_CITY_NAME"] = "上海"
        loc = W.get_location()           # 不应触发网络
        check(loc["lat"] == 31.2304 and loc["lon"] == 121.4737 and loc["city"] == "上海", "override 生效: %r" % loc)
        os.environ.pop("NEXUS_CITY_LAT")
        os.environ.pop("NEXUS_CITY_LON")
        loc2 = W.get_location()
        check(loc2["city"] == "上海" and loc2["lat"] == 39.9042, "仅 NAME -> 北京坐标占位: %r" % loc2)
        os.environ["NEXUS_CITY_LAT"] = "999"
        os.environ["NEXUS_CITY_LON"] = "999"
        os.environ["NEXUS_CITY_NAME"] = "上海"
        # 非法经纬度被忽略，回落仅 NAME 分支
        loc3 = W._env_location()
        check(loc3 is not None and loc3["lat"] == 39.9042, "非法经纬度被忽略")
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def test_cache_and_failure():
    print("[5] 缓存 / 失败回退 / 路由")
    orig_fetch = W._fetch_weather
    calls = []

    def fake_fetch(deadline):
        calls.append(time.monotonic())
        return W.parse_weather(SAMPLE, LOC)

    try:
        # 5.1 首次同步抓取 → 缓存；第二次命中缓存不再联网
        _reset_state()
        W._fetch_weather = fake_fetch
        p1 = W.get_payload()
        check(p1.get("ok") is True and len(calls) == 1, "首次抓取一次")
        check("stale" not in p1, "新鲜数据不带 stale")
        t0 = time.perf_counter()
        p2 = W.get_payload()
        dt = (time.perf_counter() - t0) * 1000
        check(len(calls) == 1 and p2["ok"] and dt < 50, "缓存命中不联网 (%.2fms)" % dt)
        # 修改返回值不影响缓存
        p2["daily"].clear()
        check(len(W.get_payload()["daily"]) == 4, "返回副本不污染缓存")

        # 5.2 缓存过期 + 抓取失败 → 返回旧数据 + stale:true
        with W._lock:
            W._cache_ts = time.time() - W.CACHE_TTL - 5
        def fail_fetch(deadline):
            calls.append(time.monotonic())
            raise RuntimeError("simulated network down")
        W._fetch_weather = fail_fetch
        p3 = W.get_payload()
        check(len(calls) == 2, "过期后重试联网")
        check(p3.get("ok") is True and p3.get("stale") is True, "失败回退旧缓存 stale:true: %r" % {k: p3.get(k) for k in ("ok", "stale")})
        check(len(p3["daily"]) == 4 and p3["city"] == "沈阳市", "旧缓存内容保留")

        # 5.3 无缓存 + 抓取失败 → ok:false（不抛异常）
        _reset_state()
        W._fetch_weather = fail_fetch
        p4 = W.get_payload()
        check(p4.get("ok") is False and isinstance(p4.get("error"), str) and p4["error"], "无缓存失败 -> ok:false+error: %r" % p4)
        check(json.dumps(p4, ensure_ascii=False, allow_nan=False), "错误载荷可序列化")

        # 5.4 并发单飞：两个线程同时过期，只联网一次
        _reset_state()
        slow_calls = []

        def slow_fetch(deadline):
            slow_calls.append(1)
            time.sleep(0.25)
            return W.parse_weather(SAMPLE, LOC)
        W._fetch_weather = slow_fetch
        import threading
        out = []
        ts = [threading.Thread(target=lambda: out.append(W.get_payload())) for _ in range(4)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        check(len(slow_calls) == 1, "并发 4 请求只联网 1 次: %d" % len(slow_calls))
        check(len(out) == 4 and all(o.get("ok") and len(o["daily"]) == 4 for o in out), "4 个响应均正常")

        # 5.5 handle_get 路由
        class FakeH(object):
            def __init__(self):
                self.sent = []
            def _json(self, obj):
                self.sent.append(obj)
            def _send(self, code, body, ctype):
                self.sent.append((code, json.loads(body.decode("utf-8")), ctype))

        _reset_state()
        W._fetch_weather = fake_fetch
        h = FakeH()
        check(W.handle_get(h, "/api/apps", {}) is False and not h.sent, "非 /api/weather 返回 False 且不响应")
        h2 = FakeH()
        check(W.handle_get(h2, "/api/weather", {"a": ["1"]}) is True, "/api/weather 返回 True")
        check(len(h2.sent) == 1 and h2.sent[0]["ok"] is True, "handle_get 已写响应")

        # 5.6 内部异常也不外抛（_send 兜底路径）
        class RawH(object):
            def __init__(self):
                self.sent = []
            def _send(self, code, body, ctype):
                self.sent.append((code, json.loads(body.decode("utf-8")), ctype))
        h3 = RawH()
        check(W.handle_get(h3, "/api/weather", {}) is True, "无 _json 的 handler 走 _send")
        check(h3.sent and h3.sent[0][0] == 200 and h3.sent[0][1]["ok"] is True, "_send 200 + JSON")

        # 5.7 get_payload 自己抛异常也不会从 handle_get 冒出
        def boom():
            raise RuntimeError("boom")
        orig_get = W.get_payload
        W.get_payload = boom
        try:
            h4 = FakeH()
            check(W.handle_get(h4, "/api/weather", {}) is True, "get_payload 异常仍返回 True")
            check(h4.sent and h4.sent[0]["ok"] is False, "异常 -> ok:false")
        finally:
            W.get_payload = orig_get
    finally:
        W._fetch_weather = orig_fetch
        _reset_state()


def run_live():
    print("[LIVE] 实测 get_payload（真实网络）")
    _reset_state()
    t0 = time.time()
    p1 = W.get_payload()
    t1 = time.time() - t0
    print("  首次耗时: %.2fs" % t1)
    print("  " + json.dumps(p1, ensure_ascii=False))
    t0 = time.time()
    p2 = W.get_payload()
    t2 = (time.time() - t0) * 1000
    print("  缓存命中: %.2fms" % t2)
    check(p1.get("ok") is True, "live ok:true")
    check(t1 <= 11.5, "live 首次 <= 11.5s (%.2fs)" % t1)
    check(t2 < 50, "live 缓存命中 < 50ms (%.2fms)" % t2)
    check(len(p1.get("daily", [])) == 4, "live daily 4 条")
    check(isinstance(p1.get("temp"), (int, float)) and isinstance(p1.get("humidity"), (int, float))
          and isinstance(p1.get("wind"), (int, float)), "live 数值字段为 number")
    print("  城市: %s %s  %.1f°C %s 体感%.1f 湿度%s 风%s %.1fm/s" % (
        p1.get("city"), p1.get("region"), p1.get("temp", 0), p1.get("desc"),
        p1.get("feels", 0), p1.get("humidity"), p1.get("wind_dir"), p1.get("wind", 0)))
    for d in p1.get("daily", []):
        print("    %s %s %s(tmax=%s,tmin=%s)" % (d["date"], d["week"], d["desc"], d["tmax"], d["tmin"]))


def run_http(base="http://127.0.0.1:8765"):
    """实测已运行服务的 GET /api/weather 两次（第一次含网络抓取，第二次应命中缓存）。"""
    import requests
    print("[HTTP] 实测 %s/api/weather" % base)
    s = requests.Session()
    s.trust_env = False
    res = []
    for i in range(2):
        t0 = time.time()
        r = s.get(base + "/api/weather", timeout=20)
        dt = time.time() - t0
        print("  第 %d 次: HTTP %s  %.3fs  Content-Type=%s  Cache-Control=%s  bytes=%d"
              % (i + 1, r.status_code, dt, r.headers.get("Content-Type"),
                 r.headers.get("Cache-Control"), len(r.content)))
        j = r.json()
        res.append((dt, r.status_code, j))
        print("  " + json.dumps(j, ensure_ascii=False))
    d1, c1, j1 = res[0]
    d2, c2, j2 = res[1]
    check(c1 == 200 and c2 == 200, "HTTP 200")
    check(j1.get("ok") is True, "第一次 ok:true")
    check(d1 <= 11.5, "第一次耗时 <= 11.5s (%.2fs)" % d1)
    check(d2 < 0.05, "第二次(缓存命中) < 50ms (%.1fms)" % (d2 * 1000))
    need = ["ok", "city", "region", "temp", "feels", "code", "desc", "icon", "humidity",
            "wind", "wind_dir", "updated", "source", "daily"]
    check(all(k in j1 for k in need), "字段齐全: 缺 %r" % [k for k in need if k not in j1])
    check(j1.get("source") == "open-meteo", "source=open-meteo")
    for k in ("temp", "feels", "humidity", "wind", "code"):
        check(isinstance(j1.get(k), (int, float)) and not isinstance(j1.get(k), bool),
              "%s 为数值型: %r" % (k, j1.get(k)))
    valid_icons = {"sun", "partly", "cloud", "fog", "drizzle", "rain", "snow", "thunder"}
    check(j1.get("icon") in valid_icons, "icon 合法: %r" % j1.get("icon"))
    daily = j1.get("daily") or []
    check(len(daily) == 4, "daily 长度 4: %d" % len(daily))
    for d in daily:
        check(set(d.keys()) == {"date", "week", "code", "desc", "icon", "tmax", "tmin"}, "daily keys")
        check(len(d["date"]) == 10 and d["date"][4] == "-" and d["date"][7] == "-", "date 补零: %r" % d["date"])
        check(d["week"] in ("周一", "周二", "周三", "周四", "周五", "周六", "周日"), "week: %r" % d["week"])
        check(d["icon"] in valid_icons, "daily icon: %r" % d["icon"])
        check(isinstance(d["tmax"], (int, float)) and isinstance(d["tmin"], (int, float)), "tmax/tmin 数值型")
    check(j1.get("updated") == j2.get("updated"), "第二次命中同一缓存 (updated 相同)")
    check("stale" not in j1, "正常数据不带 stale")
    print("  城市: %s %s  %.1f°C %s(体感 %.1f) 湿度 %s%% 风 %s %.1fm/s  updated=%.0f" % (
        j1.get("city"), j1.get("region"), j1.get("temp", 0), j1.get("desc"), j1.get("feels", 0),
        j1.get("humidity"), j1.get("wind_dir"), j1.get("wind", 0), j1.get("updated", 0)))


def run_netfail():
    """真实 socket 级失败演练：把接口地址指向本机未监听端口，确认不抛异常、按时返回。"""
    print("[NETFAIL] socket 级失败演练（指向 127.0.0.1:9）")
    real_fetch = W._fetch_weather
    _reset_state()
    old_loc_url, old_wurl = W.LOC_URL, W.WEATHER_URL
    W._loc_cache = None
    W.LOC_URL = "http://127.0.0.1:9/json"
    W.WEATHER_URL = "http://127.0.0.1:9/v1/forecast"
    try:
        t0 = time.time()
        p = W.get_payload()
        dt = time.time() - t0
        check(p.get("ok") is False and isinstance(p.get("error"), str) and p["error"], "无缓存失败 -> ok:false")
        check(dt < 12.0, "失败路径 <= 12s (%.2fs)" % dt)
        check(json.dumps(p, ensure_ascii=False, allow_nan=False), "错误 JSON 可序列化")
        print("  无缓存失败: %.2fs -> %s" % (dt, json.dumps(p, ensure_ascii=False)))

        # 有旧缓存 + 缓存过期 + 网络失败 -> 旧数据 + stale:true
        _reset_state()
        W.LOC_URL, W.WEATHER_URL = old_loc_url, old_wurl
        W._fetch_weather = lambda deadline: W.parse_weather(SAMPLE, LOC)
        W.get_payload()
        W._fetch_weather = real_fetch
        with W._lock:
            W._cache_ts = time.time() - W.CACHE_TTL - 1
        W.LOC_URL = "http://127.0.0.1:9/json"
        W.WEATHER_URL = "http://127.0.0.1:9/v1/forecast"
        t0 = time.time()
        p2 = W.get_payload()
        dt2 = time.time() - t0
        check(p2.get("ok") is True and p2.get("stale") is True, "有旧缓存失败 -> stale:true")
        check(len(p2.get("daily", [])) == 4 and dt2 < 12.0, "旧数据完整且 <= 12s (%.2fs)" % dt2)
        print("  旧缓存兜底: %.2fs -> ok=%s stale=%s city=%s" % (dt2, p2.get("ok"), p2.get("stale"), p2.get("city")))
    finally:
        W.LOC_URL, W.WEATHER_URL = old_loc_url, old_wurl
        W._fetch_weather = real_fetch
        W._loc_cache = None
        _reset_state()


if __name__ == "__main__":
    # 保证单测不受宿主环境覆盖影响
    for _k in ("NEXUS_CITY_LAT", "NEXUS_CITY_LON", "NEXUS_CITY_NAME"):
        os.environ.pop(_k, None)
    test_wmo_mapping()
    test_wind_and_week()
    test_url_and_parse()
    test_env_override()
    test_cache_and_failure()
    if "--live" in sys.argv:
        run_live()
    if "--http" in sys.argv:
        run_http()
    if "--netfail" in sys.argv:
        # 注意：--netfail 会重置模块状态，需放在 --live/--http 之后
        run_netfail()
    print("\n==== %d passed, %d failed ====" % (_PASS, len(_FAIL)))
    if _FAIL:
        for f in _FAIL:
            print("  FAILED: " + f)
        sys.exit(1)
