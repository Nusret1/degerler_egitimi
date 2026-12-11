"""Local HTTP/1.1 static server with HTTP 206 Range support for 360° MP4 streaming."""

import argparse
import contextlib
import datetime
import email.utils
import errno
import os
import re
import socket
import sys
import threading
import urllib.parse
import webbrowser
from functools import partial
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))

MIME_OVERRIDES = {
    ".html": "text/html; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".wasm": "application/wasm",
}

SHELL_EXTENSIONS = {".html", ".htm", ".js", ".mjs", ".json"}
RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")
CHUNK_SIZE = 262144


class RangeHTTPRequestHandler(SimpleHTTPRequestHandler):
    """Static file handler supporting HTTP/1.1 and single-range HTTP 206 responses."""

    protocol_version = "HTTP/1.1"
    _range_to_send = None

    def guess_type(self, path):
        _, ext = os.path.splitext(path)
        override = MIME_OVERRIDES.get(ext.lower())
        if override is not None:
            return override
        return super().guess_type(path)

    def end_headers(self):
        self.send_header("X-Cinaralti-VR", "range-v1")
        super().end_headers()

    def handle_one_request(self):
        try:
            super().handle_one_request()
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            self.close_connection = True

    def _send_416(self, file_len):
        self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
        self.send_header("Content-Range", f"bytes */{file_len}")
        self.send_header("Content-Length", "0")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

    def _if_range_allows_range(self, last_mod, mtime):
        if "If-Range" not in self.headers:
            return True
        if_range = self.headers["If-Range"].strip()
        if if_range == last_mod:
            return True
        try:
            parsed_dt = email.utils.parsedate_to_datetime(if_range)
        except (TypeError, IndexError, OverflowError, ValueError):
            return False
        if parsed_dt is None:
            return False
        if parsed_dt.tzinfo is None:
            parsed_dt = parsed_dt.replace(tzinfo=datetime.timezone.utc)
        last_mod_dt = datetime.datetime.fromtimestamp(
            mtime, datetime.timezone.utc
        ).replace(microsecond=0)
        return last_mod_dt <= parsed_dt

    def send_head(self):
        self._range_to_send = None
        path = self.translate_path(self.path)

        if os.path.isdir(path):
            parts = urllib.parse.urlsplit(self.path)
            if not parts.path.endswith(("/", "%2f", "%2F")):
                self.send_response(HTTPStatus.MOVED_PERMANENTLY)
                new_parts = (parts[0], parts[1], parts[2] + "/", parts[3], parts[4])
                new_url = urllib.parse.urlunsplit(new_parts)
                self.send_header("Location", new_url)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return None
            for index in self.index_pages:
                candidate = os.path.join(path, index)
                if os.path.isfile(candidate):
                    path = candidate
                    break
            else:
                return self.list_directory(path)

        if path.endswith("/"):
            self.send_error(HTTPStatus.NOT_FOUND, "File not found")
            return None

        try:
            f = open(path, "rb")
        except OSError:
            self.send_error(HTTPStatus.NOT_FOUND, "File not found")
            return None

        try:
            fs = os.fstat(f.fileno())
            file_len = fs.st_size
            ctype = self.guess_type(path)
            last_mod = self.date_time_string(fs.st_mtime)
            ext = os.path.splitext(path)[1].lower()
            is_shell_asset = ext in SHELL_EXTENSIONS

            range_header = self.headers.get("Range")
            if range_header is not None:
                range_header = range_header.strip()
                if not self._if_range_allows_range(last_mod, fs.st_mtime):
                    range_header = None

            if (
                range_header is not None
                and range_header.lower().startswith("bytes=")
                and "," not in range_header
            ):
                match = RANGE_RE.match(range_header)
                if not match:
                    self._send_416(file_len)
                    f.close()
                    return None

                start_s, end_s = match.groups()
                if start_s == "" and end_s == "":
                    self._send_416(file_len)
                    f.close()
                    return None

                if start_s == "":
                    suffix = int(end_s)
                    if suffix <= 0 or file_len == 0:
                        self._send_416(file_len)
                        f.close()
                        return None
                    first = max(0, file_len - suffix)
                    last = file_len - 1
                else:
                    first = int(start_s)
                    if (
                        file_len == 0
                        or first >= file_len
                        or (end_s != "" and first > int(end_s))
                    ):
                        self._send_416(file_len)
                        f.close()
                        return None
                    last = file_len - 1 if end_s == "" else min(int(end_s), file_len - 1)

                length = last - first + 1
                self._range_to_send = length
                f.seek(first)
                self.send_response(HTTPStatus.PARTIAL_CONTENT)
                self.send_header("Content-Type", ctype)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Range", f"bytes {first}-{last}/{file_len}")
                self.send_header("Content-Length", str(length))
                self.send_header("Last-Modified", last_mod)
                self.end_headers()
                return f

            if (
                not is_shell_asset
                and "If-Modified-Since" in self.headers
                and "If-None-Match" not in self.headers
            ):
                try:
                    ims = email.utils.parsedate_to_datetime(
                        self.headers["If-Modified-Since"]
                    )
                except (TypeError, IndexError, OverflowError, ValueError):
                    ims = None
                if ims is not None:
                    if ims.tzinfo is None:
                        ims = ims.replace(tzinfo=datetime.timezone.utc)
                    if ims.tzinfo is datetime.timezone.utc:
                        last_mod_dt = datetime.datetime.fromtimestamp(
                            fs.st_mtime, datetime.timezone.utc
                        ).replace(microsecond=0)
                        if last_mod_dt <= ims:
                            self.send_response(HTTPStatus.NOT_MODIFIED)
                            self.end_headers()
                            f.close()
                            return None

            self._range_to_send = file_len
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(file_len))
            self.send_header("Last-Modified", last_mod)
            if is_shell_asset:
                self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            return f
        except Exception:
            f.close()
            raise

    def do_GET(self):
        f = self.send_head()
        if not f:
            return
        try:
            remaining = self._range_to_send
            while remaining is None or remaining > 0:
                to_read = CHUNK_SIZE if remaining is None else min(CHUNK_SIZE, remaining)
                chunk = f.read(to_read)
                if not chunk:
                    if remaining is not None and remaining > 0:
                        self.close_connection = True
                    break
                self.wfile.write(chunk)
                if remaining is not None:
                    remaining -= len(chunk)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            self.close_connection = True
        finally:
            f.close()


class DualStackThreadingHTTPServer(ThreadingHTTPServer):
    """Threaded HTTP server with exclusive port binding on Windows."""

    daemon_threads = True
    allow_reuse_address = False

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            with contextlib.suppress(OSError):
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        if self.address_family == socket.AF_INET6:
            with contextlib.suppress(OSError):
                self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        return super().server_bind()


def bind_server(port):
    """Bind dual-stack IPv6 server if supported, falling back to IPv4 only when IPv6 is unavailable."""
    handler = partial(RangeHTTPRequestHandler, directory=ROOT_DIR)
    ipv6_unavailable_errnos = {
        code
        for code in (
            getattr(errno, "EAFNOSUPPORT", None),
            getattr(errno, "WSAEAFNOSUPPORT", None),
        )
        if code is not None
    }

    if socket.has_ipv6:
        try:
            DualStackThreadingHTTPServer.address_family = socket.AF_INET6
            return DualStackThreadingHTTPServer(("::", port), handler)
        except OSError as exc:
            if getattr(exc, "errno", None) not in ipv6_unavailable_errnos:
                raise

    DualStackThreadingHTTPServer.address_family = socket.AF_INET
    return DualStackThreadingHTTPServer(("0.0.0.0", port), handler)


def is_vr_server_running(port):
    """Probe localhost:port to see if this VR Range server is already active there."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.8) as sock:
            sock.settimeout(0.8)
            sock.sendall(
                b"HEAD / HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"
            )
            data = sock.recv(2048)
            return b"x-cinaralti-vr: range-v1" in data.lower()
    except OSError:
        return False


def main():
    parser = argparse.ArgumentParser(
        description="Cinaralti Hatiralari VR HTTP 206 Range Sunucusu"
    )
    parser.add_argument("--port", type=int, default=8000, help="Dinlenecek port (varsayilan: 8000)")
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Sunucu baslayinca tarayiciyi otomatik acma",
    )
    args = parser.parse_args()

    preferred_port = args.port
    httpd = None
    actual_port = preferred_port

    try:
        httpd = bind_server(preferred_port)
    except OSError as first_err:
        if is_vr_server_running(preferred_port):
            url = f"http://localhost:{preferred_port}/"
            print(f"[BILGI] VR sunucusu zaten calisiyor: {url} (HTTP 206 Range aktif)")
            if not args.no_browser:
                webbrowser.open(url)
            return 0

        for candidate in range(preferred_port + 1, preferred_port + 11):
            try:
                httpd = bind_server(candidate)
                actual_port = candidate
                print(
                    f"[UYARI] {preferred_port} portu baska bir program tarafindan kullaniliyor; "
                    f"{actual_port} portu secildi."
                )
                break
            except OSError:
                continue

        if httpd is None:
            print(
                f"[HATA] {preferred_port}-{preferred_port + 10} portlari acilamadi: {first_err}",
                file=sys.stderr,
            )
            return 1

    url = f"http://localhost:{actual_port}/"
    print(f"[HAZIR] Sunucu calisiyor: {url} (HTTP 206 Range aktif)")
    print(f"[KLASOR] {ROOT_DIR}")
    print("Durdurmak icin Ctrl+C tuslarina basin veya pencereyi kapatin.")

    if not args.no_browser:
        timer = threading.Timer(0.15, lambda: webbrowser.open(url))
        timer.daemon = True
        timer.start()

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nSunucu durduruluyor...")
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
