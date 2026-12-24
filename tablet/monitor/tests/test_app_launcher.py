# -*- coding: utf-8 -*-
"""吏部自测：tests/test_app_launcher.py

覆盖（不依赖 8765 服务）：
  1. 真实开始菜单扫描：数量 10..80、id 唯一/稳定、非噪声、字段只有 id/name/icon/source、
     不泄漏路径、扫描 < 3s。
  2. 合成开始菜单：噪声过滤（卸载/帮助/文档/示例/卸载器目标）、同名去重（用户菜单优先）、
     版本/架构后缀清洗、常用置顶 + 中文拼音序、上限 80、.appref-ms 保留、.url 排除。
  3. 图标：真实提取（≥70% 成功、64x64 RGBA PNG、写盘 + 内存缓存）、失败容错、
     内存缓存 LRU 上限、路径穿越/非法 id 全部拒绝。
  4. HTTP handler（FakeH）：/api/apps、/api/app/icon、POST /api/launch 的正常与异常分支：
     非法 JSON / 空 body / 缺 id / 超长 body → 400；未知/畸形 id → 404；多余字段被忽略；
     任何错误都不 500、不含 Traceback、不泄漏路径；未知路由返回 False。
  5. 启动接口：未知 id 404；os.startfile 异常走 explorer.exe(list) 兜底；全失败 → 400 不抛。

运行（monitor 目录下）： python tests/test_app_launcher.py -v
"""
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
MON = os.path.dirname(HERE)
if MON not in sys.path:
    sys.path.insert(0, MON)

import app_launcher as al  # noqa: E402

_TD = None
_OLD_ICON_DIR = None
_REAL_APPS = []


def setUpModule():
    global _TD, _OLD_ICON_DIR, _REAL_APPS
    _TD = tempfile.TemporaryDirectory(prefix="nexus_apps_test_")
    _OLD_ICON_DIR = al.ICON_DIR
    al.ICON_DIR = _TD.name
    al._icon_mem.clear()
    al._icon_fail.clear()
    al._icon_locks.clear()
    payload = al.get_apps_payload()
    _REAL_APPS = payload["apps"]


def tearDownModule():
    global _TOKEN
    al.ICON_DIR = _OLD_ICON_DIR
    al._icon_mem.clear()
    al._icon_fail.clear()
    try:
        _TD.cleanup()
    except Exception:
        pass


class FakeH(object):
    """模拟 BaseHTTPRequestHandler 的最小接口（h._send / h._json / 原生 send_header）。"""

    def __init__(self, body=b"", headers=None):
        self.headers = dict(headers or {})
        self.wfile = io.BytesIO()
        self.status = None
        self.ctype = None
        self.hdrs = {}

    def _send(self, code, body, ctype):
        self.status = code
        self.ctype = ctype
        self.hdrs["Content-Type"] = ctype
        self.hdrs["Content-Length"] = str(len(body))
        self.hdrs["Cache-Control"] = "no-store, max-age=0"
        self.wfile = io.BytesIO(body)
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def _json(self, obj):
        self._send(200, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def send_response(self, code):
        self.status = code

    def send_header(self, k, v):
        self.hdrs[k] = v

    def end_headers(self):
        pass

    @property
    def raw(self):
        return self.wfile.getvalue()

    @property
    def body(self):
        return json.loads(self.raw.decode("utf-8"))


def _mk(root, rel, data=b"fake lnk"):
    p = os.path.join(root, rel)
    d = os.path.dirname(p)
    if d and not os.path.isdir(d):
        os.makedirs(d)
    with open(p, "wb") as f:
        f.write(data)
    return p


# --------------------------------------------------------------------------- #
# 1. 扫描（真实开始菜单）
# --------------------------------------------------------------------------- #
class ScanRealTests(unittest.TestCase):
    def test_real_scan_quantity_and_uniqueness(self):
        t0 = time.time()
        recs = al._build_index(al._start_menu_roots())
        dt = time.time() - t0
        self.assertLess(dt, 3.0, "首次扫描应 <3s，实测 %.2fs" % dt)
        self.assertGreaterEqual(len(recs), 10, "应至少扫到 10 个常见软件")
        self.assertLessEqual(len(recs), al.MAX_APPS, "上限 80")
        ids = [r["id"] for r in recs]
        self.assertEqual(len(ids), len(set(ids)), "id 必须唯一")
        for aid in ids:
            self.assertRegex(aid, r"^[0-9a-f]{8}$")
        names = [r["name"] for r in recs]
        self.assertEqual(len(names), len(set(n.casefold() for n in names)), "名称去重后不应重复")

    def test_real_scan_contains_common_apps(self):
        names = {r["name"] for r in _REAL_APPS}
        # 本机实测存在；至少这些常见软件必须在清单里
        for must in ("微信", "QQ", "Steam", "WPS Office", "Microsoft Edge", "PotPlayer"):
            self.assertIn(must, names)
        self.assertGreaterEqual(len([n for n in names if n]), 10)

    def test_real_scan_noise_excluded(self):
        bad_words = ("卸载", "uninstall", "帮助", "help", "readme", "文档", "官网", "更新",
                     "updater", "recovery", "error reporter", "日志", "faq", "release notes")
        for r in _REAL_APPS:
            low = r["name"].casefold()
            for w in bad_words:
                self.assertNotIn(w, low, "噪声未过滤: %s (%s)" % (r["name"], w))
            self.assertFalse(r["name"].lower().endswith(".url"))

    def test_real_scan_only_lnk_under_start_menu(self):
        recs = al._build_index(al._start_menu_roots())
        roots = [os.path.normcase(os.path.abspath(x)) for x in al._start_menu_roots()]
        for r in recs:
            p = os.path.normcase(os.path.abspath(r["path"]))
            self.assertTrue(any(p.startswith(x + os.sep) for x in roots), "路径越界: %s" % p)
            self.assertTrue(p.endswith((".lnk", ".appref-ms")), "只收 .lnk/.appref-ms: %s" % p)
            self.assertTrue(os.path.isfile(r["path"]))

    def test_ids_stable_and_path_sensitive(self):
        a = [r["id"] for r in al._build_index(al._start_menu_roots())]
        b = [r["id"] for r in al._build_index(al._start_menu_roots())]
        self.assertEqual(a, b, "重复扫描 id 必须稳定")
        self.assertEqual(al._app_id(r"D:\X\微信.lnk"), al._app_id(r"D:\X\微信.lnk"))
        self.assertNotEqual(al._app_id(r"D:\X\A.lnk"), al._app_id(r"D:\X\B.lnk"))
        self.assertRegex(al._app_id(r"D:\X\A.lnk"), r"^[0-9a-f]{8}$")

    def test_public_payload_shape_and_no_path_leak(self):
        payload = al.get_apps_payload()
        self.assertTrue(payload["ok"])
        self.assertIsInstance(payload["ts"], float)
        self.assertGreater(payload["ts"], 1.7e9)
        apps = payload["apps"]
        self.assertEqual(len(apps), len(_REAL_APPS))
        for a in apps:
            self.assertEqual(set(a.keys()), {"id", "name", "icon", "source"}, a)
            self.assertEqual(a["icon"], "/api/app/icon?id=" + a["id"])
            self.assertEqual(a["source"], "lnk")
            self.assertTrue(a["name"])
            self.assertNotRegex(json.dumps(a, ensure_ascii=False), r"[A-Za-z]:\\\\|Start Menu|\.lnk")
        self.assertNotIn("Start Menu", json.dumps(payload, ensure_ascii=False))

    def test_common_first_then_pinyin_order(self):
        names = [a["name"] for a in _REAL_APPS]
        # 常用名单置顶：微信、企业微信、QQ 应在最前几个
        self.assertLess(names.index("微信"), 5)
        self.assertLess(names.index("Steam"), 15)
        # 系统/管理工具排最后：普通软件（如 豆包/迅雷）应排在 Administrative Tools 之前
        if "Task Scheduler" in names and "豆包" in names:
            self.assertLess(names.index("豆包"), names.index("Task Scheduler"))

    def test_expired_cache_returns_stale_and_refreshes_in_background(self):
        with al._lock:
            old_ts = al._state["ts"]
            al._state["ts"] = time.time() - al.CACHE_TTL - 5
        try:
            t0 = time.time()
            payload = al.get_apps_payload()
            self.assertLess(time.time() - t0, 1.0, "过期后应立即返回旧数据")
            self.assertTrue(payload["ok"])
            self.assertEqual(len(payload["apps"]), len(_REAL_APPS))
            deadline = time.time() + 6.0
            while time.time() < deadline:
                with al._lock:
                    if not al._state["refreshing"] and al._state["ts"] > old_ts:
                        break
                time.sleep(0.05)
            with al._lock:
                self.assertFalse(al._state["refreshing"], "后台刷新应已结束")
                self.assertGreater(al._state["ts"], old_ts, "后台刷新应更新时间戳")
        finally:
            if al._state["ts"] <= old_ts:
                with al._lock:
                    al._state["ts"] = old_ts

    def test_concurrent_first_access(self):
        saved = {k: al._state[k] for k in ("scanned", "ts", "apps", "by_id", "error")}
        try:
            with al._lock:
                al._state["scanned"] = False
                al._state["ts"] = 0.0
                al._state["apps"] = []
                al._state["by_id"] = {}
            results, errors = [], []

            def worker():
                try:
                    results.append(al.get_apps_payload())
                except Exception as e:  # pragma: no cover
                    errors.append(e)

            ths = [threading.Thread(target=worker) for _ in range(6)]
            for t in ths:
                t.start()
            for t in ths:
                t.join(15)
            self.assertFalse(errors, errors)
            self.assertEqual(len(results), 6)
            for r in results:
                self.assertTrue(r["ok"])
                self.assertEqual(len(r["apps"]), saved["apps"].__len__())
        finally:
            with al._lock:
                for k, v in saved.items():
                    al._state[k] = v


# --------------------------------------------------------------------------- #
# 2. 扫描（合成目录）
# --------------------------------------------------------------------------- #
class ScanSyntheticTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="nexus_apps_syn_")
        self.user = os.path.join(self.tmp.name, "user", "Programs")
        self.common = os.path.join(self.tmp.name, "common", "Programs")
        os.makedirs(self.user)
        os.makedirs(self.common)

    def tearDown(self):
        self.tmp.cleanup()

    def test_clean_name(self):
        c = al._clean_name
        self.assertEqual(c("PotPlayer 64 bit"), "PotPlayer")
        self.assertEqual(c("Windows PowerShell 5.1 (x86)"), "Windows PowerShell")
        self.assertEqual(c("QQ - 快捷方式"), "QQ")
        self.assertEqual(c("Steam - Shortcut"), "Steam")
        self.assertEqual(c("Adobe Photoshop 2020"), "Adobe Photoshop 2020")
        self.assertEqual(c("Todo (1)"), "Todo")
        self.assertEqual(c("Tool v2.3.4"), "Tool")
        self.assertEqual(c("ODBC Data Sources (32-bit)"), "ODBC Data Sources")
        self.assertEqual(c("MuMu模拟器12"), "MuMu模拟器12")
        self.assertEqual(c("  "), "")

    def test_noise_samples(self):
        noise = ["卸载微信", "卸载 米哈游启动器", "Uninstall Node.js", "WinRAR 中文帮助",
                 "Inno Setup Documentation", "Inno Setup FAQ", "EA Updater", "EA app 更新程序",
                 "EA Error Reporter", "App Recovery", "Git Release Notes", "最新版本里有哪些新功能",
                 "火绒日志", "配置工具", "PlayMemories Home 设置初始化工具".replace("设置初始化工具", "帮助"),
                 "Run", "Administrative Tools", "System Tools", "Accessibility", "Windows PowerShell",
                 "Install Additional Tools for Node.js", "Inno Setup Example Scripts"]
        for n in noise:
            self.assertTrue(al._is_noise(n, os.path.join(self.user, n + ".lnk")), "应过滤: " + n)
        good = ["微信", "企业微信", "QQ", "Steam", "WPS Office", "Everything", "火绒安全软件",
                "Microsoft Edge", "设置", "WinRAR", "Clash Verge", "NVIDIA App", "Git Bash",
                "Character Map", "Quick Assist", "Steps Recorder", "夸克网盘", "豆包",
                "MuMu模拟器12", "崩坏：星穹铁道", "一梦江湖-MuMu安卓设备", "PowerShell 7"]
        for n in good:
            self.assertFalse(al._is_noise(n, os.path.join(self.user, n + ".lnk")), "误杀: " + n)

    def test_filter_dedupe_prefer_user(self):
        up = _mk(self.user, "微信.lnk")
        _mk(self.user, "卸载微信.lnk")
        _mk(self.user, "Steam.lnk")
        _mk(self.common, "Steam.lnk")
        _mk(self.common, "微信.lnk")
        _mk(self.common, "微信 帮助.lnk")
        _mk(self.common, "工具 1.2.3.lnk")
        _mk(self.common, "Some App (x86).lnk")
        _mk(self.common, "Some App (x64).lnk")
        _mk(self.common, "ClickOnce App.appref-ms")
        _mk(self.common, "Wallpaper.url")
        _mk(self.common, "ReadMe.url")
        _mk(self.common, "Gone.lnk", b"junk C:\\Program Files\\Gone\\uninstall.exe junk")
        _mk(self.common, "Gone2.lnk", b"\xff\xfe" + "C:\\Gone\\uninstall.exe".encode("utf-16-le"))
        _mk(self.common, "Startup\\Boot.lnk")
        recs = al._build_index([self.user, self.common])
        names = [r["name"] for r in recs]
        self.assertEqual(sorted(names), sorted(["微信", "Steam", "工具", "Some App", "ClickOnce App"]))
        by = {r["name"]: r for r in recs}
        self.assertEqual(os.path.normcase(by["微信"]["path"]), os.path.normcase(up),
                         "同名应保留用户菜单")
        self.assertEqual(os.path.normcase(by["Steam"]["path"]),
                         os.path.normcase(os.path.join(self.user, "Steam.lnk")))
        self.assertEqual(by["ClickOnce App"]["src"], "appref-ms")

    def test_cap_80(self):
        for i in range(120):
            _mk(self.common, "ZzApp%03d.lnk" % i)
        _mk(self.user, "微信.lnk")
        _mk(self.common, "Steam.lnk")
        recs = al._build_index([self.user, self.common])
        self.assertEqual(len(recs), 80, "应截断到 80")
        names = [r["name"] for r in recs]
        self.assertEqual(names[0], "微信")
        self.assertEqual(names[1], "Steam")
        self.assertEqual(len({r["id"] for r in recs}), 80)

    def test_ordering_common_first_admin_last(self):
        for i in range(10):
            _mk(self.common, "ZzApp%03d.lnk" % i)
        _mk(self.user, "微信.lnk")
        _mk(self.common, "Steam.lnk")
        _mk(self.user, "Administrative Tools\\Registry Editor.lnk")
        _mk(self.user, "System Tools\\Command Prompt.lnk")
        _mk(self.user, "Accessibility\\Magnify.lnk")
        recs = al._build_index([self.user, self.common])
        names = [r["name"] for r in recs]
        self.assertEqual(names[:2], ["微信", "Steam"], "常用名单置顶")
        # 管理/辅助工具降权：排在普通软件之后
        self.assertLess(names.index("ZzApp000"), names.index("Command Prompt"))
        self.assertLess(names.index("ZzApp000"), names.index("Magnify"))
        self.assertLess(names.index("ZzApp000"), names.index("Registry Editor"))
        self.assertEqual(names[-1], "Registry Editor")   # 同 tier 内按拼音序 "registry*" 在 "magnify" 后？仅验证在普通软件后

    def test_tier_and_rank_helpers(self):
        self.assertEqual(al._tier(r"C:\X\Administrative Tools\Event Viewer.lnk"), 1)
        self.assertEqual(al._tier(r"C:\X\Accessibility\Magnify.lnk"), 1)
        self.assertEqual(al._tier(r"C:\X\Steam\Steam.lnk"), 0)
        self.assertLess(al._common_rank("微信"), al._common_rank("QQ"))
        self.assertLess(al._common_rank("QQ"), al._common_rank("Steam"))
        self.assertLess(al._common_rank("Steam"), al._common_rank("WPS Office"))
        self.assertLess(al._common_rank("WPS Office"), al._common_rank("ZzApp000"))
        self.assertLessEqual(al._common_rank("ZzApp000"), 10 ** 6)
        self.assertEqual(al._common_rank("一元店"), 10 ** 6)

    def test_empty_or_missing_roots(self):
        self.assertEqual(al._build_index([]), [])
        self.assertEqual(al._build_index([os.path.join(self.tmp.name, "nope")]), [])
        self.assertEqual(al._dedup_key("  A   B "), "a b")


# --------------------------------------------------------------------------- #
# 3. 图标
# --------------------------------------------------------------------------- #
class IconTests(unittest.TestCase):
    def test_icons_extract_majority(self):
        ok = 0
        fail = []
        slow = []
        for a in _REAL_APPS:
            t0 = time.time()
            b = al.get_icon_bytes(a["id"])
            dt = (time.time() - t0) * 1000
            if dt > 800:
                slow.append((a["name"], round(dt)))
            if b is None:
                fail.append(a["name"])
                continue
            ok += 1
            self.assertEqual(b[:8], b"\x89PNG\r\n\x1a\n", "应为 PNG: " + a["name"])
            try:
                from PIL import Image
                im = Image.open(io.BytesIO(b))
                im.load()
                self.assertEqual(im.size, (64, 64), "图标应为 64x64: " + a["name"])
                self.assertEqual(im.mode, "RGBA")
            except AssertionError:
                raise
            except Exception as e:
                self.fail("PNG 解码失败 %s: %r" % (a["name"], e))
            fp = os.path.join(al.ICON_DIR, a["id"] + ".png")
            self.assertTrue(os.path.isfile(fp), "应写盘缓存: " + fp)
            with open(fp, "rb") as f:
                self.assertEqual(f.read(), b)
        print("\n[icon] ok=%d fail=%d %s slow(>800ms)=%s" % (ok, len(fail), fail[:8], slow[:8]))
        self.assertGreaterEqual(ok, int(len(_REAL_APPS) * 0.7), "图标成功率应 ≥70%%: fail=%s" % fail)

    def test_icon_failure_is_graceful(self):
        self.assertIsNone(al._extract_image(os.path.join(al.ICON_DIR, "no_such_file.lnk")))
        self.assertIsNone(al._make_icon(os.path.join(al.ICON_DIR, "no_such_file.lnk"), "deadbeef"))
        self.assertIsNone(al.get_icon_bytes("aaaaaaaa"))
        self.assertIsNone(al.get_icon_bytes("00000000"))

    def test_icon_id_validation_blocks_traversal(self):
        bad = ["../../pc_agent.py", "..\\..\\pc_agent.py", "..%2f..%2fpc_agent.py",
               "/etc/passwd", "C:\\Windows\\win.ini", "6489f044/../pc_agent",
               "6489f044\x00", "6489F044", "6489f04", "6489f0444", "zzzzzzzz", "        ",
               "6489f044\n", "../6489f044", "", None, 12345678, ["6489f044"], {"id": "6489f044"}]
        for b in bad:
            self.assertIsNone(al.get_icon_bytes(b), "非法 id 应拒绝: %r" % (b,))
        # icon 目录只应包含 8hex.png 和临时文件
        for fn in os.listdir(al.ICON_DIR):
            self.assertRegex(fn, r"^[0-9a-f]{8}\.png$|^\.", "缓存目录出现可疑文件: " + fn)

    def test_icon_memory_cache_lru_bound(self):
        ids = [a["id"] for a in _REAL_APPS[:10]]
        old = al.MAX_ICON_MEM
        al.MAX_ICON_MEM = 5
        try:
            with al._lock:
                al._icon_mem.clear()
            for aid in ids:
                b = al.get_icon_bytes(aid)
                self.assertIsNotNone(b, "磁盘缓存应命中: " + aid)
                self.assertLessEqual(len(al._icon_mem), 5, "内存缓存不得超过上限")
            self.assertEqual(len(al._icon_mem), 5)
            self.assertEqual(list(al._icon_mem.keys()), ids[-5:], "应淘汰最久未用")
            # 命中会刷新 LRU：访问最旧的一项后再插入，应淘汰别的
            al.get_icon_bytes(ids[-5])
            self.assertEqual(list(al._icon_mem.keys())[0], ids[-4])
        finally:
            al.MAX_ICON_MEM = old
        with al._lock:
            al._icon_mem.clear()

    def test_default_mem_cap_is_sane(self):
        self.assertGreaterEqual(al.MAX_ICON_MEM, 80)
        self.assertLessEqual(al.MAX_ICON_MEM, 120)


# --------------------------------------------------------------------------- #
# 4. HTTP handlers
# --------------------------------------------------------------------------- #
class HttpTests(unittest.TestCase):
    def _first_id(self):
        self.assertTrue(_REAL_APPS)
        return _REAL_APPS[0]["id"]

    def test_get_apps(self):
        h = FakeH()
        self.assertTrue(al.handle_get(h, "/api/apps", {}))
        self.assertEqual(h.status, 200)
        self.assertIn("application/json", h.ctype)
        self.assertIn("no-store", h.hdrs.get("Cache-Control", ""))
        body = h.body
        self.assertTrue(body["ok"])
        self.assertIsInstance(body["ts"], float)
        self.assertGreaterEqual(len(body["apps"]), 10)
        self.assertLessEqual(len(body["apps"]), 80)
        self.assertEqual(len({a["id"] for a in body["apps"]}), len(body["apps"]))
        for a in body["apps"]:
            self.assertEqual(set(a.keys()), {"id", "name", "icon", "source"})
            self.assertEqual(a["icon"], "/api/app/icon?id=" + a["id"])
        self.assertNotIn("Traceback", h.raw.decode("utf-8", "replace"))
        self.assertNotIn("Start Menu", h.raw.decode("utf-8", "replace"))

    def test_get_icon_ok(self):
        aid = self._first_id()
        h = FakeH()
        self.assertTrue(al.handle_get(h, "/api/app/icon", {"id": [aid]}))
        self.assertEqual(h.status, 200)
        self.assertEqual(h.hdrs.get("Content-Type"), "image/png")
        self.assertEqual(h.raw[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(h.hdrs.get("Content-Length"), str(len(h.raw)))
        self.assertIn("max-age=", h.hdrs.get("Cache-Control", ""))
        self.assertGreater(len(h.raw), 100)

    def test_get_icon_traversal_and_unknown_404(self):
        for q in ("../../pc_agent.py", "..\\..\\pc_agent.py", "..%2f..%2fpc_agent.py",
                  "/etc/passwd", "aaaaaaaa", "zzzzzzzz", "", "6489F044"):
            h = FakeH()
            self.assertTrue(al.handle_get(h, "/api/app/icon", {"id": [q]}))
            self.assertEqual(h.status, 404, "应 404: %r" % q)
            self.assertIn("application/json", h.ctype)
            self.assertFalse(h.body["ok"])
            self.assertNotIn(b"import ", h.raw, "不得回显文件内容")
            self.assertNotIn(b"Traceback", h.raw)
        h = FakeH()
        self.assertTrue(al.handle_get(h, "/api/app/icon", {}))
        self.assertEqual(h.status, 404)

    def test_unknown_routes_return_false(self):
        h = FakeH()
        self.assertFalse(al.handle_get(h, "/api/weather", {}))
        self.assertFalse(al.handle_get(h, "/api/stats", {}))
        self.assertFalse(al.handle_get(h, "/screen.mjpg", {}))
        self.assertFalse(al.handle_post(h, "/api/input", {}, b"{}"))
        self.assertFalse(al.handle_post(h, "/api/screen/start", {}, b""))

    def test_post_launch_bad_requests_400(self):
        cases = [
            (b"", {}),                                   # 空 body
            (b"{not json", {}),                          # 非法 JSON
            (b"\xff\xfe\x00", {}),                       # 非 UTF-8
            (b"[1,2,3]", {}),                            # 非对象
            (b'"abc"', {}),                              # 非对象
            (b"null", {}),                               # 非对象
            (b"{}", {}),                                 # 缺 id
            (b'{"id":null}', {}),
            (b'{"id":""}', {}),
            (b'{"id":"   "}', {}),
            (b'{"id":12345678}', {}),
            (b'{"id":["6489f044"]}', {}),
            ('{"name":"微信"}'.encode("utf-8"), {}),
            (b'{"id":"6489f044"}', {"Content-Length": "999999"}),   # 超长声明
            (b"x" * 262145, {}),                         # 超长 body
        ]
        for body, headers in cases:
            h = FakeH(headers=headers)
            self.assertTrue(al.handle_post(h, "/api/launch", {}, body), "应已处理")
            self.assertEqual(h.status, 400, "应 400: %r" % (body[:40],))
            self.assertIn("application/json", h.ctype)
            b = h.body
            self.assertFalse(b["ok"])
            self.assertTrue(b.get("error"))
            self.assertNotIn(b"Traceback", h.raw)
            self.assertNotIn(b"C:\\", h.raw)
            self.assertNotIn(b"D:\\", h.raw)

    def test_post_launch_unknown_or_malformed_id_404(self):
        # 格式非法（不是 8 位小写 hex）：handler 直接 404，绝不进入 launch_app
        for idval in ("../../pc_agent.py", "6489f044/../x", "6489F044", "zzzzzzzz",
                      "a" * 200, "6489f044; calc", "6489f044\nx", "6489f04", "6489f0444"):
            body = json.dumps({"id": idval}).encode("utf-8")
            h = FakeH()
            with mock.patch.object(al, "launch_app") as m:
                self.assertTrue(al.handle_post(h, "/api/launch", {}, body))
                m.assert_not_called()
            self.assertEqual(h.status, 404, "应 404: %r" % idval)
            self.assertFalse(h.body["ok"])
            self.assertNotIn(b"Traceback", h.raw)
        # 格式合法但不在白名单：交 launch_app 查表 -> 404（不触碰文件系统）
        for idval in ("00000000", "deadbeef"):
            body = json.dumps({"id": idval}).encode("utf-8")
            h = FakeH()
            t0 = time.time()
            self.assertTrue(al.handle_post(h, "/api/launch", {}, body))
            self.assertLess(time.time() - t0, 0.5)
            self.assertEqual(h.status, 404, "应 404: %r" % idval)
            self.assertFalse(h.body["ok"])
            self.assertNotIn(b"Traceback", h.raw)
        # 带空白但裁剪后合法：裁剪后按白名单查表（未知则 404）
        h = FakeH()
        with mock.patch.object(al, "launch_app", return_value=(404, {"ok": False, "error": "未知的软件"})) as m:
            self.assertTrue(al.handle_post(h, "/api/launch", {}, b'{"id":" 6489f044 "}'))
            m.assert_called_once_with("6489f044")
        self.assertEqual(h.status, 404)

    def test_post_launch_extra_fields_ignored(self):
        aid = self._first_id()
        body = json.dumps({"id": aid, "path": "C:\\Windows\\System32\\calc.exe",
                           "cmd": "calc", "args": ["/c", "whoami"], "name": "x"}).encode("utf-8")
        h = FakeH()
        with mock.patch.object(al, "launch_app", return_value=(200, {"ok": True, "name": "微信"})) as m:
            self.assertTrue(al.handle_post(h, "/api/launch", {}, body))
            m.assert_called_once_with(aid)
        self.assertEqual(h.status, 200)
        self.assertEqual(h.body, {"ok": True, "name": "微信"})

    def test_post_launch_handler_never_500_on_exception(self):
        aid = self._first_id()
        h = FakeH()
        with mock.patch.object(al, "launch_app", side_effect=RuntimeError("boom C:\\secret\\path")):
            self.assertTrue(al.handle_post(h, "/api/launch", {}, json.dumps({"id": aid}).encode()))
        self.assertEqual(h.status, 400)
        self.assertFalse(h.body["ok"])
        self.assertNotIn("boom", h.raw.decode("utf-8", "replace"))
        self.assertNotIn("secret", h.raw.decode("utf-8", "replace"))
        self.assertNotIn(b"Traceback", h.raw)


# --------------------------------------------------------------------------- #
# 5. 启动逻辑（不真正拉起进程）
# --------------------------------------------------------------------------- #
class LaunchTests(unittest.TestCase):
    def setUp(self):
        # 固化清单状态，避免受其他用例影响
        self.apps = _REAL_APPS
        self.assertTrue(self.apps)
        self.aid = self.apps[0]["id"]
        self.path = al._state["by_id"][self.aid]["path"]

    def test_unknown_id_404(self):
        for bad in ("00000000", "deadbeef", "../../pc_agent.py", "", None, "6489f044 "):
            code, payload = al.launch_app(bad)
            self.assertEqual(code, 404, "未知 id 应 404: %r" % (bad,))
            self.assertFalse(payload["ok"])
            self.assertNotIn("Traceback", json.dumps(payload))

    def test_in_start_menu_guard(self):
        self.assertTrue(al._in_start_menu(self.path))
        self.assertFalse(al._in_start_menu(r"C:\Windows\System32\calc.exe"))
        self.assertFalse(al._in_start_menu(os.path.join(os.path.dirname(self.path), "..", "..", "x.lnk")))
        self.assertFalse(al._in_start_menu(os.path.join(al.BASE_DIR, "pc_agent.py")))
        self.assertFalse(al._in_start_menu(os.path.join(al.BASE_DIR, "fake.lnk")))

    def test_launch_success_uses_startfile(self):
        with mock.patch("os.startfile") as sf:
            code, payload = al.launch_app(self.aid)
            sf.assert_called_once_with(self.path)
        self.assertEqual(code, 200)
        self.assertEqual(payload, {"ok": True, "name": self.apps[0]["name"]})

    def test_launch_fallback_explorer_list_form(self):
        with mock.patch("os.startfile", side_effect=OSError("no assoc")), \
             mock.patch.object(al.subprocess, "Popen") as pop:
            code, payload = al.launch_app(self.aid)
            pop.assert_called_once_with(["explorer.exe", self.path])
        self.assertEqual(code, 200)
        self.assertTrue(payload["ok"])

    def test_launch_failure_returns_400_no_leak(self):
        aid = self.apps[1]["id"] if len(self.apps) > 1 else self.aid
        with mock.patch("os.startfile", side_effect=OSError("C:\\secret\\app.exe failed")), \
             mock.patch.object(al.subprocess, "Popen", side_effect=OSError("C:\\secret\\app.exe failed")):
            code, payload = al.launch_app(aid)
        self.assertEqual(code, 400)
        self.assertEqual(payload, {"ok": False, "error": "启动失败"})
        self.assertNotIn("secret", json.dumps(payload, ensure_ascii=False))

    def test_launch_rejected_if_lookup_path_tampered(self):
        fake_id = "beefcafe"
        rec = {"id": fake_id, "name": "X", "path": r"C:\Windows\System32\calc.exe", "source": "lnk"}
        with al._lock:
            al._state["by_id"][fake_id] = rec
        try:
            with mock.patch("os.startfile") as sf:
                code, payload = al.launch_app(fake_id)
                sf.assert_not_called()
            self.assertEqual(code, 404)
            self.assertFalse(payload["ok"])
        finally:
            with al._lock:
                al._state["by_id"].pop(fake_id, None)


# --------------------------------------------------------------------------- #
# 6. 联调实测（--live：真实服务 127.0.0.1:8765；NEXUS_LIVE_LAUNCH=1 才真启动进程）
# --------------------------------------------------------------------------- #
_LIVE = "--live" in sys.argv
_LIVE_LAUNCH = os.environ.get("NEXUS_LIVE_LAUNCH") == "1"
BASE_URL = os.environ.get("NEXUS_BASE_URL", "http://127.0.0.1:8765")


def _http(path, data=None, method=None, headers=None, timeout=15):
    import urllib.error
    import urllib.request
    req = urllib.request.Request(BASE_URL + path, data=data, method=method, headers=headers or {})
    try:
        r = urllib.request.urlopen(req, timeout=timeout)
        return r.status, dict(r.headers.items()), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers.items()), e.read()


@unittest.skipUnless(_LIVE, "联调用例：python tests/test_app_launcher.py --live")
class LiveTests(unittest.TestCase):
    def test_live_apps(self):
        t0 = time.time()
        st, hd, raw = _http("/api/apps")
        dt = time.time() - t0
        self.assertEqual(st, 200)
        self.assertIn("application/json", hd.get("Content-Type", ""))
        self.assertIn("no-store", hd.get("Cache-Control", ""))
        self.assertLess(dt, 5.0, "请求不得超 5s")
        d = json.loads(raw.decode("utf-8"))
        self.assertTrue(d["ok"])
        apps = d["apps"]
        print("\n[live] /api/apps %.0fms count=%d first=%s" % (
            dt * 1000, len(apps), [a["name"] for a in apps[:8]]))
        self.assertGreaterEqual(len(apps), 10)
        self.assertLessEqual(len(apps), 80)
        self.assertEqual(len({a["id"] for a in apps}), len(apps))
        for a in apps:
            self.assertEqual(set(a.keys()), {"id", "name", "icon", "source"})
            self.assertEqual(a["icon"], "/api/app/icon?id=" + a["id"])
        txt = raw.decode("utf-8")
        self.assertNotIn("Start Menu", txt)
        self.assertNotIn(".lnk", txt)
        # 二次请求走缓存，应很快
        t0 = time.time()
        st2, _, raw2 = _http("/api/apps")
        self.assertEqual(st2, 200)
        self.assertLess(time.time() - t0, 1.0)
        self.assertEqual(len(json.loads(raw2)["apps"]), len(apps))

    def test_live_icons(self):
        _, _, raw = _http("/api/apps")
        apps = json.loads(raw)["apps"]
        ok = 0
        bad = []
        lat = []
        for a in apps:
            t0 = time.time()
            st, hd, b = _http(a["icon"], timeout=20)
            ms = (time.time() - t0) * 1000
            lat.append((ms, a["name"]))
            if st == 200 and hd.get("Content-Type") == "image/png" and b[:8] == b"\x89PNG\r\n\x1a\n":
                ok += 1
                # IHDR: 宽高在 16..24 字节（大端）
                w = int.from_bytes(b[16:20], "big")
                hgt = int.from_bytes(b[20:24], "big")
                if (w, hgt) != (64, 64):
                    bad.append((a["name"], "size %dx%d" % (w, hgt)))
            else:
                bad.append((a["name"], st, hd.get("Content-Type")))
        lat.sort()
        print("\n[live] icons ok=%d/%d bad=%s latency p50=%.0fms max=%.0fms (%s)" % (
            ok, len(apps), bad[:5], lat[len(lat) // 2][0], lat[-1][0], lat[-1][1]))
        self.assertGreaterEqual(ok, int(len(apps) * 0.7), "图标成功率应 ≥70%%: %s" % bad[:8])
        self.assertFalse(bad, bad[:8])

    def test_live_icon_errors(self):
        for q in ("../../pc_agent.py", "..%2f..%2fpc_agent.py", "/etc/passwd", "6489F044",
                  "zzzzzzzz", "00000000", "aaaaaaaa"):
            st, hd, b = _http("/api/app/icon?id=" + q)
            self.assertEqual(st, 404, q)
            self.assertIn("application/json", hd.get("Content-Type", ""))
            self.assertNotIn(b"import ", b)
            self.assertNotIn(b"Traceback", b)
            self.assertFalse(json.loads(b)["ok"])
        st, _, b = _http("/api/app/icon")
        self.assertEqual(st, 404)
        self.assertFalse(json.loads(b)["ok"])

    def test_live_launch_errors(self):
        bad400 = [b"", b"{bad", b"[]", b"{}", b'{"id":""}', b'{"id":123}', b"x" * 300000]
        for body in bad400:
            st, hd, b = _http("/api/launch", data=body, method="POST")
            self.assertEqual(st, 400, "应 400: %r" % body[:20])
            self.assertIn("application/json", hd.get("Content-Type", ""))
            self.assertFalse(json.loads(b)["ok"])
            self.assertNotIn(b"Traceback", b)
        bad404 = [b'{"id":"00000000"}', b'{"id":"deadbeef"}', b'{"id":"../../pc_agent.py"}',
                  b'{"id":"6489F044"}', b'{"id":"6489f044/../x"}',
                  b'{"id":"00000000","path":"C:\\\\Windows\\\\System32\\\\calc.exe","cmd":"calc"}']
        for body in bad404:
            st, hd, b = _http("/api/launch", data=body, method="POST")
            self.assertEqual(st, 404, "应 404: %r" % body[:40])
            d = json.loads(b)
            self.assertFalse(d["ok"])
            self.assertTrue(d.get("error"))
            self.assertNotIn(b"Traceback", b)
            self.assertNotIn(b"calc.exe", b)

    @unittest.skipUnless(_LIVE_LAUNCH, "NEXUS_LIVE_LAUNCH=1 才真实启动进程")
    def test_live_launch_real(self):
        import psutil
        _, _, raw = _http("/api/apps")
        apps = json.loads(raw)["apps"]
        by_name = {a["name"]: a for a in apps}
        # 本机可用的无害软件候选（按优先级）
        cands = ["Task Manager", "Character Map", "Notepad", "记事本", "Calculator", "计算器",
                 "Snipping Tool", "截图工具"]
        recs = {r["name"]: r for r in al._build_index(al._start_menu_roots())}
        launched = []
        for name in cands:
            if name not in by_name or name not in recs or len(launched) >= 2:
                continue
            target, _a, _i, _x = al._read_shortcut(recs[name]["path"])
            exe = os.path.basename(target).casefold() if target else ""
            if not exe:
                continue
            if any((p.info.get("name") or "").casefold() == exe for p in psutil.process_iter(["name"])):
                print("[live] skip %s: 已在运行" % name)
                continue
            before = {p.pid for p in psutil.process_iter(["pid"])}
            st, _, b = _http("/api/launch", data=json.dumps({"id": by_name[name]["id"]}).encode(),
                             method="POST")
            self.assertEqual(st, 200, b)
            d = json.loads(b)
            self.assertEqual(d, {"ok": True, "name": name})
            deadline = time.time() + 10
            hit = []
            while time.time() < deadline:
                for p in psutil.process_iter(["pid", "name"]):
                    try:
                        if p.pid not in before and (p.info.get("name") or "").casefold() == exe:
                            hit.append(p)
                    except Exception:
                        pass
                if hit:
                    break
                time.sleep(0.2)
            print("[live] launch %s -> %s exe=%s pids=%s (%.1fs)" % (
                name, d, exe, [p.pid for p in hit], 10 - (deadline - time.time())))
            self.assertTrue(hit, "未观察到新进程 %s" % exe)
            launched.append((name, hit))
        self.assertGreaterEqual(len(launched), 1, "至少应真实启动 1 个无害软件")
        # 清理本次启动的测试进程（只结束新出现的 pid）
        for name, procs in launched:
            for p in procs:
                try:
                    if p.is_running():
                        p.terminate()
                except Exception:
                    pass
        time.sleep(0.5)
        for name, procs in launched:
            for p in procs:
                try:
                    if p.is_running():
                        p.kill()
                except Exception:
                    pass
            print("[live] cleaned test process: %s %s" % (name, [p.pid for p in procs]))


if __name__ == "__main__":
    _argv = [a for a in sys.argv if a != "--live"]
    unittest.main(argv=_argv, verbosity=2)
