#!/usr/bin/env python3
"""MSP - Terminal Servicing Request

A tiny local web server for the service request app.
Uses only the Python standard library and stores records in data/store.json.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import posixpath
import re
import secrets
import shutil
import sys
import threading
import time
import uuid
import webbrowser
from datetime import date, datetime, timezone
from http.cookies import SimpleCookie
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
STORE_FILE = DATA_DIR / "store.json"
BACKUP_DIR = DATA_DIR / "backups"
AUTH_FILE = DATA_DIR / "auth.json"
MAX_BODY_BYTES = 15 * 1024 * 1024
STORE_LOCK = threading.Lock()
WRITE_LOCK = threading.Lock()

SESSION_COOKIE = "msp_session"
SESSION_TTL_SECONDS = 12 * 60 * 60
PASSWORD_ITERATIONS = 210_000
LOGIN_MAX_ATTEMPTS = 6
LOGIN_WINDOW_SECONDS = 90

STATIC_PAGES = {"/index.html", "/merchant.html", "/internal.html", "/login.html"}
STATIC_ASSETS = {
    "/assets/styles.css",
    "/assets/core.js",
    "/assets/merchant.js",
    "/assets/internal.js",
    "/assets/login.js",
}

AUTH_LOCK = threading.Lock()
SESSIONS = {}
SESSIONS_LOCK = threading.Lock()
FAILED_LOGINS = {}
FAILED_LOGINS_LOCK = threading.Lock()


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def empty_state() -> dict:
    return {"requests": [], "counter": {}}


def normalize_state(payload) -> dict:
    """Validate and trim a state payload received from the app."""
    if not isinstance(payload, dict):
        raise ValueError("State must be an object")

    raw_requests = payload.get("requests", [])
    if not isinstance(raw_requests, list):
        raise ValueError("requests must be a list")

    requests = [r for r in raw_requests if isinstance(r, dict) and isinstance(r.get("srNo"), str)]

    raw_counter = payload.get("counter", {})
    counter = {}
    if isinstance(raw_counter, dict) and not isinstance(raw_counter, list):
        for key, value in raw_counter.items():
            try:
                counter[str(key)] = int(value)
            except (TypeError, ValueError):
                continue

    return {"requests": requests, "counter": counter}


def load_state() -> dict:
    with STORE_LOCK:
        if not STORE_FILE.exists():
            return empty_state()
        try:
            with STORE_FILE.open("r", encoding="utf-8") as handle:
                payload = json.load(handle)
            return normalize_state(payload)
        except Exception as exc:  # noqa: BLE001 - recover from any bad file
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            broken = DATA_DIR / f"store-corrupt-{stamp}.json"
            try:
                shutil.copy2(STORE_FILE, broken)
                print(f"[warn] Data file could not be read: {exc}")
                print(f"[warn] A copy was kept at: {broken}")
            except OSError:
                pass
            return empty_state()


def backup_existing_store() -> None:
    if not STORE_FILE.exists():
        return
    try:
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        target = BACKUP_DIR / f"store-{date.today().isoformat()}.json"
        if not target.exists():
            shutil.copy2(STORE_FILE, target)

        backups = sorted(BACKUP_DIR.glob("store-*.json"))
        for old in backups[:-30]:
            try:
                old.unlink()
            except OSError:
                pass
    except OSError as exc:
        print(f"[warn] Could not create a backup: {exc}")


def save_state(state: dict) -> None:
    with STORE_LOCK:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        backup_existing_store()

        temp_file = DATA_DIR / "store.tmp"
        with temp_file.open("w", encoding="utf-8") as handle:
            json.dump(state, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_file, STORE_FILE)


# ---------------------------------------------------------------------------
# Public merchant submission (no account needed, no record list exposed)
# ---------------------------------------------------------------------------

FIELD_LIMITS = {
    "merchantName": 120,
    "branchLocation": 120,
    "tid": 20,
    "contactPerson": 120,
    "contactNumber": 32,
    "concern": 2000,
}


def date_key(day: date) -> str:
    return day.strftime("%Y%m%d")


def next_sr_no(state: dict, day: date) -> str:
    key = date_key(day)
    prefix = f"MSP-SR-{key}-"
    highest = 0
    try:
        highest = int(state["counter"].get(key, 0))
    except (TypeError, ValueError):
        highest = 0
    existing = set()
    for request in state["requests"]:
        sr_no = request.get("srNo")
        if not isinstance(sr_no, str):
            continue
        existing.add(sr_no)
        if sr_no.startswith(prefix):
            try:
                highest = max(highest, int(sr_no[len(prefix):]))
            except ValueError:
                continue
    sequence = highest + 1
    while f"{prefix}{sequence:04d}" in existing:
        sequence += 1
    return f"{prefix}{sequence:04d}"


def clean_field(payload: dict, name: str):
    value = payload.get(name)
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or len(value) > FIELD_LIMITS[name]:
        return None
    return value


def validate_submission(payload):
    """Return cleaned request fields or an error message."""
    if not isinstance(payload, dict):
        return None, "Invalid request data."

    fields = {}
    for name in FIELD_LIMITS:
        value = clean_field(payload, name)
        if value is None:
            return None, "Please complete all fields with valid values."
        fields[name] = value

    tid = fields["tid"]
    if not tid.isdigit() or not (6 <= len(tid) <= 20):
        return None, "TID must be 6-20 digits."

    contact_digits = "".join(ch for ch in fields["contactNumber"] if ch.isdigit())
    if not (7 <= len(contact_digits) <= 15):
        return None, "Contact number must have 7-15 digits."

    if len(fields["concern"]) < 5:
        return None, "Please describe the error or concern."

    return fields, None


def create_request(fields: dict) -> dict:
    now = datetime.now()
    stamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    with WRITE_LOCK:
        state = load_state()
        sr_no = next_sr_no(state, now.date())
        record = {
            "id": uuid.uuid4().hex,
            "srNo": sr_no,
            **fields,
            "status": "Open",
            "createdAt": stamp,
            "updatedAt": stamp,
        }
        state["requests"].append(record)
        key = date_key(now.date())
        try:
            current = int(state["counter"].get(key, 0))
        except (TypeError, ValueError):
            current = 0
        state["counter"][key] = max(current, int(sr_no.rsplit("-", 1)[1]))
        save_state(state)
        return record


# ---------------------------------------------------------------------------
# Internal Service Desk accounts and sessions
# ---------------------------------------------------------------------------

USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9._@-]{3,32}$")


def write_json_atomic(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_file = path.with_suffix(path.suffix + ".tmp")
    with temp_file.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temp_file, path)


def load_auth():
    """Return the saved account record, or None when no valid account exists."""
    if not AUTH_FILE.exists():
        return None
    try:
        with AUTH_FILE.open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
        username = payload.get("username")
        salt = payload.get("salt")
        digest = payload.get("hash")
        iterations = int(payload.get("iterations", PASSWORD_ITERATIONS))
        if not isinstance(username, str) or not USERNAME_PATTERN.match(username):
            raise ValueError("invalid username")
        if not isinstance(salt, str) or not isinstance(digest, str):
            raise ValueError("missing salt or hash")
        bytes.fromhex(salt)
        bytes.fromhex(digest)
        if iterations < 10_000 or iterations > 2_000_000:
            raise ValueError("invalid iteration count")
        return {
            "username": username,
            "salt": salt,
            "hash": digest,
            "iterations": iterations,
        }
    except Exception as exc:  # noqa: BLE001 - report and allow account recovery
        print(f"[warn] Account file could not be read: {exc}")
        return None


def create_account(username: str, password: str) -> dict:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, PASSWORD_ITERATIONS
    )
    payload = {
        "username": username,
        "salt": salt.hex(),
        "hash": digest.hex(),
        "iterations": PASSWORD_ITERATIONS,
        "createdAt": now_iso(),
    }
    write_json_atomic(AUTH_FILE, payload)
    return payload


def verify_account(username: str, password: str) -> bool:
    account = load_auth()
    if not account:
        return False
    salt = bytes.fromhex(account["salt"])
    expected = bytes.fromhex(account["hash"])
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, account["iterations"]
    )
    user_ok = hmac.compare_digest(username, account["username"])
    password_ok = hmac.compare_digest(digest, expected)
    return user_ok and password_ok


def prune_sessions_locked() -> None:
    now = time.time()
    for token, session in list(SESSIONS.items()):
        if session["expires"] <= now:
            SESSIONS.pop(token, None)


def create_session(username: str) -> str:
    token = secrets.token_urlsafe(32)
    with SESSIONS_LOCK:
        prune_sessions_locked()
        SESSIONS[token] = {
            "username": username,
            "expires": time.time() + SESSION_TTL_SECONDS,
        }
    return token


def session_username(token) -> str | None:
    if not token:
        return None
    with SESSIONS_LOCK:
        session = SESSIONS.get(token)
        if not session:
            return None
        if session["expires"] <= time.time():
            SESSIONS.pop(token, None)
            return None
        return session["username"]


def drop_session(token) -> None:
    if not token:
        return
    with SESSIONS_LOCK:
        SESSIONS.pop(token, None)


def recent_failures(ip: str) -> int:
    now = time.time()
    with FAILED_LOGINS_LOCK:
        stamps = [
            stamp
            for stamp in FAILED_LOGINS.get(ip, [])
            if now - stamp < LOGIN_WINDOW_SECONDS
        ]
        FAILED_LOGINS[ip] = stamps
        return len(stamps)


def record_failure(ip: str) -> None:
    now = time.time()
    with FAILED_LOGINS_LOCK:
        stamps = [
            stamp
            for stamp in FAILED_LOGINS.get(ip, [])
            if now - stamp < LOGIN_WINDOW_SECONDS
        ]
        stamps.append(now)
        FAILED_LOGINS[ip] = stamps


def clear_failures(ip: str) -> None:
    with FAILED_LOGINS_LOCK:
        FAILED_LOGINS.pop(ip, None)


class RequestHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(BASE_DIR), **kwargs)

    def log_message(self, fmt, *args):
        # Keep the console quiet for static assets; show API activity.
        if self.path.startswith("/api/"):
            sys.stdout.write(f"[{self.log_date_time_string()}] {fmt % args}\n")

    def end_headers(self):
        path = self.request_path()
        if (
            path == "/"
            or path.endswith(".html")
            or path.startswith("/api/")
            or path.startswith("/assets/")
        ):
            self.send_header("Cache-Control", "no-store, max-age=0")
        super().end_headers()

    def request_path(self):
        """Return a normalized, decoded request path."""
        try:
            path = unquote(urlsplit(self.path).path)
        except Exception:
            return ""
        if not path.startswith("/"):
            path = "/" + path
        path = posixpath.normpath(path)
        while path.startswith("//"):
            path = path[1:]
        return path

    def session_token(self):
        raw = self.headers.get("Cookie")
        if not raw:
            return None
        cookie = SimpleCookie()
        try:
            cookie.load(raw)
        except Exception:
            return None
        morsel = cookie.get(SESSION_COOKIE)
        return morsel.value if morsel else None

    def current_username(self):
        return session_username(self.session_token())

    @staticmethod
    def session_cookie(token, max_age=SESSION_TTL_SECONDS):
        return (
            f"{SESSION_COOKIE}={token}; Path=/; Max-Age={max_age}; "
            "HttpOnly; SameSite=Lax"
        )

    def send_json(self, payload, status=200, extra_headers=None):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        for name, value in (extra_headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def send_redirect(self, location):
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Cache-Control", "no-store, max-age=0")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def read_json_body(self, limit):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > limit:
            return None
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None

    def do_HEAD(self):
        self.send_error(405, "Method Not Allowed")

    def do_GET(self):
        path = self.request_path()

        if path == "/api/state":
            if not self.current_username():
                self.send_json({"ok": False, "error": "Sign in required."}, 401)
                return
            self.send_json(load_state())
            return

        if path == "/api/public":
            state = load_state()
            self.send_json(
                {
                    "nextSrNo": next_sr_no(state, datetime.now().date()),
                    "serverTime": now_iso(),
                }
            )
            return

        if path == "/api/auth/session":
            username = self.current_username()
            self.send_json(
                {
                    "authenticated": bool(username),
                    "username": username,
                    "setupRequired": load_auth() is None,
                }
            )
            return

        if path.startswith("/api/"):
            self.send_error(404)
            return

        if path == "/":
            path = "/index.html"

        if path == "/internal":
            self.send_redirect("/internal.html")
            return

        if path == "/internal.html" and not self.current_username():
            self.send_redirect("/login.html?next=internal.html")
            return

        if path in STATIC_PAGES or path in STATIC_ASSETS:
            self.path = path
            super().do_GET()
            return

        self.send_error(404)

    def do_POST(self):
        path = self.request_path()

        if path == "/api/requests":
            payload = self.read_json_body(64 * 1024)
            fields, error = validate_submission(payload)
            if error:
                self.send_json({"ok": False, "error": error}, 400)
                return
            try:
                record = create_request(fields)
            except OSError as exc:
                self.send_json(
                    {"ok": False, "error": f"Could not save the request: {exc}"}, 500
                )
                return
            self.send_json(
                {
                    "ok": True,
                    "record": record,
                    "nextSrNo": next_sr_no(load_state(), datetime.now().date()),
                }
            )
            return

        if path not in ("/api/auth/login", "/api/auth/setup", "/api/auth/logout"):
            self.send_error(404)
            return

        if path == "/api/auth/logout":
            drop_session(self.session_token())
            self.send_json(
                {"ok": True},
                extra_headers={"Set-Cookie": self.session_cookie("", 0)},
            )
            return

        payload = self.read_json_body(16 * 1024)
        if not isinstance(payload, dict):
            self.send_json(
                {"ok": False, "error": "Enter a username and password."}, 400
            )
            return

        username = payload.get("username")
        password = payload.get("password")
        if not isinstance(username, str) or not isinstance(password, str):
            self.send_json(
                {"ok": False, "error": "Enter a username and password."}, 400
            )
            return

        username = username.strip()
        ip = self.client_address[0]

        if path == "/api/auth/setup":
            with AUTH_LOCK:
                if load_auth() is not None:
                    self.send_json(
                        {
                            "ok": False,
                            "error": "An administrator account already exists. Please sign in.",
                        },
                        409,
                    )
                    return
                if not USERNAME_PATTERN.match(username):
                    self.send_json(
                        {
                            "ok": False,
                            "error": "Username must be 3-32 characters using letters, numbers, or . _ @ -",
                        },
                        400,
                    )
                    return
                if len(password) < 8 or len(password) > 128:
                    self.send_json(
                        {
                            "ok": False,
                            "error": "Password must be between 8 and 128 characters.",
                        },
                        400,
                    )
                    return
                create_account(username, password)

            clear_failures(ip)
            token = create_session(username)
            print(f"[auth] Administrator account created: {username}")
            self.send_json(
                {"ok": True, "username": username},
                extra_headers={"Set-Cookie": self.session_cookie(token)},
            )
            return

        # Sign in
        if recent_failures(ip) >= LOGIN_MAX_ATTEMPTS:
            self.send_json(
                {
                    "ok": False,
                    "error": "Too many sign-in attempts. Please wait about a minute and try again.",
                },
                429,
            )
            return

        if not username or not password:
            self.send_json(
                {"ok": False, "error": "Enter your username and password."}, 400
            )
            return

        if verify_account(username, password):
            clear_failures(ip)
            token = create_session(username)
            print(f"[auth] Signed in: {username}")
            self.send_json(
                {"ok": True, "username": username},
                extra_headers={"Set-Cookie": self.session_cookie(token)},
            )
            return

        record_failure(ip)
        self.send_json(
            {"ok": False, "error": "Incorrect username or password."}, 401
        )

    def do_PUT(self):
        path = self.request_path()
        if path != "/api/state":
            self.send_error(404)
            return

        if not self.current_username():
            self.send_json({"ok": False, "error": "Sign in required."}, 401)
            return

        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0

        if length <= 0 or length > MAX_BODY_BYTES:
            self.send_json({"ok": False, "error": "Invalid request size"}, 400)
            return

        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            state = normalize_state(payload)
        except (ValueError, UnicodeDecodeError):
            self.send_json({"ok": False, "error": "Invalid JSON data"}, 400)
            return

        try:
            with WRITE_LOCK:
                save_state(state)
        except OSError as exc:
            self.send_json({"ok": False, "error": f"Could not save: {exc}"}, 500)
            return

        self.send_json({"ok": True, "savedAt": now_iso()})


def create_server(preferred_port=8765):
    ports = [preferred_port] + [p for p in range(8766, 8800) if p != preferred_port]
    last_error = None
    for port in ports:
        try:
            server = ThreadingHTTPServer(("127.0.0.1", port), RequestHandler)
            server.daemon_threads = True
            return server, port
        except OSError as exc:
            last_error = exc
            continue
    raise SystemExit(f"Could not start the local server: {last_error}")


def main() -> None:
    args = sys.argv[1:]
    no_browser = "--no-browser" in args
    preferred_port = 8765

    for arg in args:
        if arg.startswith("--port="):
            try:
                preferred_port = int(arg.split("=", 1)[1])
            except ValueError:
                raise SystemExit("Invalid --port value") from None

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    server, port = create_server(preferred_port)
    url = f"http://127.0.0.1:{port}/"

    print()
    print("=" * 64)
    print("  MSP - TERMINAL SERVICING REQUEST")
    print("=" * 64)
    print(f"  App address : {url}")
    print(f"  Data file   : {STORE_FILE}")
    print(f"  Account file: {AUTH_FILE}")
    print("  Backup dir  : data\\backups")
    print()
    print("  Choose the Merchant Portal or the Internal Service Desk")
    print("  from the page that opens. The Internal Service Desk")
    print("  requires a staff sign-in on first use.")
    print("  Keep this window open while using the app.")
    print("  Press Ctrl+C or close this window to stop.")
    print("=" * 64)
    print()

    if not no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping MSP Terminal Servicing Request...")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
