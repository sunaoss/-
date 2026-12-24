# -*- coding: utf-8 -*-
"""天气扩展模块（户部）—— NEXUS 第三页数据源。

契约：docs/CONTRACT.md §4
    GET /api/weather -> 200 application/json
    {"ok":true,"city":"北京","region":"北京市","temp":3.2,"feels":1.0,"code":0,
     "desc":"晴","icon":"sun","humidity":35,"wind":12.5,"wind_dir":"西北风",
     "updated":1766570000.0,"source":"open-meteo",
     "daily":[{"date":"2026-12-25","week":"周五","code":0,"desc":"晴","icon":"sun",
               "tmax":5.0,"tmin":-4.0}, ...]}

设计要点：
  * 模块顶层**只定义**，不发起任何网络请求、不启线程；重活全部延迟到首次 /api/weather。
  * 定位：ip-api（超时 5s，trust_env=False）→ 成功后进程生命周期缓存；
          失败回退北京；环境变量 NEXUS_CITY_LAT / NEXUS_CITY_LON / NEXUS_CITY_NAME 可覆盖（跳过定位）。
  * 天气：open-meteo（当前 + 4 日预报，timezone=auto，wind_speed_unit=ms）。
  * 缓存 15 分钟；首次请求同步抓取（硬预算 TOTAL_BUDGET 秒，< 12s），并懒启动后台守护线程每 15 分钟刷新。
  * 任何失败都不向客户端抛异常/500：有旧缓存 → 返回旧数据并加 "stale": true；
    无缓存 → {"ok": false, "error": "..."}（HTTP 200）。
  * 单飞（single-flight）：并发请求只让一个线程真正联网，其余等待后复用结果。
"""
import json
import os
import sys
import threading
import time
import traceback
from datetime import date, datetime

import requests

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------
CACHE_TTL = 15 * 60          # 结果缓存 15 分钟
REFRESH_INTERVAL = 15 * 60   # 后台刷新间隔 15 分钟
LOC_TIMEOUT = 5.0            # ip-api 超时（契约）
WEATHER_TIMEOUT = 8.0        # open-meteo 超时（契约）
CONNECT_TIMEOUT = 3.0        # TCP 连接超时（与读超时分开显式设置）
TOTAL_BUDGET = 11.0          # 单次同步抓取的总时间预算（硬上限，< 12s 红线）

LOC_URL = "http://ip-api.com/json/?lang=zh-CN&fields=status,city,regionName,lat,lon"
WEATHER_URL = "https://api.open-meteo.com/v1/forecast"
SOURCE = "open-meteo"
USER_AGENT = "nexus-weather/1.0 (+local tablet dashboard)"

FALLBACK_LOCATION = {"city": "北京", "region": "北京市", "lat": 39.9042, "lon": 116.4074}

# WMO weather interpretation code -> (中文描述, 图标)
# 图标取值：sun | partly | cloud | fog | drizzle | rain | snow | thunder
WMO_MAP = {
    0: ("晴", "sun"),
    1: ("晴间多云", "partly"),
    2: ("多云", "partly"),
    3: ("阴", "cloud"),
    45: ("雾", "fog"),
    48: ("雾凇", "fog"),
    51: ("小毛毛雨", "drizzle"),
    53: ("毛毛雨", "drizzle"),
    55: ("大毛毛雨", "drizzle"),
    56: ("冻毛毛雨", "drizzle"),
    57: ("强冻毛毛雨", "drizzle"),
    61: ("小雨", "rain"),
    63: ("中雨", "rain"),
    65: ("大雨", "rain"),
    66: ("冻雨", "rain"),
    67: ("强冻雨", "rain"),
    71: ("小雪", "snow"),
    73: ("中雪", "snow"),
    75: ("大雪", "snow"),
    77: ("雪粒", "snow"),
    80: ("小阵雨", "rain"),
    81: ("阵雨", "rain"),
    82: ("强阵雨", "rain"),
    85: ("小阵雪", "snow"),
    86: ("强阵雪", "snow"),
    95: ("雷阵雨", "thunder"),
    96: ("雷阵雨伴冰雹", "thunder"),
    99: ("强雷阵雨伴冰雹", "thunder"),
}
UNKNOWN_WEATHER = ("未知", "cloud")

_WIND_DIRS = ("北", "东北", "东", "东南", "南", "西南", "西", "西北")
_WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")

# ---------------------------------------------------------------------------
# 模块状态（全部延迟初始化）
# ---------------------------------------------------------------------------
_lock = threading.Lock()         # 保护 _cache / _cache_ts / _last_attempt
_fetch_lock = threading.Lock()   # 单飞：同一时刻只有一个线程联网抓取
_thread_lock = threading.Lock()  # 保护 _thread

_cache = None                    # 最近一次成功的载荷 dict
_cache_ts = 0.0                  # 对应抓取完成时间（wall time）
_last_attempt = 0.0              # 最近一次抓取**尝试**结束的 monotonic 时间
_thread = None                   # 后台刷新线程
_loc_cache = None                # 进程生命周期的定位结果（仅缓存成功）
_loc_lock = threading.Lock()


# ---------------------------------------------------------------------------
# 纯函数：WMO 映射 / 风向 / 周几 / 数值规整
# ---------------------------------------------------------------------------
def _to_code(value):
    """把任意输入规整成 int 天气代码；无法识别返回 None。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    if f != f or f in (float("inf"), float("-inf")):
        return None
    return int(round(f))


def wmo_info(code):
    """WMO weather_code -> (中文 desc, icon)。未知代码返回 ('未知', 'cloud')。"""
    c = _to_code(code)
    if c is None:
        return UNKNOWN_WEATHER
    return WMO_MAP.get(c, UNKNOWN_WEATHER)


def wind_dir_cn(deg):
    """风向角度(度, 0=北, 顺时针) -> 中文八方位，如 '西北风'。"""
    try:
        d = float(deg)
    except (TypeError, ValueError):
        return ""
    if d != d or d in (float("inf"), float("-inf")):
        return ""
    d %= 360.0
    idx = int(((d + 22.5) % 360.0) // 45.0) % 8
    return _WIND_DIRS[idx] + "风"


def weekday_cn(value):
    """'YYYY-MM-DD' / date / datetime -> '周一'..'周日'。"""
    if isinstance(value, datetime):
        d = value.date()
    elif isinstance(value, date):
        d = value
    else:
        d = date.fromisoformat(str(value).strip()[:10])
    return _WEEKDAYS[d.weekday()]


def _round(value, ndigits=1):
    """安全数值规整：非数值/NaN/Inf 返回 None；否则四舍五入到 ndigits 位。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    if f != f or f in (float("inf"), float("-inf")):
        return None
    r = round(f, ndigits)
    if r == 0:
        r = 0.0  # 避免 -0.0
    return r


# ---------------------------------------------------------------------------
# 请求构造与解析（纯逻辑，便于离线单测）
# ---------------------------------------------------------------------------
def build_weather_url(lat, lon):
    """按契约拼 open-meteo 请求 URL。"""
    return (
        "%s?latitude=%.4f&longitude=%.4f"
        "&current=temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,"
        "wind_speed_10m,wind_direction_10m"
        "&daily=weather_code,temperature_2m_max,temperature_2m_min"
        "&timezone=auto&forecast_days=4&wind_speed_unit=ms"
    ) % (WEATHER_URL, float(lat), float(lon))


def parse_weather(data, loc):
    """open-meteo JSON + 定位 dict -> 契约载荷。数据残缺时抛 ValueError。"""
    if not isinstance(data, dict):
        raise ValueError("open-meteo 返回格式异常")
    if data.get("error"):
        raise ValueError("open-meteo 错误: %s" % (data.get("reason") or "unknown"))

    cur = data.get("current")
    if not isinstance(cur, dict):
        raise ValueError("缺少 current 数据")

    temp = _round(cur.get("temperature_2m"))
    if temp is None:
        raise ValueError("缺少当前温度 temperature_2m")
    code = _to_code(cur.get("weather_code"))
    if code is None:
        raise ValueError("缺少当前天气代码 weather_code")
    desc, icon = wmo_info(code)

    feels = _round(cur.get("apparent_temperature"))
    if feels is None:
        feels = temp
    hum = _round(cur.get("relative_humidity_2m"))
    humidity = int(round(hum)) if hum is not None else None
    wind = _round(cur.get("wind_speed_10m"))
    if wind is None:
        wind = 0.0
    wind_dir = wind_dir_cn(cur.get("wind_direction_10m"))

    daily_raw = data.get("daily") or {}
    dates = daily_raw.get("time") or []
    codes = daily_raw.get("weather_code") or []
    tmaxs = daily_raw.get("temperature_2m_max") or []
    tmins = daily_raw.get("temperature_2m_min") or []

    daily = []
    for i, raw_date in enumerate(dates):
        try:
            d = date.fromisoformat(str(raw_date).strip()[:10])
            date_str = d.isoformat()           # 保证 YYYY-MM-DD 补零
            week = _WEEKDAYS[d.weekday()]
        except (TypeError, ValueError):
            continue
        d_code = _to_code(codes[i]) if i < len(codes) else None
        d_desc, d_icon = wmo_info(d_code)
        daily.append({
            "date": date_str,
            "week": week,
            "code": d_code,
            "desc": d_desc,
            "icon": d_icon,
            "tmax": _round(tmaxs[i]) if i < len(tmaxs) else None,
            "tmin": _round(tmins[i]) if i < len(tmins) else None,
        })
        if len(daily) >= 4:
            break
    if not daily:
        raise ValueError("缺少逐日预报数据")

    return {
        "ok": True,
        "city": loc.get("city") or FALLBACK_LOCATION["city"],
        "region": loc.get("region") or "",
        "temp": temp,
        "feels": feels,
        "code": code,
        "desc": desc,
        "icon": icon,
        "humidity": humidity,
        "wind": wind,
        "wind_dir": wind_dir,
        "updated": time.time(),
        "source": SOURCE,
        "daily": daily,
    }


# ---------------------------------------------------------------------------
# 定位
# ---------------------------------------------------------------------------
def _env_location():
    """环境变量覆盖：设置了 NEXUS_CITY_LAT/LON（或仅 NEXUS_CITY_NAME）则跳过网络定位。"""
    lat_s = (os.environ.get("NEXUS_CITY_LAT") or "").strip()
    lon_s = (os.environ.get("NEXUS_CITY_LON") or "").strip()
    name = (os.environ.get("NEXUS_CITY_NAME") or "").strip()
    if not lat_s and not lon_s and not name:
        return None
    if lat_s and lon_s:
        try:
            lat = float(lat_s)
            lon = float(lon_s)
        except ValueError:
            lat = lon = None
        if lat is not None and -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
            return {"city": name or FALLBACK_LOCATION["city"],
                    "region": name or "",
                    "lat": lat, "lon": lon}
        print("[weather] 环境变量 NEXUS_CITY_LAT/LON 非法，已忽略：%r, %r" % (lat_s, lon_s),
              file=sys.stderr, flush=True)
    if name:
        # 只给了城市名：使用北京坐标占位（跳过定位）
        return {"city": name, "region": name, "lat": FALLBACK_LOCATION["lat"],
                "lon": FALLBACK_LOCATION["lon"]}
    return None


def _http_get(url, timeout):
    """单次 GET：每次用独立 Session 且 trust_env=False，绕开系统代理（代理会拖慢/拦截这两个接口）。

    timeout 为总预算（秒），拆成显式的 (连接超时, 读超时)：连接最多 3s，读不超过预算。
    用完即 close()，不留悬挂连接；调用方均为 daemon 线程/请求线程，不会拖住进程退出。
    """
    timeout = float(timeout)
    connect_timeout = max(0.5, min(CONNECT_TIMEOUT, timeout))
    read_timeout = max(0.5, timeout)
    sess = requests.Session()
    try:
        sess.trust_env = False
        return sess.get(url, timeout=(connect_timeout, read_timeout),
                        headers={"User-Agent": USER_AGENT})
    finally:
        try:
            sess.close()
        except Exception:
            pass


def _fetch_location(timeout):
    resp = _http_get(LOC_URL, timeout)
    if resp.status_code != 200:
        raise RuntimeError("ip-api HTTP %d" % resp.status_code)
    data = resp.json()
    if not isinstance(data, dict) or data.get("status") != "success":
        raise RuntimeError("ip-api 返回异常: %r" % (data,))
    lat = float(data["lat"])
    lon = float(data["lon"])
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        raise RuntimeError("ip-api 坐标越界: %r,%r" % (lat, lon))
    city = (data.get("city") or "").strip() or FALLBACK_LOCATION["city"]
    region = (data.get("regionName") or "").strip()
    return {"city": city, "region": region, "lat": lat, "lon": lon}


def get_location(deadline=None):
    """返回 {'city','region','lat','lon'}。绝不抛异常：失败回退北京。"""
    global _loc_cache
    env = _env_location()
    if env is not None:
        return env
    with _loc_lock:
        if _loc_cache is not None:
            return dict(_loc_cache)
        timeout = LOC_TIMEOUT
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0.4:
                print("[weather] 定位超时(预算耗尽)，回退北京", file=sys.stderr, flush=True)
                return dict(FALLBACK_LOCATION)
            timeout = max(0.5, min(LOC_TIMEOUT, remaining))
        try:
            loc = _fetch_location(timeout)
            _loc_cache = dict(loc)
            return dict(loc)
        except Exception as e:
            print("[weather] 定位失败，回退北京: %r" % (e,), file=sys.stderr, flush=True)
            return dict(FALLBACK_LOCATION)


# ---------------------------------------------------------------------------
# 抓取 / 缓存 / 刷新
# ---------------------------------------------------------------------------
def _fetch_weather(deadline):
    """定位 + 拉 open-meteo + 解析。失败抛异常（由上层转成缓存/错误 JSON）。"""
    loc = get_location(deadline)
    remaining = deadline - time.monotonic()
    if remaining <= 0.3:
        raise TimeoutError("天气请求超出时间预算")
    timeout = max(0.5, min(WEATHER_TIMEOUT, remaining))
    url = build_weather_url(loc["lat"], loc["lon"])
    resp = _http_get(url, timeout)
    if resp.status_code != 200:
        raise RuntimeError("open-meteo HTTP %d" % resp.status_code)
    data = resp.json()
    return parse_weather(data, loc)


def refresh(deadline=None):
    """抓一次并更新缓存（调用方需持有 _fetch_lock 以避免并发重复抓取）。
    成功返回新载荷；失败打印到 stderr 并返回 None（旧缓存保持不动）。"""
    global _cache, _cache_ts, _last_attempt
    if deadline is None:
        deadline = time.monotonic() + TOTAL_BUDGET
    try:
        payload = _fetch_weather(deadline)
    except Exception as e:
        with _lock:
            _last_attempt = time.monotonic()
        print("[weather] 刷新失败: %r" % (e,), file=sys.stderr, flush=True)
        return None
    with _lock:
        _cache = payload
        _cache_ts = time.time()
        _last_attempt = time.monotonic()
    return payload


def _snapshot(obj):
    """返回可安全附加字段的副本（daily 列表也复制）。"""
    d = dict(obj)
    d["daily"] = [dict(x) for x in (obj.get("daily") or [])]
    return d


def _stale_snapshot():
    """有旧缓存 → 旧数据 + stale:true；否则 None。"""
    with _lock:
        cache = _cache
    if cache is None:
        return None
    d = _snapshot(cache)
    d["stale"] = True
    return d


def _error_payload():
    return {"ok": False, "error": "天气服务暂不可用，请稍后重试", "source": SOURCE}


def _bg_loop():
    """后台守护线程：每 REFRESH_INTERVAL 秒刷新一次缓存。异常一律吞掉并记日志。"""
    while True:
        try:
            time.sleep(REFRESH_INTERVAL)
        except Exception:
            pass
        try:
            got = _fetch_lock.acquire(timeout=TOTAL_BUDGET + 1.0)
            if not got:
                print("[weather] 后台刷新跳过：抓取锁被占用", file=sys.stderr, flush=True)
                continue
            try:
                refresh(time.monotonic() + TOTAL_BUDGET)
            finally:
                _fetch_lock.release()
        except Exception:
            print("[weather] 后台刷新异常:\n" + traceback.format_exc(),
                  file=sys.stderr, flush=True)


def _ensure_thread():
    """懒启动后台刷新线程（只在首次请求后调用，模块顶层不启线程）。"""
    global _thread
    t = _thread
    if t is not None and t.is_alive():
        return
    with _thread_lock:
        t = _thread
        if t is not None and t.is_alive():
            return
        t = threading.Thread(target=_bg_loop, name="weather-refresh", daemon=True)
        _thread = t
        t.start()


def get_payload():
    """取天气载荷（绝不抛异常；任何情况返回可直接 JSON 序列化的 dict）。"""
    _ensure_thread()

    with _lock:
        cache, ts = _cache, _cache_ts
    if cache is not None and (time.time() - ts) < CACHE_TTL:
        return _snapshot(cache)                       # 缓存命中

    wait_start = time.monotonic()
    got_lock = _fetch_lock.acquire(timeout=TOTAL_BUDGET + 1.0)
    if not got_lock:
        # 等锁超时：不排队了，旧缓存兜底
        d = _stale_snapshot()
        return d if d is not None else _error_payload()
    try:
        # 可能在我等锁期间，别的线程已经刷新完成（或尝试失败）
        with _lock:
            cache, ts, attempted = _cache, _cache_ts, _last_attempt
        if cache is not None and (time.time() - ts) < CACHE_TTL:
            return _snapshot(cache)
        if attempted > wait_start:
            d = _stale_snapshot()
            return d if d is not None else _error_payload()

        payload = refresh(time.monotonic() + TOTAL_BUDGET)
        if payload is not None:
            return _snapshot(payload)
        d = _stale_snapshot()
        return d if d is not None else _error_payload()
    finally:
        _fetch_lock.release()


# ---------------------------------------------------------------------------
# pc_ext 路由入口
# ---------------------------------------------------------------------------
def _send_json(h, obj):
    """优先复用 Handler._json；失败则退回 _send(200, ...)。写出异常不外抛。"""
    try:
        if hasattr(h, "_json"):
            h._json(obj)
        else:
            body = json.dumps(obj, ensure_ascii=False, allow_nan=False).encode("utf-8")
            h._send(200, body, "application/json; charset=utf-8")
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
        pass


def handle_get(h, path, qs):
    """pc_ext 入口：GET /api/weather。注意 qs 实际是 parse_qs 后的 dict（此处不使用）。"""
    if path != "/api/weather":
        return False
    try:
        payload = get_payload()
    except Exception:
        print("[weather] /api/weather 处理异常:\n" + traceback.format_exc(),
              file=sys.stderr, flush=True)
        payload = {"ok": False, "error": "天气服务内部错误", "source": SOURCE}
    try:
        _send_json(h, payload)
    except Exception:
        print("[weather] /api/weather 响应写出失败:\n" + traceback.format_exc(),
              file=sys.stderr, flush=True)
    return True


if __name__ == "__main__":
    # 手工自测：python weather_api.py  （直接打印一次实测载荷与耗时）
    _t0 = time.time()
    _p = get_payload()
    print("elapsed=%.2fs" % (time.time() - _t0))
    print(json.dumps(_p, ensure_ascii=False, indent=2))
    _t1 = time.time()
    _p2 = get_payload()
    print("second_call=%.4fs cached=%s" % (time.time() - _t1, _p2.get("ok")))
