"""Private, bounded, read-only display exchange for the lesson terminals."""
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import time
import uuid

MAX_BYTES = 512 * 1024
SOURCE_BYTES = 64000
SESSION_PATTERN = re.compile(r"[0-9a-f]{32}\Z")


def runtime_root():
    override = os.environ.get("ZED_PYTHON_STEPPER_RUNTIME_DIR")
    root = Path(override) if override else Path(tempfile.gettempdir()) / f"zed-python-stepper-{os.getuid()}"
    root.mkdir(mode=0o700, parents=False, exist_ok=True)
    info = root.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("Lesson runtime directory must be private")
    return root


def read_json(path):
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or
                    info.st_mode & 0o077 or info.st_size > MAX_BYTES):
                return None
            raw = stream.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            return None
        value = json.loads(raw)
        return value if type(value) is dict else None
    except (OSError, UnicodeError, ValueError, RecursionError):
        return None


def atomic_json(path, value):
    raw = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(raw) > MAX_BYTES:
        raise ValueError("Lesson display is too large")
    descriptor, temporary = tempfile.mkstemp(prefix=".state-", dir=str(path.parent))
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(raw)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def source_window(lines, line):
    """Bound publication size while retaining the selected source location."""
    if not lines:
        return [], 1, ""
    center = max(0, min(len(lines) - 1, (line or 1) - 1))
    chosen = {}
    used = 0
    truncated = False
    for distance in range(min(len(lines), 2000)):
        indices = (center,) if distance == 0 else (center - distance, center + distance)
        for index in indices:
            if len(chosen) >= 2000:
                break
            if not 0 <= index < len(lines) or index in chosen:
                continue
            text = lines[index]
            size = len(json.dumps(text, ensure_ascii=False).encode("utf-8"))
            if used + size > SOURCE_BYTES:
                if not chosen:
                    text = text[:8000]
                    chosen[index] = text
                truncated = True
                break
            chosen[index] = text
            used += size
        else:
            if len(chosen) == len(lines) or len(chosen) >= 2000:
                break
            continue
        break
    start, stop = min(chosen), max(chosen)
    notice = "Source preview limited" if truncated or start > 0 or stop < len(lines) - 1 else ""
    return [chosen.get(index, "") for index in range(start, stop + 1)], start + 1, notice


def valid_state(value, session):
    if type(value) is not dict or value.get("session") != session:
        return False
    if not all(type(value.get(key)) is str and len(value[key]) <= 8192 for key in ("filename", "label", "notice")):
        return False
    if type(value.get("source_first")) is not int or value["source_first"] < 1:
        return False
    source = value.get("source")
    if type(source) is not list or len(source) > 2000 or not all(type(line) is str for line in source):
        return False
    snapshot = value.get("snapshot")
    if type(snapshot) is not dict:
        return False
    if type(snapshot.get("number")) is not int or snapshot["number"] < 1:
        return False
    if snapshot.get("line") is not None and (type(snapshot["line"]) is not int or snapshot["line"] < 1):
        return False
    if not all(type(snapshot.get(key)) is str and len(snapshot[key]) <= 8192 for key in ("scope", "status", "result")):
        return False
    parameters = snapshot.get("parameters", [])
    if type(parameters) is not list or len(parameters) > 40 or not all(
        type(name) is str and len(name) <= 8192 for name in parameters
    ):
        return False
    for key, bound in (("globals", 41), ("locals", 41), ("previews", 8), ("preview_kinds", 8)):
        pairs = snapshot.get(key)
        if type(pairs) is not list or len(pairs) > bound:
            return False
        if not all(type(pair) is list and len(pair) == 2 and all(type(item) is str and len(item) <= 8192 for item in pair) for pair in pairs):
            return False
    return True


class Publisher:
    def __init__(self, filename, source):
        self.root = runtime_root()
        self.session = uuid.uuid4().hex
        self.directory = self.root / self.session
        self.directory.mkdir(mode=0o700)
        self.filename, self.source = filename, source
        self.last_raw = None
        try:
            atomic_json(self.root / "active.json", {"session": self.session, "filename": filename, "owner": os.getpid()})
        except (OSError, ValueError):
            shutil.rmtree(self.directory, ignore_errors=True)
            raise

    def publish(self, snapshot, label):
        source, first, notice = source_window(self.source, snapshot.line)
        value = {"session": self.session, "filename": self.filename, "source": source,
                 "source_first": first, "notice": notice, "label": label,
                 "snapshot": {key: getattr(snapshot, key) for key in
                              ("number", "line", "scope", "globals", "locals", "status", "result", "previews",
                               "preview_kinds", "parameters")}}
        # An unusually large identifier/value must not crash the lesson.
        if len(json.dumps(value, ensure_ascii=False).encode("utf-8")) > MAX_BYTES:
            for key in ("globals", "locals", "previews", "preview_kinds"):
                value["snapshot"][key] = [(name[:160], text[:500]) for name, text in value["snapshot"][key]]
            value["snapshot"]["parameters"] = [name[:160] for name in snapshot.parameters]
            value["notice"] = "Memory preview limited"
        if value != self.last_raw:
            atomic_json(self.directory / "state.json", value)
            self.last_raw = value

    def attached(self):
        value = read_json(self.directory / "viewer.json")
        return bool(value and value.get("session") == self.session and
                    type(value.get("heartbeat")) in (int, float) and
                    0 <= time.monotonic() - value["heartbeat"] < 2)

    def close(self):
        active = read_json(self.root / "active.json")
        if active and active.get("session") == self.session:
            try:
                (self.root / "active.json").unlink()
            except OSError:
                pass
        shutil.rmtree(self.directory, ignore_errors=True)


class Reader:
    def __init__(self):
        self.root = runtime_root()
        self.session = None
        self.viewer = uuid.uuid4().hex
        self.owner = None

    def poll(self):
        try:
            return self._poll()
        except (OSError, ValueError):
            return None

    def _poll(self):
        # Stay bound to the same run even if another lesson becomes active.
        if self.owner is not None:
            try:
                os.kill(self.owner, 0)
            except (ProcessLookupError, PermissionError):
                self.session, self.owner = None, None
        if self.session is not None and not (self.root / self.session).is_dir():
            self.session, self.owner = None, None
        if self.session is None:
            active = read_json(self.root / "active.json")
            session = active.get("session") if active else None
            if type(session) is not str or not SESSION_PATTERN.fullmatch(session):
                return None
            owner = active.get("owner")
            if type(owner) is not int or owner <= 0:
                return None
            try:
                os.kill(owner, 0)
            except (ProcessLookupError, PermissionError):
                return None
            directory = self.root / session
            info = directory.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                return None
            self.session, self.owner = session, owner
        value = read_json(self.root / self.session / "state.json")
        if not valid_state(value, self.session):
            return None
        atomic_json(self.root / self.session / "viewer.json", {"session": self.session,
                    "viewer": self.viewer, "heartbeat": time.monotonic()})
        return value

    def close(self):
        if self.session is not None:
            path = self.root / self.session / "viewer.json"
            value = read_json(path)
            if value and value.get("viewer") == self.viewer:
                try:
                    path.unlink()
                except OSError:
                    pass
