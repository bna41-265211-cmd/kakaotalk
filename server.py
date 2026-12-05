import json
import os
import random
import smtplib
import ssl
import time
import uuid
from email.message import EmailMessage
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

HOST = os.environ.get("AUTH_HOST", "127.0.0.1")
PORT = int(os.environ.get("AUTH_PORT", "31777"))
STATIC_DIR = os.path.dirname(os.path.abspath(__file__))

SMTP_HOST = os.environ.get("SMTP_HOST", "smtp.gmail.com")
SMTP_PORT = int(os.environ.get("SMTP_PORT", "465"))
SMTP_USER = os.environ.get("SMTP_USER", "")
SMTP_PASS = os.environ.get("SMTP_PASS", "")
SMTP_FROM = os.environ.get("SMTP_FROM", SMTP_USER)

OTP_TTL_SEC = 300
SESSION_TTL_SEC = 86400 * 7

# challenge_id -> { email, code_hash, expires_at, verified }
CHALLENGES = {}
# sid -> { email, name, expires_at }
SESSIONS = {}
# email -> { id, email, handle, name }
USERS = {}
# room_id -> { id, title, kind, members: [email], messages: [msg], read_seq: {email: seq} }
ROOMS = {}
ROOM_SEQ = 0


def send_real_verification_email(to_email: str, code: str) -> None:
    if not SMTP_USER or not SMTP_PASS:
        raise RuntimeError(
            "SMTP 환경변수(SMTP_USER, SMTP_PASS)가 설정되지 않아 실제 메일을 발송할 수 없습니다."
        )

    msg = EmailMessage()
    msg["Subject"] = "[kakao] 이메일 인증번호 안내"
    msg["From"] = SMTP_FROM or SMTP_USER
    msg["To"] = to_email
    msg.set_content(
        f"인증번호: {code}\n"
        f"유효시간: 5분\n\n"
        f"인증 화면에서 위 인증번호를 입력하고 [인증 확인]을 누른 뒤 로그인해 주세요."
    )

    context = ssl.create_default_context()
    if SMTP_PORT == 465:
        with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, context=context, timeout=15) as server:
            server.login(SMTP_USER, SMTP_PASS)
            server.send_message(msg)
    else:
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=15) as server:
            server.ehlo()
            server.starttls(context=context)
            server.login(SMTP_USER, SMTP_PASS)
            server.send_message(msg)


def get_or_create_user(email: str, name: str = ""):
    norm = email.strip().lower()
    display = (name or "").strip() or norm.split("@")[0]
    if norm not in USERS:
        USERS[norm] = {
            "id": f"u_{norm}",
            "email": norm,
            "handle": norm,
            "name": display,
        }
    elif name and name.strip():
        USERS[norm]["name"] = name.strip()
    return USERS[norm]


class AuthServerHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=STATIC_DIR, **kwargs)

    def end_headers(self):
        origin = self.headers.get("Origin")
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Access-Control-Allow-Credentials", "true")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Talkon-Request")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        super().end_headers()

    def do_OPTIONS(self):
        self.send_response(HTTPStatus.NO_CONTENT)
        self.end_headers()

    def _read_json(self):
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def _send_json(self, status: int, data: dict, set_cookie: str | None = None):
        payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        if set_cookie:
            self.send_header("Set-Cookie", set_cookie)
        self.end_headers()
        self.wfile.write(payload)

    def _get_session_user(self):
        cookie_hdr = self.headers.get("Cookie", "")
        if not cookie_hdr:
            return None
        cookie = SimpleCookie()
        try:
            cookie.load(cookie_hdr)
        except Exception:
            return None
        morsel = cookie.get("talkon_sid")
        if not morsel:
            return None
        sess = SESSIONS.get(morsel.value)
        if not sess or time.time() > sess["expires_at"]:
            return None
        return USERS.get(sess["email"])

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/api/me":
            user = self._get_session_user()
            if not user:
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "인증된 세션이 없습니다."})
                return
            self._send_json(HTTPStatus.OK, user)
            return

        if parsed.path == "/api/events":
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            try:
                self.wfile.write(b": connected\n\n")
                self.wfile.flush()
            except Exception:
                pass
            return

        if parsed.path == "/api/rooms":
            user = self._get_session_user()
            if not user:
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "로그인이 필요합니다."})
                return
            user_rooms = []
            for r in ROOMS.values():
                if user["email"] in r["members"]:
                    last_seq = len(r["messages"])
                    read_seq = r["read_seq"].get(user["email"], 0)
                    user_rooms.append({
                        "id": r["id"],
                        "title": r["title"],
                        "kind": r["kind"],
                        "updated": r["updated"],
                        "last_seq": last_seq,
                        "read_seq": read_seq,
                    })
            self._send_json(HTTPStatus.OK, user_rooms)
            return

        super().do_GET()

    def do_POST(self):
        parsed = urlparse(self.path)
        try:
            body = self._read_json()
        except Exception:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "잘못된 JSON 요청입니다."})
            return

        if parsed.path == "/api/auth/send-code":
            email = (body.get("email") or "").strip().lower()
            if "@" not in email or "." not in email.split("@")[-1]:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "올바른 이메일 주소를 입력해 주세요."})
                return

            code = f"{random.randint(100000, 999999)}"
            challenge_id = uuid.uuid4().hex
            expires_at = time.time() + OTP_TTL_SEC

            try:
                send_real_verification_email(email, code)
            except Exception as exc:
                self._send_json(HTTPStatus.BAD_GATEWAY, {"error": str(exc)})
                return

            CHALLENGES[challenge_id] = {
                "email": email,
                "code": code,
                "expires_at": expires_at,
                "verified": False,
            }
            self._send_json(HTTPStatus.OK, {
                "ok": True,
                "challengeId": challenge_id,
                "expiresAt": int(expires_at * 1000),
            })
            return

        if parsed.path == "/api/auth/verify-code":
            email = (body.get("email") or "").strip().lower()
            code = (body.get("code") or "").strip()
            challenge_id = (body.get("challengeId") or "").strip()

            target = None
            if challenge_id and challenge_id in CHALLENGES:
                cand = CHALLENGES[challenge_id]
                if cand["email"] == email:
                    target = cand
            if not target:
                for cand in reversed(list(CHALLENGES.values())):
                    if cand["email"] == email and not cand["verified"]:
                        target = cand
                        break

            if not target:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "발송된 인증번호 내역이 없습니다. 먼저 인증메일을 전송해 주세요."})
                return
            if time.time() > target["expires_at"]:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "인증번호 유효시간이 만료되었습니다. 다시 전송해 주세요."})
                return
            if code != target["code"]:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "메일로 발송된 인증번호와 일치하지 않습니다."})
                return

            target["verified"] = True
            self._send_json(HTTPStatus.OK, {"ok": True, "verified": True, "email": email})
            return

        if parsed.path == "/api/auth/email-login":
            email = (body.get("email") or "").strip().lower()
            code = (body.get("code") or "").strip()
            challenge_id = (body.get("challengeId") or "").strip()
            name = (body.get("name") or "").strip()

            verified_ok = False
            for cid, cand in list(CHALLENGES.items()):
                if cand["email"] == email and cand["verified"] and time.time() <= cand["expires_at"]:
                    if not challenge_id or cid == challenge_id:
                        if not code or code == cand["code"]:
                            verified_ok = True
                            del CHALLENGES[cid]
                            break

            if not verified_ok:
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "이메일 인증이 완료되지 않았습니다. 인증 확인 후 로그인해 주세요."})
                return

            user = get_or_create_user(email, name)
            sid = uuid.uuid4().hex
            SESSIONS[sid] = {
                "email": email,
                "expires_at": time.time() + SESSION_TTL_SEC,
            }
            cookie_val = f"talkon_sid={sid}; Path=/; HttpOnly; SameSite=Lax; Max-Age={SESSION_TTL_SEC}"
            self._send_json(HTTPStatus.OK, user, set_cookie=cookie_val)
            return

        if parsed.path == "/api/logout":
            cookie_hdr = self.headers.get("Cookie", "")
            cookie = SimpleCookie()
            try:
                cookie.load(cookie_hdr)
                if "talkon_sid" in cookie:
                    SESSIONS.pop(cookie["talkon_sid"].value, None)
            except Exception:
                pass
            self._send_json(HTTPStatus.OK, {"ok": True}, set_cookie="talkon_sid=; Path=/; Max-Age=0")
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "지원하지 않는 경로입니다."})


if __name__ == "__main__":
    server = ThreadingHTTPServer((HOST, PORT), AuthServerHandler)
    print(f"Serving on http://{HOST}:{PORT} (SMTP_HOST={SMTP_HOST}:{SMTP_PORT}, SMTP_USER={'set' if SMTP_USER else 'missing'})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
