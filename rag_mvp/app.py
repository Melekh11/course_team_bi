import argparse
import json
import logging
import secrets
import time
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, HTTPServer

from .chat import Chat
from .knowledge import ROOT

COOKIE = "rag_session"
SESSION_AGE = 3600
STATIC = {"/": ("index.html", "text/html"), "/chat.js": ("chat.js", "text/javascript"),
          "/style.css": ("style.css", "text/css")}


class DemoServer(HTTPServer):
    def __init__(self, address, chat=None):
        self.chat = chat if chat is not None else Chat()
        self.sessions = {}
        super().__init__(address, Handler)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        return

    def send(self, status, content, mime="application/json", cookie=None):
        self.send_response(status)
        self.send_header("Content-Type", f"{mime}; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'")
        if cookie is not None:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(content)

    def result(self, status, payload, cookie=None):
        self.send(status, json.dumps(payload, ensure_ascii=False).encode(), cookie=cookie)

    def token(self):
        cookies = SimpleCookie()
        try:
            cookies.load(self.headers.get("Cookie", ""))
        except CookieError:
            return None
        return cookies[COOKIE].value if COOKIE in cookies else None

    def session(self):
        current = self.server.sessions.get(self.token())
        if current and current["expires_at"] > time.monotonic():
            return current
        return None

    def read_object(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if self.headers.get_content_type() != "application/json" or not 0 < length <= 16000:
                return {}
            value = json.loads(self.rfile.read(length))
            return value if isinstance(value, dict) else {}
        except (ValueError, UnicodeError):
            return {}

    def do_GET(self):
        if self.path in STATIC:
            filename, mime = STATIC[self.path]
            self.send(HTTPStatus.OK, (ROOT / "web" / filename).read_bytes(), mime)
        elif self.path == "/api/session":
            current = self.session()
            user_id = current["user_id"] if current else None
            user = self.server.chat.data["users"].get(user_id, {})
            self.result(HTTPStatus.OK, {"user_id": user_id, "display_name": user.get("display_name")})
        else:
            self.result(HTTPStatus.NOT_FOUND, {"error": "Страница не найдена."})

    def do_POST(self):
        if self.path == "/api/login":
            user_id = self.read_object().get("user_id")
            if not isinstance(user_id, str) or user_id not in self.server.chat.data["users"]:
                self.result(HTTPStatus.BAD_REQUEST, {"error": "Выберите демонстрационный профиль."})
                return
            active = self.server.sessions
            active.pop(self.token(), None)
            now = time.monotonic()
            for token in [key for key, value in active.items() if value["expires_at"] <= now]:
                active.pop(token)
            token = secrets.token_urlsafe(32)
            active[token] = {"user_id": user_id, "expires_at": now + SESSION_AGE}
            cookie = f"{COOKIE}={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={SESSION_AGE}"
            name = self.server.chat.data["users"][user_id]["display_name"]
            self.result(HTTPStatus.OK, {"user_id": user_id, "display_name": name}, cookie)
        elif self.path == "/api/logout":
            self.server.sessions.pop(self.token(), None)
            self.result(HTTPStatus.OK, {"user_id": None}, f"{COOKIE}=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0")
        elif self.path == "/api/chat":
            self.chat()
        else:
            self.result(HTTPStatus.NOT_FOUND, {"error": "Страница не найдена."})

    def chat(self):
        current = self.session()
        if current is None:
            self.result(HTTPStatus.UNAUTHORIZED, {"error": "Выберите демонстрационный профиль."})
            return
        message = self.read_object().get("message")
        if not isinstance(message, str) or not message.strip() or len(message) > 2000:
            self.result(HTTPStatus.BAD_REQUEST, {"error": "Введите сообщение длиной от 1 до 2000 символов."})
            return
        started = time.monotonic()
        result = self.server.chat.answer(current, message.strip())
        logging.info("chat response_ms=%d", (time.monotonic() - started) * 1000)
        self.result(HTTPStatus.OK, result)


def main():
    parser = argparse.ArgumentParser(description="Локальный RAG-ассистент GPU")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    with DemoServer(("127.0.0.1", args.port)) as server:
        print(f"http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
