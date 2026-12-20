import json
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

OLLAMA_URL = "http://127.0.0.1:11434"
LISTEN_HOST = "127.0.0.1"
LISTEN_PORT = 11435


class QuietThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        import sys
        _, exc, _ = sys.exc_info()
        if isinstance(exc, (ConnectionResetError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)


class ProxyHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        pass

    def handle_one_request(self):
        try:
            return super().handle_one_request()
        except (ConnectionResetError, BrokenPipeError):
            self.close_connection = True

    def _forward(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length) if length > 0 else None

        is_stream = False
        if body:
            try:
                parsed = json.loads(body.decode("utf-8", errors="ignore"))
                is_stream = bool(parsed.get("stream", False))
            except Exception:
                is_stream = b'"stream":true' in body.replace(b" ", b"")

        url = f"{OLLAMA_URL}{self.path}"
        req = urllib.request.Request(url, data=body, method=self.command)
        for k, v in self.headers.items():
            if k.lower() not in ("host", "content-length", "connection"):
                req.add_header(k, v)

        if not is_stream:
            try:
                with urllib.request.urlopen(req, timeout=None) as resp:
                    data = resp.read()
                    self.send_response(resp.status)
                    for k, v in resp.headers.items():
                        if k.lower() not in ("transfer-encoding", "connection"):
                            self.send_header(k, v)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
            except (ConnectionResetError, BrokenPipeError):
                return
            except Exception as e:
                try:
                    msg = str(e).encode("utf-8")
                    self.send_response(502)
                    self.send_header("Content-Length", str(len(msg)))
                    self.end_headers()
                    self.wfile.write(msg)
                except (ConnectionResetError, BrokenPipeError):
                    pass
            return

        # Streaming request: send 200 OK immediately so client headersTimeout never fires
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Transfer-Encoding", "chunked")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
        except (ConnectionResetError, BrokenPipeError):
            return

        done = threading.Event()
        write_lock = threading.Lock()

        def write_chunk(raw: bytes):
            if not raw:
                return
            with write_lock:
                self.wfile.write(f"{len(raw):x}\r\n".encode("ascii") + raw + b"\r\n")
                self.wfile.flush()

        def reader():
            try:
                with urllib.request.urlopen(req, timeout=None) as resp:
                    while not done.is_set():
                        chunk = resp.read1(4096) if hasattr(resp, "read1") else resp.read(4096)
                        if not chunk:
                            break
                        write_chunk(chunk)
            except (ConnectionResetError, BrokenPipeError):
                done.set()
            except Exception as e:
                try:
                    err_payload = json.dumps({"error": str(e)}).encode("utf-8")
                    write_chunk(b"data: " + err_payload + b"\n\n")
                except (ConnectionResetError, BrokenPipeError):
                    pass
            finally:
                done.set()

        t = threading.Thread(target=reader, daemon=True)
        t.start()

        try:
            while not done.wait(timeout=10.0):
                write_chunk(b": keep-alive\n\n")
        except (BrokenPipeError, ConnectionResetError):
            done.set()
            return

        t.join(timeout=2.0)
        try:
            with write_lock:
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        self._forward()

    def do_POST(self):
        self._forward()

    def do_PUT(self):
        self._forward()

    def do_DELETE(self):
        self._forward()

    def do_HEAD(self):
        self._forward()

    def do_OPTIONS(self):
        self._forward()


if __name__ == "__main__":
    server = QuietThreadingHTTPServer((LISTEN_HOST, LISTEN_PORT), ProxyHandler)
    print(f"Listening on http://{LISTEN_HOST}:{LISTEN_PORT} -> {OLLAMA_URL}", flush=True)
    server.serve_forever()