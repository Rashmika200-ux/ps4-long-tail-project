"""Local-only mock provider with idempotent publish/status/delete."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import json
import os
import threading
import uuid

PLATFORM = os.getenv("MOCK_PLATFORM_NAME", "generic")
DEFAULT_HOSTS = {
    "discourse": "mock-discourse",
    "devto": "mock-devto",
    "signed_webhook": "mock-signed-webhook",
}
PUBLIC_BASE = os.getenv(
    "MOCK_PUBLIC_BASE_URL",
    f"http://{DEFAULT_HOSTS.get(PLATFORM, 'localhost')}:8080",
).rstrip("/")

POSTS = {}
IDEMPOTENCY = {}
LOCK = threading.RLock()
DROPPED_KEYS = set()


class Handler(BaseHTTPRequestHandler):
    def send_json(self, status, payload):
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path == "/health":
            return self.send_json(200, {"status": "ok", "platform": PLATFORM})

        if self.path == "/stats":
            with LOCK:
                stats = {
                    "platform": PLATFORM,
                    "posts_created": len(POSTS),
                    "idempotency_keys": len(IDEMPOTENCY),
                }
            return self.send_json(200, stats)

        post_id = self.path.removeprefix("/posts/").strip("/")
        with LOCK:
            post = POSTS.get(post_id)
            if post:
                post = dict(post)
        if not post:
            return self.send_json(404, {"error": "NOT_FOUND"})
        return self.send_json(200, post)

    def do_POST(self):
        if self.path != "/posts":
            return self.send_json(404, {"error": "NOT_FOUND"})

        key = self.headers.get("Idempotency-Key", "").strip()
        if not key:
            return self.send_json(400, {"error": "IDEMPOTENCY_KEY_REQUIRED"})

        try:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length) or b"{}")
        except (ValueError, json.JSONDecodeError, UnicodeDecodeError):
            return self.send_json(400, {"error": "INVALID_JSON"})

        fingerprint = hashlib.sha256(
            json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()

        drop_response = False
        with LOCK:
            previous = IDEMPOTENCY.get(key)
            if previous:
                if previous["fingerprint"] != fingerprint:
                    return self.send_json(409, {
                        "error": "IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_REQUEST"
                    })
                existing = POSTS[previous["post_id"]]
                return self.send_json(200, dict(existing))

            post_id = "mock_" + uuid.uuid4().hex[:16]
            post = {
                "platform_post_id": post_id,
                "status": "published",
                "platform": PLATFORM,
                "content": body,
                "live_url": f"{PUBLIC_BASE}/posts/{post_id}",
            }
            POSTS[post_id] = post
            IDEMPOTENCY[key] = {
                "fingerprint": fingerprint,
                "post_id": post_id,
            }
            # Fault injection is limited to explicitly prefixed test keys.
            drop_response = (
                key.startswith("timeout-test-") and key not in DROPPED_KEYS
            )
            if drop_response:
                DROPPED_KEYS.add(key)

        if drop_response:
            # Simulate a provider that created the post but lost its response.
            self.close_connection = True
            return

        return self.send_json(201, post)

    def do_DELETE(self):
        post_id = self.path.removeprefix("/posts/").strip("/")
        with LOCK:
            post = POSTS.get(post_id)
            if post:
                post["status"] = "deleted"
        if not post:
            return self.send_json(404, {"error": "NOT_FOUND"})
        return self.send_json(200, {
            "deleted": True,
            "platform_post_id": post_id,
        })

    def log_message(self, fmt, *args):
        print(json.dumps({
            "platform": PLATFORM,
            "event": "mock_http",
            "message": fmt % args,
        }))


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
