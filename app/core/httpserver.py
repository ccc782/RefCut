#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
本地媒体服务
============

为什么必须有这一层：

WebView2 / Electron 里的网页出于安全策略，**不能直接播 file:// 的视频**。
直接写 <video src="file:///D:/a.mp4"> 会静默失败——没画面、没声音、不报错。
这就是"导入成功但预览黑屏"的根因。

解法：在本机起一个只读的 HTTP 服务，把媒体文件用 http://127.0.0.1:端口/
暴露出去。网页加载 http 地址就正常了。

安全考虑：
  - 只监听 127.0.0.1，外网访问不到
  - 只允许访问登记过的文件（白名单），不能随便读磁盘
  - 支持 Range 请求（拖动进度条必需）
  - 随机端口，随机 token，防止别的网页乱访问
"""

from __future__ import annotations

import json
import mimetypes
import os
import re
import secrets
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

mimetypes.add_type("video/mp4", ".mp4")
mimetypes.add_type("video/quicktime", ".mov")
mimetypes.add_type("video/x-matroska", ".mkv")
mimetypes.add_type("video/webm", ".webm")
mimetypes.add_type("audio/wav", ".wav")
mimetypes.add_type("audio/mpeg", ".mp3")
mimetypes.add_type("audio/aac", ".m4a")
mimetypes.add_type("image/jpeg", ".jpg")
mimetypes.add_type("image/png", ".png")
mimetypes.add_type("image/webp", ".webp")


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class MediaServer:
    """只读媒体服务。"""

    def __init__(self):
        self.token = secrets.token_urlsafe(16)
        self.port = _free_port()
        self._files = {}            # 逻辑名 -> 绝对路径
        self._lock = threading.Lock()
        self._httpd = None
        self._thread = None

    # ------------------------------------------------------------ 登记文件

    def register(self, path):
        """把文件登记进来，返回可以给网页用的 URL。"""
        p = Path(path)
        if not p.exists():
            return ""
        key = p.name
        with self._lock:
            # 同名不同路径就加后缀，避免覆盖
            if key in self._files and Path(self._files[key]) != p.resolve():
                stem, ext = p.stem, p.suffix
                i = 2
                while f"{stem}_{i}{ext}" in self._files:
                    i += 1
                key = f"{stem}_{i}{ext}"
            self._files[key] = str(p.resolve())
        return self.url_for(key)

    def url_for(self, key):
        return (f"http://127.0.0.1:{self.port}/m/{quote(key)}"
                f"?t={self.token}")

    def url_for_path(self, path):
        """按路径找 URL，没登记就先登记。"""
        p = Path(path)
        with self._lock:
            for key, val in self._files.items():
                if Path(val) == p.resolve():
                    return self.url_for(key)
        return self.register(path)

    def _lookup(self, key):
        with self._lock:
            return self._files.get(unquote(key))

    # ------------------------------------------------------------ 启停

    def start(self):
        if self._httpd:
            return self.port
        server = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass          # 不刷屏

            def do_GET(self):
                server._serve(self, head_only=False)

            def do_HEAD(self):
                server._serve(self, head_only=True)

            def do_OPTIONS(self):
                self.send_response(204)
                self._cors()
                self.send_header("Content-Length", "0")
                self.end_headers()

            def _cors(self):
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Headers", "*")
                self.send_header("Access-Control-Expose-Headers",
                                 "Content-Length, Content-Range, Accept-Ranges")

        try:
            self._httpd = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        except OSError:
            self.port = _free_port()
            self._httpd = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)

        self._httpd.daemon_threads = True
        self._thread = threading.Thread(target=self._httpd.serve_forever,
                                        daemon=True)
        self._thread.start()
        return self.port

    def stop(self):
        if self._httpd:
            try:
                self._httpd.shutdown()
            except Exception:
                pass
            self._httpd = None

    # ------------------------------------------------------------ 处理请求

    def _serve(self, h, head_only=False):
        try:
            parsed = urlparse(h.path)
            if not parsed.path.startswith("/m/"):
                h.send_error(404)
                return

            # token 校验：防止别的网页猜到端口乱读
            qs = dict(
                (k, v[0]) for k, v in
                __import__("urllib.parse", fromlist=["parse"])
                .parse_qs(parsed.query).items())
            if qs.get("t") != self.token:
                h.send_error(403, "bad token")
                return

            key = parsed.path[3:]
            real = self._lookup(key)
            if not real or not Path(real).exists():
                h.send_error(404, "not found")
                return

            path = Path(real)
            size = path.stat().st_size
            ctype = mimetypes.guess_type(str(path))[0] or "application/octet-stream"

            # Range 请求（视频拖动必需）
            rng = h.headers.get("Range")
            start, end = 0, size - 1
            partial = False
            if rng:
                m = re.match(r"bytes=(\d*)-(\d*)", rng)
                if m:
                    if m.group(1):
                        start = int(m.group(1))
                    if m.group(2):
                        end = int(m.group(2))
                    end = min(end, size - 1)
                    if start > end:
                        h.send_response(416)
                        h.send_header("Content-Range", f"bytes */{size}")
                        h.end_headers()
                        return
                    partial = True

            length = end - start + 1
            h.send_response(206 if partial else 200)
            h._cors()
            h.send_header("Content-Type", ctype)
            h.send_header("Accept-Ranges", "bytes")
            h.send_header("Content-Length", str(length))
            h.send_header("Cache-Control", "no-cache")
            if partial:
                h.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            h.end_headers()

            if head_only:
                return

            with open(path, "rb") as f:
                f.seek(start)
                left = length
                while left > 0:
                    chunk = f.read(min(256 * 1024, left))
                    if not chunk:
                        break
                    h.wfile.write(chunk)
                    left -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            try:
                h.send_error(500)
            except Exception:
                pass


# 全局单例
_server = None


def get_server():
    global _server
    if _server is None:
        _server = MediaServer()
        _server.start()
    return _server


def url_for(path):
    return get_server().url_for_path(path)


def shutdown():
    global _server
    if _server:
        _server.stop()
        _server = None
