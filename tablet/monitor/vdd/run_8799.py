# -*- coding: utf-8 -*-
"""独立测试用 HTTP 服务（8799）：复用 pc_agent.Handler + pc_ext，不碰 8765。"""
import os
import sys
from http.server import ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
MON = os.path.dirname(HERE)
sys.path.insert(0, MON)
os.chdir(MON)
import pc_agent  # noqa: E402

if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8799
    srv = ThreadingHTTPServer(("127.0.0.1", port), pc_agent.Handler)
    srv.daemon_threads = True
    print("[t8799] listening on %d pid=%d" % (port, os.getpid()), flush=True)
    srv.serve_forever()
