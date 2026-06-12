import base64
import hashlib
import json
import mimetypes
import os
import re
import secrets
import shutil
import socket
import sys
import threading
import time
from email import policy
from email.parser import BytesParser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse


HOST = "0.0.0.0"
PORT = 5001
MAX_UPLOAD_SIZE = 1024 * 1024 * 1024

BASE_DIR = Path(__file__).resolve().parent
ROOMS_DIR = BASE_DIR / "rooms"
LEGACY_SHARED_DIR = BASE_DIR / "shared_files"
USERS_FILE = BASE_DIR / "users.json"
ROOMS_FILE = BASE_DIR / "rooms.json"
FRIENDS_FILE = BASE_DIR / "friends.json"

ROOMS_DIR.mkdir(exist_ok=True)

STATE_LOCK = threading.Lock()
SESSIONS = {}


def local_ip():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        sock.close()


def read_json(path, fallback):
    if not path.exists():
        return fallback
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return fallback


def write_json(path, payload):
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def user_profile(name, profile=None):
    profile = profile or {}
    return {
        "username": name,
        "displayName": profile.get("displayName") or name,
        "about": profile.get("about") or profile.get("status") or "Available",
        "status": profile.get("status") or profile.get("about") or "Available",
        "avatar": profile.get("avatar", ""),
        "joined": profile.get("joined", 0),
        "lastSeen": profile.get("lastSeen", 0),
    }


def friend_names(username):
    friends = read_json(FRIENDS_FILE, {})
    names = friends.get(username, [])
    return [clean_username(name) for name in names if clean_username(name)]


def add_friend(username, friend):
    friend = clean_username(friend)
    if not friend:
        return "missing"
    if friend == username:
        return "self"
    users = read_json(USERS_FILE, {})
    if friend not in users:
        return "not-found"
    with STATE_LOCK:
        friends = read_json(FRIENDS_FILE, {})
        mine = friends.setdefault(username, [])
        theirs = friends.setdefault(friend, [])
        if friend not in mine:
            mine.append(friend)
        if username not in theirs:
            theirs.append(username)
        friends[username] = sorted(mine)
        friends[friend] = sorted(theirs)
        write_json(FRIENDS_FILE, friends)
    return friend


def remove_friend(username, friend):
    friend = clean_username(friend)
    with STATE_LOCK:
        friends = read_json(FRIENDS_FILE, {})
        friends[username] = [name for name in friends.get(username, []) if name != friend]
        friends[friend] = [name for name in friends.get(friend, []) if name != username]
        write_json(FRIENDS_FILE, friends)
    return True


def clean_username(value):
    value = (value or "").strip().lower()
    value = re.sub(r"[^a-z0-9_.-]+", "", value)
    return value[:32]


def clean_room(value):
    value = unquote(value or "").strip().lower()
    value = re.sub(r"[^a-z0-9_-]+", "-", value)
    value = value.strip("-_")
    return value[:48] or "home"


def clean_room_display(value, fallback):
    value = str(value or "").strip()
    value = re.sub(r"[\x00-\x1f]+", " ", value)
    return value[:64] or fallback


def clean_filename(value):
    name = Path(unquote(value or "")).name.strip()
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", name)
    return name[:180] or f"upload-{int(time.time())}"


def password_hash(password, salt=None):
    salt_bytes = base64.b64decode(salt) if salt else os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt_bytes, 120_000)
    return {
        "salt": base64.b64encode(salt_bytes).decode("ascii"),
        "hash": base64.b64encode(digest).decode("ascii"),
    }


def verify_password(password, user):
    stored = user.get("password", {})
    if not stored.get("salt") or not stored.get("hash"):
        return False
    candidate = password_hash(password, stored["salt"])
    return secrets.compare_digest(candidate["hash"], stored["hash"])


def room_dir(room):
    folder = ROOMS_DIR / clean_room(room)
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def file_meta_path(folder, filename):
    return folder / f".{filename}.meta.json"


def room_messages_path(folder):
    return folder / ".messages.json"


def public_files(folder):
    return [item for item in folder.iterdir() if item.is_file() and not item.name.startswith(".")]


def unique_path(folder, filename):
    target = folder / filename
    if not target.exists():
        return target

    stem = target.stem
    suffix = target.suffix
    counter = 1
    while True:
        candidate = folder / f"{stem} ({counter}){suffix}"
        if not candidate.exists():
            return candidate
        counter += 1


def file_info(path):
    stat = path.stat()
    content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    meta = read_json(file_meta_path(path.parent, path.name), {})
    return {
        "name": path.name,
        "size": stat.st_size,
        "modified": int(stat.st_mtime),
        "type": content_type,
        "isAudio": content_type.startswith("audio/"),
        "owner": meta.get("owner", "unknown"),
        "caption": meta.get("caption", ""),
    }


def apply_owner_profiles(items):
    users = read_json(USERS_FILE, {})
    enriched = []
    for item in items:
        item = dict(item)
        owner = item.get("owner", "")
        profile = users.get(owner, {})
        item["ownerDisplayName"] = profile.get("displayName") or owner or "unknown"
        item["ownerAvatar"] = profile.get("avatar", "")
        enriched.append(item)
    return enriched


def read_room_text_messages(folder):
    messages = read_json(room_messages_path(folder), [])
    if not isinstance(messages, list):
        return []
    return [
        item
        for item in messages
        if isinstance(item, dict) and item.get("type") == "text" and item.get("text")
    ]


def write_room_text_messages(folder, messages):
    write_json(room_messages_path(folder), messages[-1000:])


def append_text_message(folder, username, text):
    message = {
        "id": secrets.token_urlsafe(12),
        "type": "text",
        "owner": username,
        "text": text,
        "created": int(time.time()),
    }
    messages = read_room_text_messages(folder)
    messages.append(message)
    write_room_text_messages(folder, messages)
    return message


def room_timeline(folder):
    items = []
    for item in public_files(folder):
        info = file_info(item)
        info["type"] = "file"
        info["created"] = info["modified"]
        items.append(info)
    items.extend(read_room_text_messages(folder))
    return apply_owner_profiles(sorted(items, key=lambda item: item.get("created", item.get("modified", 0))))


def room_activity(room):
    folder = ROOMS_DIR / clean_room(room)
    if not folder.exists():
        return {}
    timeline = room_timeline(folder)
    if not timeline:
        return {}
    latest = timeline[-1]
    created = latest.get("created", latest.get("modified", 0))
    preview = latest.get("text") if latest.get("type") == "text" else latest.get("name", "Shared a file")
    return {
        "lastActivity": created,
        "lastMessage": {
            "owner": latest.get("owner", "unknown"),
            "ownerDisplayName": latest.get("ownerDisplayName") or latest.get("owner", "unknown"),
            "preview": str(preview or "")[:120],
            "type": latest.get("type", "file"),
            "created": created,
        },
    }


def list_rooms():
    rooms = read_json(ROOMS_FILE, {})
    changed = False
    for folder in ROOMS_DIR.iterdir():
        if folder.is_dir() and folder.name not in rooms:
            rooms[folder.name] = {
                "name": folder.name,
                "createdBy": "system",
                "created": int(folder.stat().st_ctime),
            }
            changed = True
    for room, record in list(rooms.items()):
        normalized = normalize_room_record(room, record)
        if room.startswith("dm-"):
            dm_members = [clean_username(part) for part in room[3:].split("-") if clean_username(part)]
            if len(dm_members) >= 2:
                normalized["private"] = True
                if normalized.get("createdBy") == "system":
                    normalized["createdBy"] = dm_members[0]
                for member in dm_members[:2]:
                    if member not in normalized["members"]:
                        normalized["members"].append(member)
        if normalized != record:
            rooms[room] = normalized
            changed = True
    if changed:
        write_json(ROOMS_FILE, rooms)
    return rooms


def normalize_room_record(room, record):
    record = record if isinstance(record, dict) else {}
    record.setdefault("name", room)
    record.setdefault("displayName", record.get("name", room))
    record.setdefault("avatar", "")
    record.setdefault("createdBy", "system")
    record.setdefault("created", int(time.time()))
    record["private"] = True
    record.setdefault("members", [record.get("createdBy", "system")])
    record.setdefault("pending", [])
    if record["createdBy"] not in record["members"]:
        record["members"].append(record["createdBy"])
    return record


def rooms_for_user(username):
    rooms = list_rooms()
    visible = []
    for room, record in rooms.items():
        record = normalize_room_record(room, record)
        if username in record.get("members", []):
            record = dict(record)
            record.update(room_activity(room))
            visible.append(record)
    return visible


def room_record(room):
    rooms = list_rooms()
    return normalize_room_record(room, rooms.get(room, {"name": room}))


def room_exists(room):
    return clean_room(room) in list_rooms()


def can_access_room(room, username):
    room = clean_room(room)
    if not room_exists(room):
        return False
    record = room_record(room)
    return username in record.get("members", [])


def is_room_owner(room, username):
    return room_record(clean_room(room)).get("createdBy") == username


def create_room(name, username, private=False, members=None, display_name=None):
    room = clean_room(name)
    requested_members = []
    for member in members or []:
        cleaned = clean_username(member)
        if cleaned and cleaned not in requested_members:
            requested_members.append(cleaned)
    if username and username not in requested_members:
        requested_members.insert(0, username)
    with STATE_LOCK:
        rooms = list_rooms()
        if room not in rooms:
            rooms[room] = {
                "name": room,
                "displayName": clean_room_display(display_name or name, room),
                "avatar": "",
                "createdBy": username,
                "created": int(time.time()),
                "private": True,
                "members": requested_members or [username],
                "pending": [],
            }
        else:
            record = normalize_room_record(room, rooms[room])
            record["private"] = True
            for member in requested_members:
                if member not in record["members"]:
                    record["members"].append(member)
            rooms[room] = record
        write_json(ROOMS_FILE, rooms)
    room_dir(room)
    return room


def rename_room(room, username, display_name):
    room = clean_room(room)
    with STATE_LOCK:
        rooms = list_rooms()
        if room not in rooms:
            return None
        record = normalize_room_record(room, rooms[room])
        if username != record.get("createdBy") and username not in record.get("members", []):
            return False
        record["displayName"] = clean_room_display(display_name, room)
        rooms[room] = record
        write_json(ROOMS_FILE, rooms)
        return record


def update_room_profile(room, username, display_name=None, avatar=None):
    room = clean_room(room)
    with STATE_LOCK:
        rooms = list_rooms()
        if room not in rooms:
            return None
        record = normalize_room_record(room, rooms[room])
        if username not in record.get("members", []):
            return False
        if display_name is not None:
            record["displayName"] = clean_room_display(display_name, room)
        if avatar is not None:
            record["avatar"] = avatar
        rooms[room] = record
        write_json(ROOMS_FILE, rooms)
        return record


def request_room_access(room, username):
    room = clean_room(room)
    with STATE_LOCK:
        rooms = list_rooms()
        if room not in rooms:
            return None
        record = normalize_room_record(room, rooms[room])
        if username in record["members"]:
            return record
        if username not in record["pending"]:
            record["pending"].append(username)
        rooms[room] = record
        write_json(ROOMS_FILE, rooms)
        return record


def approve_room_access(room, owner, requester):
    room = clean_room(room)
    requester = clean_username(requester)
    users = read_json(USERS_FILE, {})
    if requester not in users:
        return "missing-user"
    with STATE_LOCK:
        rooms = list_rooms()
        if room not in rooms:
            return None
        record = normalize_room_record(room, rooms[room])
        if record.get("createdBy") != owner:
            return False
        if requester and requester not in record["members"]:
            record["members"].append(requester)
        record["pending"] = [name for name in record["pending"] if name != requester]
        rooms[room] = record
        write_json(ROOMS_FILE, rooms)
        return record


def add_room_member(room, username, member):
    room = clean_room(room)
    member = clean_username(member)
    if not member:
        return "missing"
    users = read_json(USERS_FILE, {})
    if member not in users:
        return "missing-user"
    with STATE_LOCK:
        rooms = list_rooms()
        if room not in rooms:
            return None
        record = normalize_room_record(room, rooms[room])
        if username not in record.get("members", []):
            return False
        if member not in record["members"]:
            record["members"].append(member)
        record["pending"] = [name for name in record.get("pending", []) if name != member]
        rooms[room] = record
        write_json(ROOMS_FILE, rooms)
        return record


def delete_room(room, username):
    room = clean_room(room)
    with STATE_LOCK:
        rooms = list_rooms()
        if room not in rooms:
            return None
        record = normalize_room_record(room, rooms[room])
        if record.get("createdBy") != username:
            return False
        del rooms[room]
        write_json(ROOMS_FILE, rooms)
    folder = ROOMS_DIR / room
    resolved_rooms = ROOMS_DIR.resolve()
    resolved_folder = folder.resolve()
    if folder.exists() and resolved_rooms in resolved_folder.parents:
        shutil.rmtree(folder)
    return True


def parse_multipart(body, content_type):
    raw = (
        f"Content-Type: {content_type}\r\n"
        "MIME-Version: 1.0\r\n\r\n"
    ).encode("utf-8") + body
    message = BytesParser(policy=policy.default).parsebytes(raw)

    files = []
    for part in message.iter_parts():
        if part.get_content_disposition() != "form-data":
            continue
        filename = part.get_filename()
        if not filename:
            continue
        files.append(
            {
                "field": part.get_param("name", header="content-disposition"),
                "filename": clean_filename(filename),
                "content": part.get_payload(decode=True) or b"",
            }
        )
    return files


APP_HTML_FILE = BASE_DIR / 'app.html'

def load_app_html():
    try:
        return APP_HTML_FILE.read_text(encoding='utf-8')
    except OSError:
        return '<!doctype html><title>Haven</title><p>Missing app.html</p>'


class ShareHandler(BaseHTTPRequestHandler):
    server_version = "LANChatShare/2.0"

    def log_message(self, fmt, *args):
        print(f"[{self.address_string()}] {fmt % args}")

    def read_body(self):
        length = int(self.headers.get("Content-Length", "0"))
        return self.rfile.read(length) if length else b""

    def read_json_body(self):
        body = self.read_body()
        if not body:
            return {}
        try:
            return json.loads(body.decode("utf-8"))
        except json.JSONDecodeError:
            return {}

    def send_json(self, payload, status=HTTPStatus.OK):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_text(self, text, status=HTTPStatus.OK, content_type="text/html; charset=utf-8"):
        body = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store, max-age=0")
        self.send_header("Pragma", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    def current_user(self):
        parsed = urlparse(self.path)
        token = self.headers.get("X-Session-Token") or parse_qs(parsed.query).get("token", [""])[0]
        username = SESSIONS.get(token)
        if username:
            users = read_json(USERS_FILE, {})
            if username in users:
                users[username]["lastSeen"] = int(time.time())
                write_json(USERS_FILE, users)
            return username
        return None

    def require_user(self):
        username = self.current_user()
        if not username:
            self.send_json({"error": "Please sign in."}, HTTPStatus.UNAUTHORIZED)
            return None
        return username

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/" or path.startswith("/room/"):
            self.send_text(load_app_html())
            return

        if path == "/health":
            self.send_json({"ok": True})
            return

        if path == "/api/me":
            username = self.require_user()
            if not username:
                return
            users = read_json(USERS_FILE, {})
            self.send_json(user_profile(username, users.get(username, {})))
            return

        if path == "/api/users":
            username = self.require_user()
            if not username:
                return
            query = parse_qs(parsed.query).get("q", [""])[0].lower()
            users = read_json(USERS_FILE, {})
            now = int(time.time())
            result = []
            for name, profile in sorted(users.items()):
                if query and query not in name:
                    continue
                if name == username:
                    continue
                item = user_profile(name, profile)
                item["online"] = now - profile.get("lastSeen", 0) < 20
                item["friend"] = name in friend_names(username)
                result.append(item)
            self.send_json(result)
            return

        if path == "/api/friends":
            username = self.require_user()
            if not username:
                return
            query = parse_qs(parsed.query).get("q", [""])[0].lower()
            users = read_json(USERS_FILE, {})
            now = int(time.time())
            result = []
            for name in friend_names(username):
                profile = users.get(name)
                if not profile:
                    continue
                display = profile.get("displayName") or name
                if query and query not in name and query not in display.lower():
                    continue
                item = user_profile(name, profile)
                item["online"] = now - profile.get("lastSeen", 0) < 20
                result.append(
                    item
                )
            self.send_json(result)
            return

        if path == "/api/rooms":
            username = self.require_user()
            if not username:
                return
            payload = sorted(rooms_for_user(username), key=lambda item: item.get("created", 0), reverse=True)
            self.send_json(payload)
            return

        match = re.match(r"^/api/rooms/([^/]+)/access/?$", path)
        if match:
            username = self.require_user()
            if not username:
                return
            room = clean_room(match.group(1))
            record = room_record(room)
            pending = username in record.get("pending", [])
            allowed = can_access_room(room, username)
            self.send_json(
                {
                    "name": room,
                    "displayName": record.get("displayName", room),
                    "avatar": record.get("avatar", ""),
                    "exists": room in list_rooms(),
                    "private": bool(record.get("private")),
                    "allowed": allowed,
                    "owner": record.get("createdBy"),
                    "isOwner": record.get("createdBy") == username,
                    "members": record.get("members", []),
                    "pending": pending,
                    "requests": record.get("pending", []) if record.get("createdBy") == username else [],
                }
            )
            return

        match = re.match(r"^/api/rooms/([^/]+)/messages/?$", path)
        if match:
            username = self.require_user()
            if not username:
                return
            room = clean_room(match.group(1))
            if not can_access_room(room, username):
                self.send_json({"error": "This group is invite-only."}, HTTPStatus.FORBIDDEN)
                return
            folder = room_dir(room)
            self.send_json(room_timeline(folder))
            return

        match = re.match(r"^/api/rooms/([^/]+)/files/?$", path)
        if match:
            username = self.require_user()
            if not username:
                return
            room = clean_room(match.group(1))
            if not can_access_room(room, username):
                self.send_json({"error": "This group is invite-only."}, HTTPStatus.FORBIDDEN)
                return
            folder = room_dir(room)
            files = sorted(
                [file_info(item) for item in public_files(folder)],
                key=lambda item: item["modified"],
                reverse=True,
            )
            self.send_json(files)
            return

        match = re.match(r"^/api/rooms/([^/]+)/files/(.+)$", path)
        if match:
            username = self.require_user()
            if not username:
                return
            room = clean_room(match.group(1))
            if not can_access_room(room, username):
                self.send_json({"error": "This group is invite-only."}, HTTPStatus.FORBIDDEN)
                return
            folder = room_dir(room)
            filename = clean_filename(match.group(2))
            target = folder / filename
            if not target.exists() or not target.is_file() or target.name.startswith("."):
                self.send_error(HTTPStatus.NOT_FOUND, "File not found")
                return
            content_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(target.stat().st_size))
            self.send_header("Content-Disposition", f'attachment; filename="{target.name}"')
            self.end_headers()
            with target.open("rb") as file:
                while chunk := file.read(1024 * 1024):
                    self.wfile.write(chunk)
            return

        self.send_error(HTTPStatus.NOT_FOUND, "Not found")

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/auth":
            payload = self.read_json_body()
            username = clean_username(payload.get("username"))
            password = str(payload.get("password", ""))
            mode = str(payload.get("mode", "login")).lower()
            if len(username) < 2:
                self.send_json({"error": "Username must be at least 2 characters."}, HTTPStatus.BAD_REQUEST)
                return
            if len(password) < 4:
                self.send_json({"error": "Password must be at least 4 characters."}, HTTPStatus.BAD_REQUEST)
                return
            if mode not in {"login", "register"}:
                self.send_json({"error": "Choose login or register."}, HTTPStatus.BAD_REQUEST)
                return

            with STATE_LOCK:
                users = read_json(USERS_FILE, {})
                if username in users:
                    if mode == "register":
                        self.send_json({"error": "That username is already registered. Please log in."}, HTTPStatus.CONFLICT)
                        return
                    if not verify_password(password, users[username]):
                        self.send_json({"error": "Wrong password for this username."}, HTTPStatus.UNAUTHORIZED)
                        return
                else:
                    if mode == "login":
                        self.send_json({"error": "No account found for this username. Please register first."}, HTTPStatus.NOT_FOUND)
                        return
                    users[username] = {
                        "username": username,
                        "displayName": username,
                        "about": "Available",
                        "password": password_hash(password),
                        "joined": int(time.time()),
                    }
                users[username]["lastSeen"] = int(time.time())
                write_json(USERS_FILE, users)

            token = secrets.token_urlsafe(32)
            SESSIONS[token] = username
            self.send_json({"token": token, "username": username})
            return

        if path == "/api/logout":
            parsed_token = parse_qs(parsed.query).get("token", [""])[0]
            token = self.headers.get("X-Session-Token") or parsed_token
            if token:
                SESSIONS.pop(token, None)
            self.send_json({"ok": True})
            return

        if path == "/api/me":
            username = self.require_user()
            if not username:
                return
            payload = self.read_json_body()
            display_name = str(payload.get("displayName", "")).strip()[:48]
            status = str(payload.get("status", payload.get("about", ""))).strip()[:140]
            avatar = str(payload.get("avatar", ""))
            if avatar and (not avatar.startswith("data:image/") or len(avatar) > 700_000):
                self.send_json({"error": "Profile picture must be a small image."}, HTTPStatus.BAD_REQUEST)
                return
            with STATE_LOCK:
                users = read_json(USERS_FILE, {})
                if username not in users:
                    self.send_json({"error": "Please sign in again."}, HTTPStatus.UNAUTHORIZED)
                    return
                users[username]["displayName"] = display_name or username
                users[username]["about"] = status or "Available"
                users[username]["status"] = status or "Available"
                if avatar:
                    users[username]["avatar"] = avatar
                write_json(USERS_FILE, users)
            self.send_json(user_profile(username, users[username]))
            return

        if path == "/api/friends":
            username = self.require_user()
            if not username:
                return
            payload = self.read_json_body()
            result = add_friend(username, payload.get("username"))
            if result == "missing":
                self.send_json({"error": "Enter a user ID."}, HTTPStatus.BAD_REQUEST)
                return
            if result == "self":
                self.send_json({"error": "You cannot add yourself as a friend."}, HTTPStatus.BAD_REQUEST)
                return
            if result == "not-found":
                self.send_json({"error": "No registered user found with that ID."}, HTTPStatus.NOT_FOUND)
                return
            users = read_json(USERS_FILE, {})
            friend_profile = user_profile(result, users.get(result, {}))
            friend_profile["online"] = int(time.time()) - users.get(result, {}).get("lastSeen", 0) < 20
            self.send_json(friend_profile, HTTPStatus.CREATED)
            return

        if path == "/api/rooms":
            username = self.require_user()
            if not username:
                return
            payload = self.read_json_body()
            if not str(payload.get("name", "")).strip():
                self.send_json({"error": "Enter a room name."}, HTTPStatus.BAD_REQUEST)
                return
            room_name = clean_room(payload.get("name"))
            requested_members = payload.get("members") if isinstance(payload.get("members"), list) else []
            requested_members = [clean_username(member) for member in requested_members]
            requested_members = [member for member in requested_members if member]
            users = read_json(USERS_FILE, {})
            missing_members = sorted({member for member in requested_members if member not in users})
            if missing_members:
                self.send_json(
                    {"error": f"No registered user found: {', '.join(missing_members)}"},
                    HTTPStatus.NOT_FOUND,
                )
                return
            rooms = list_rooms()
            if room_name in rooms:
                record = normalize_room_record(room_name, rooms[room_name])
                if username not in record.get("members", []):
                    self.send_json({"error": "This group is invite-only."}, HTTPStatus.FORBIDDEN)
                    return
                if record.get("createdBy") != username:
                    self.send_json({"name": room_name}, HTTPStatus.OK)
                    return
            room = create_room(
                room_name,
                username,
                private=bool(payload.get("private")),
                members=requested_members,
                display_name=payload.get("displayName") or payload.get("name"),
            )
            self.send_json({"name": room}, HTTPStatus.CREATED)
            return

        match = re.match(r"^/api/rooms/([^/]+)/rename/?$", path)
        if match:
            username = self.require_user()
            if not username:
                return
            payload = self.read_json_body()
            display_name = payload.get("displayName")
            if not str(display_name or "").strip():
                self.send_json({"error": "Enter a chat name."}, HTTPStatus.BAD_REQUEST)
                return
            record = rename_room(match.group(1), username, display_name)
            if record is None:
                self.send_json({"error": "Room not found."}, HTTPStatus.NOT_FOUND)
                return
            if record is False:
                self.send_json({"error": "You cannot rename this room."}, HTTPStatus.FORBIDDEN)
                return
            self.send_json({"name": record.get("name"), "displayName": record.get("displayName")})
            return

        match = re.match(r"^/api/rooms/([^/]+)/profile/?$", path)
        if match:
            username = self.require_user()
            if not username:
                return
            payload = self.read_json_body()
            avatar = payload.get("avatar") if "avatar" in payload else None
            if avatar is not None:
                avatar = str(avatar)
                if avatar and (not avatar.startswith("data:image/") or len(avatar) > 700_000):
                    self.send_json({"error": "Group picture must be a small image."}, HTTPStatus.BAD_REQUEST)
                    return
            display_name = payload.get("displayName") if "displayName" in payload else None
            record = update_room_profile(match.group(1), username, display_name, avatar)
            if record is None:
                self.send_json({"error": "Room not found."}, HTTPStatus.NOT_FOUND)
                return
            if record is False:
                self.send_json({"error": "Open the chat as a member before editing it."}, HTTPStatus.FORBIDDEN)
                return
            self.send_json(
                {
                    "name": record.get("name"),
                    "displayName": record.get("displayName"),
                    "avatar": record.get("avatar", ""),
                    "members": record.get("members", []),
                }
            )
            return

        match = re.match(r"^/api/rooms/([^/]+)/request/?$", path)
        if match:
            username = self.require_user()
            if not username:
                return
            self.send_json({"error": "Only added members can enter this group."}, HTTPStatus.FORBIDDEN)
            return

        match = re.match(r"^/api/rooms/([^/]+)/approve/?$", path)
        if match:
            username = self.require_user()
            if not username:
                return
            self.send_json({"error": "Add members when creating the group."}, HTTPStatus.FORBIDDEN)
            return

        match = re.match(r"^/api/rooms/([^/]+)/members/?$", path)
        if match:
            username = self.require_user()
            if not username:
                return
            payload = self.read_json_body()
            result = add_room_member(match.group(1), username, payload.get("username"))
            if result == "missing":
                self.send_json({"error": "Enter a username to add."}, HTTPStatus.BAD_REQUEST)
                return
            if result == "missing-user":
                self.send_json({"error": "No registered user found with that ID."}, HTTPStatus.NOT_FOUND)
                return
            if result is None:
                self.send_json({"error": "Room not found."}, HTTPStatus.NOT_FOUND)
                return
            if result is False:
                self.send_json({"error": "Open the chat as a member before adding people."}, HTTPStatus.FORBIDDEN)
                return
            self.send_json(
                {
                    "name": result.get("name"),
                    "displayName": result.get("displayName"),
                    "members": result.get("members", []),
                },
                HTTPStatus.CREATED,
            )
            return

        match = re.match(r"^/api/rooms/([^/]+)/messages/?$", path)
        if match:
            username = self.require_user()
            if not username:
                return
            payload = self.read_json_body()
            text = str(payload.get("text", "")).strip()
            if not text:
                self.send_json({"error": "Message cannot be empty."}, HTTPStatus.BAD_REQUEST)
                return
            if len(text) > 2000:
                self.send_json({"error": "Message is too long."}, HTTPStatus.BAD_REQUEST)
                return
            room = clean_room(match.group(1))
            if not can_access_room(room, username):
                self.send_json({"error": "This group is invite-only."}, HTTPStatus.FORBIDDEN)
                return
            create_room(room, username)
            message = append_text_message(room_dir(room), username, text)
            self.send_json(message, HTTPStatus.CREATED)
            return

        match = re.match(r"^/api/rooms/([^/]+)/upload/?$", path)
        if match:
            username = self.require_user()
            if not username:
                return

            content_length = int(self.headers.get("Content-Length", "0"))
            if content_length <= 0:
                self.send_json({"error": "No upload body"}, HTTPStatus.BAD_REQUEST)
                return
            if content_length > MAX_UPLOAD_SIZE:
                self.send_json({"error": "Upload too large"}, HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
                return

            content_type = self.headers.get("Content-Type", "")
            if "multipart/form-data" not in content_type:
                self.send_json({"error": "Expected multipart/form-data"}, HTTPStatus.BAD_REQUEST)
                return

            body = self.rfile.read(content_length)
            uploads = parse_multipart(body, content_type)
            if not uploads:
                self.send_json({"error": "No files found"}, HTTPStatus.BAD_REQUEST)
                return

            room = clean_room(match.group(1))
            if not can_access_room(room, username):
                self.send_json({"error": "This group is invite-only."}, HTTPStatus.FORBIDDEN)
                return
            create_room(room, username)
            folder = room_dir(room)
            saved = []
            for upload in uploads:
                target = unique_path(folder, upload["filename"])
                target.write_bytes(upload["content"])
                write_json(
                    file_meta_path(folder, target.name),
                    {"owner": username, "created": int(time.time()), "caption": ""},
                )
                saved.append(file_info(target))

            self.send_json({"saved": saved}, HTTPStatus.CREATED)
            return

        self.send_error(HTTPStatus.NOT_FOUND, "Not found")

    def do_DELETE(self):
        parsed = urlparse(self.path)
        path = parsed.path

        match = re.match(r"^/api/rooms/([^/]+)/?$", path)
        if match:
            username = self.require_user()
            if not username:
                return
            result = delete_room(match.group(1), username)
            if result is None:
                self.send_json({"error": "Room not found."}, HTTPStatus.NOT_FOUND)
                return
            if result is False:
                self.send_json({"error": "Only the room owner can delete this room."}, HTTPStatus.FORBIDDEN)
                return
            self.send_json({"ok": True})
            return

        self.send_error(HTTPStatus.NOT_FOUND, "Not found")


def migrate_legacy_shared_files():
    return


def start_server():
    migrate_legacy_shared_files()
    httpd = ThreadingHTTPServer((HOST, PORT), ShareHandler)
    try:
        ip = local_ip()
    except OSError:
        ip = "YOUR_LOCAL_IP"
    print("=" * 60)
    print("Haven is running")
    print(f"Local machine: http://127.0.0.1:{PORT}")
    print(f"Same Wi-Fi link: http://{ip}:{PORT}")
    print("Users sign in, search each other, and create named rooms.")
    print("Press Ctrl+C to stop.")
    print("=" * 60)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n[SERVER STOPPED]")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    if sys.version_info < (3, 9):
        raise SystemExit("Python 3.9 or newer is required.")
    start_server()

