"""Local-only mock platform for integration testing; never contacts real platforms."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import threading
import uuid

PLATFORM = os.getenv("MOCK_PLATFORM_NAME", "generic")
POSTS = {}
LOCK = threading.Lock()

class Handler(BaseHTTPRequestHandler):
    def send_json(self, status, payload):
        raw = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path == "/health":
            return self.send_json(200, {"status": "ok", "platform": PLATFORM})
        post_id = self.path.removeprefix("/posts/").strip("/")
        with LOCK:
            post = POSTS.get(post_id)
        if post is None:
            return self.send_json(404, {"error": "NOT_FOUND"})
        return self.send_json(200, post)

    def do_POST(self):
        if self.path != "/posts":
            return self.send_json(404, {"error": "NOT_FOUND"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length) or b"{}")
        except (ValueError, json.JSONDecodeError):
            return self.send_json(400, {"error": "INVALID_JSON"})
        post_id = "mock_" + uuid.uuid4().hex[:16]
        post = {
            "platform_post_id": post_id,
            "status": "published",
            "platform": PLATFORM,
            "content": body,
            "live_url": f"http://{self.server.server_name}:{self.server.server_port}/posts/{post_id}",
        }
        with LOCK:
            POSTS[post_id] = post
        return self.send_json(201, post)

    def do_DELETE(self):
        post_id = self.path.removeprefix("/posts/").strip("/")
        with LOCK:
            post = POSTS.get(post_id)
            if post:
                post["status"] = "deleted"
        if not post:
            return self.send_json(404, {"error": "NOT_FOUND"})
        return self.send_json(200, {"deleted": True, "platform_post_id": post_id})

    def log_message(self, fmt, *args):
        print(json.dumps({"platform": PLATFORM, "event": "mock_http", "message": fmt % args}))

if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
