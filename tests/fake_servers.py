"""Tiny local HTTP servers that imitate Ollama and scholarly APIs for offline tests."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class FakeOllama:
    def __init__(self, models=("qwen3:4b", "nomic-embed-text:latest"), reply="Hello world", json_reply='{"ok": true}'):
        self.models = list(models)
        self.reply = reply
        self.json_reply = json_reply
        self.requests = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, payload, ctype="application/json"):
                body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path == "/api/tags":
                    return self._send(200, {"models": [{"name": m, "size": 1} for m in outer.models]})
                if self.path == "/api/version":
                    return self._send(200, {"version": "0.0-test"})
                self._send(404, {"error": "not found"})

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                outer.requests.append((self.path, body))
                if self.path == "/api/chat":
                    if body.get("model") not in outer.models:
                        return self._send(404, {"error": f"model '{body.get('model')}' not found"})
                    content = outer.json_reply if body.get("format") else outer.reply
                    half = len(content) // 2
                    lines = [
                        {"message": {"role": "assistant", "content": "<think>private reasoning</think>"}, "done": False},
                        {"message": {"role": "assistant", "content": content[:half]}, "done": False},
                        {"message": {"role": "assistant", "content": content[half:]}, "done": False},
                        {"done": True, "done_reason": "stop", "prompt_eval_count": 12, "eval_count": 7},
                    ]
                    return self._send(200, ("\n".join(json.dumps(l) for l in lines) + "\n").encode(), "application/x-ndjson")
                if self.path == "/api/embed":
                    vecs = []
                    for text in body.get("input", []):
                        v = [0.0] * 8
                        for i, ch in enumerate(text.lower()):
                            v[(ord(ch) + i) % 8] += 1.0
                        vecs.append(v)
                    return self._send(200, {"embeddings": vecs})
                self._send(404, {"error": "not found"})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
