# -*- coding: utf-8 -*-
"""测试用本地假 OpenAI 兼容服务：返回确定性 tool_calls。"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import tool_planner_fixture as planner_fixture


class FakeLLMServer(object):

    def __init__(self):
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get('Content-Length') or 0)
                raw = self.rfile.read(length) if length else b'{}'
                try:
                    body = json.loads(raw.decode('utf-8'))
                except ValueError:
                    body = {}
                data = planner_fixture.openai_response_from_plan(
                    body.get('messages') or [], body.get('tools') or [])
                payload = json.dumps(data, ensure_ascii=False).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.thread = threading.Thread(
            target=self.httpd.serve_forever, daemon=True)

    @property
    def base_url(self):
        host, port = self.httpd.server_address[:2]
        return 'http://%s:%d/v1' % (host, port)

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        try:
            self.httpd.shutdown()
            self.httpd.server_close()
        except Exception:
            pass
