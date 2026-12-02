"""One lazy CPU ASR worker shared by local QQ and future video clients.

Only the isolated ASR Python imports the inference dependencies. The bot uses
the standard-library client below, and never needs numpy/sherpa in its own venv.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import itertools
import json
import os
from pathlib import Path
import queue
import re
import secrets
import subprocess
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener
import uuid


ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "output" / "asr-runtime"
INPUTS = RUNTIME / "inputs"
STATE = RUNTIME / "service.json"
PROTOCOL = "aike-local-asr-v1"
MAX_BYTES = 500 * 1024 * 1024
LANGUAGES = {"zh", "auto", "en", "ja", "ko", "yue"}


class ASRServiceError(RuntimeError):
    """Messages are fixed categories; never include source URLs or transcripts."""


@contextmanager
def startup_lock():
    RUNTIME.mkdir(parents=True, exist_ok=True)
    with (RUNTIME / "startup.lock").open("a+b") as lock:
        lock.seek(0, 2)
        if not lock.tell():
            lock.write(b"0")
            lock.flush()
        deadline = time.monotonic() + 20
        while True:
            try:
                lock.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise ASRServiceError("service_start_busy") from None
                time.sleep(0.05)
        try:
            yield
        finally:
            lock.seek(0)
            if os.name == "nt":
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def read_state():
    try:
        state = json.loads(STATE.read_text(encoding="utf-8"))
        if (state.get("protocol") == PROTOCOL and type(state.get("port")) is int
                and 1 <= state["port"] <= 65535
                and re.fullmatch(r"[0-9a-f]{64}", state.get("token", ""))):
            return state
    except (OSError, ValueError, TypeError):
        pass
    return None


def _request(state, route, body=None, *, timeout=2):
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = Request(f"http://127.0.0.1:{state['port']}{route}", data=data,
                      headers={"Authorization": "Bearer " + state["token"],
                               "Content-Type": "application/json"})
    try:
        with build_opener(ProxyHandler({})).open(request, timeout=timeout) as response:
            raw = response.read(4 * 1024 * 1024 + 1)
        if len(raw) > 4 * 1024 * 1024:
            raise ASRServiceError("service_response_too_large")
        result = json.loads(raw)
        if result.get("protocol") != PROTOCOL:
            raise ASRServiceError("service_protocol_mismatch")
        return result
    except HTTPError as exc:
        raise ASRServiceError("service_busy" if exc.code == 429 else "service_rejected") from None
    except (URLError, OSError, ValueError):
        raise ASRServiceError("service_unavailable") from None


def ensure_service():
    state = read_state()
    if state:
        try:
            if _request(state, "/status").get("accepting"):
                return state
        except ASRServiceError:
            pass
    with startup_lock():
        state = read_state()
        if state:
            try:
                if _request(state, "/status").get("accepting"):
                    return state
            except ASRServiceError:
                pass
        python = ROOT / "tools" / "asr" / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        if not python.is_file():
            raise ASRServiceError("asr_environment_missing")
        INPUTS.mkdir(parents=True, exist_ok=True)
        launch_instance = uuid.uuid4().hex
        with (RUNTIME / "service.log").open("ab") as log:
            child = subprocess.Popen([str(python), "-B", "-u", str(ROOT / "scripts/asr_service.py"),
                                      "--instance", launch_instance],
                                     cwd=ROOT, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            state = read_state()
            # Windows venv python.exe may be a redirector with a different PID.
            if state and state.get("instance") == launch_instance:
                try:
                    if _request(state, "/status").get("accepting"):
                        return state
                except ASRServiceError:
                    pass
            if child.poll() is not None:
                break
            time.sleep(0.05)
        if child.poll() is None:
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(child.pid), "/T", "/F"],
                               capture_output=True, timeout=5,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            else:
                child.terminate()
            child.wait(timeout=5)
        raise ASRServiceError("service_start_failed")


def transcribe_file(path: Path, *, language="zh", max_seconds=300, source="qq"):
    """Stage one bounded file and return its transcript; suitable for to_thread."""
    if language not in LANGUAGES or type(max_seconds) is not int or not 1 <= max_seconds <= 1800:
        raise ASRServiceError("invalid_request")
    if source not in {"qq", "bilibili"}:
        raise ASRServiceError("invalid_source")
    path = Path(path).resolve(strict=True)
    if not path.is_file() or not 0 < path.stat().st_size <= MAX_BYTES:
        raise ASRServiceError("input_size_invalid")
    INPUTS.mkdir(parents=True, exist_ok=True)
    job_id = uuid.uuid4().hex
    staged = INPUTS / (job_id + ".audio")
    try:
        with path.open("rb") as src, staged.open("xb") as dst:
            total = 0
            while chunk := src.read(1024 * 1024):
                total += len(chunk)
                if total > MAX_BYTES:
                    raise ASRServiceError("input_size_invalid")
                dst.write(chunk)
        state = ensure_service()
        result = _request(state, "/transcribe", {"job_id": job_id, "language": language,
                          "max_seconds": max_seconds, "source": source}, timeout=125)
        if not result.get("ok"):
            raise ASRServiceError(result.get("code", "recognition_failed"))
        return result["transcript"]
    finally:
        staged.unlink(missing_ok=True)


@dataclass(order=True)
class Job:
    priority: int
    sequence: int
    payload: dict = field(compare=False)
    done: threading.Event = field(default_factory=threading.Event, compare=False)
    cancelled: threading.Event = field(default_factory=threading.Event, compare=False)
    result: dict = field(default_factory=dict, compare=False)


class ASRServer(ThreadingHTTPServer):
    daemon_threads = True

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(10)
        return connection, address

    def __init__(self, *, idle_seconds=300, instance=None):
        super().__init__(("127.0.0.1", 0), Handler)
        self.token = secrets.token_hex(32)
        self.instance = instance or uuid.uuid4().hex
        self.idle_seconds = idle_seconds
        self.activity = time.monotonic()
        self.accepting = True
        self.active = 0
        self.guard = threading.Lock()
        self.jobs = queue.PriorityQueue(maxsize=8)
        self.sequence = itertools.count()
        self.engine = None
        self.language = None
        self.worker = threading.Thread(target=self.infer_loop, daemon=True)
        self.worker.start()
        threading.Thread(target=self.idle_loop, daemon=True).start()

    def infer_loop(self):
        from src.local_asr import RecognitionError
        while True:
            job = self.jobs.get()
            try:
                if job.cancelled.is_set():
                    continue
                payload = job.payload
                if self.language != payload["language"]:
                    from src.local_asr import LocalRecognizer
                    # Only one model stays resident, including when language changes.
                    self.engine = None
                    self.language = None
                    self.engine = LocalRecognizer(language=payload["language"], threads=4)
                    self.language = payload["language"]
                transcript = self.engine.transcribe(INPUTS / (payload["job_id"] + ".audio"),
                                                    max_seconds=payload["max_seconds"])
                job.result = {"ok": True, "transcript": transcript.to_dict()}
            except (RecognitionError, OSError, ValueError):
                job.result = {"ok": False, "code": "audio_decode_or_recognition_failed"}
            except Exception:
                job.result = {"ok": False, "code": "model_runtime_failed"}
            finally:
                job.done.set()
                self.jobs.task_done()

    def idle_loop(self):
        while True:
            time.sleep(min(1, self.idle_seconds))
            with self.guard:
                if self.active == 0 and time.monotonic() - self.activity >= self.idle_seconds:
                    self.accepting = False
                    break
        self.shutdown()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def respond(self, status, data):
        raw = json.dumps({"protocol": PROTOCOL, **data}, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionError, OSError):
            pass

    def authenticated(self):
        supplied = self.headers.get("Authorization", "").encode("utf-8")
        return secrets.compare_digest(supplied, ("Bearer " + self.server.token).encode("ascii"))

    def do_GET(self):
        if not self.authenticated():
            return self.respond(403, {"ok": False})
        if self.path != "/status":
            return self.respond(404, {"ok": False})
        return self.respond(200, {"ok": True, "accepting": self.server.accepting,
                                 "model_loaded": self.server.engine is not None,
                                 "pending": self.server.jobs.qsize(), "active": self.server.active,
                                 "pid": os.getpid()})

    def do_POST(self):
        self.connection.settimeout(10)
        if not self.authenticated():
            return self.respond(403, {"ok": False})
        if self.path != "/transcribe":
            return self.respond(404, {"ok": False})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 2048:
                raise ValueError()
            payload = json.loads(self.rfile.read(length))
            if (not isinstance(payload, dict)
                    or not re.fullmatch(r"[0-9a-f]{32}", payload.get("job_id", ""))
                    or payload.get("language") not in LANGUAGES
                    or payload.get("source") not in {"qq", "bilibili"}
                    or type(payload.get("max_seconds")) is not int
                    or not 1 <= payload["max_seconds"] <= 1800):
                raise ValueError()
            path = INPUTS / (payload["job_id"] + ".audio")
            if path.is_symlink() or not path.is_file() or path.resolve().parent != INPUTS.resolve():
                raise ValueError()
            if not 0 < path.stat().st_size <= MAX_BYTES:
                raise ValueError()
        except (ValueError, TypeError, OSError):
            return self.respond(400, {"ok": False})
        server = self.server
        with server.guard:
            if not server.accepting or server.active >= 8:
                return self.respond(429, {"ok": False})
            server.active += 1
            server.activity = time.monotonic()
        job = Job(0 if payload["source"] == "qq" else 10, next(server.sequence), payload)
        try:
            server.jobs.put_nowait(job)
            if not job.done.wait(120):
                job.cancelled.set()
                return self.respond(504, {"ok": False, "code": "recognition_timeout"})
            self.respond(200, job.result)
        finally:
            with server.guard:
                server.active -= 1
                server.activity = time.monotonic()


def serve(*, idle_seconds=300, instance=None):
    RUNTIME.mkdir(parents=True, exist_ok=True)
    INPUTS.mkdir(parents=True, exist_ok=True)
    server = ASRServer(idle_seconds=idle_seconds, instance=instance)
    state = {"protocol": PROTOCOL, "port": server.server_port, "pid": os.getpid(),
             "token": server.token, "instance": server.instance}
    temporary = STATE.with_suffix(".tmp")
    temporary.write_text(json.dumps(state), encoding="utf-8")
    temporary.replace(STATE)
    print("local_asr_service_started", flush=True)
    try:
        server.serve_forever(poll_interval=0.1)
    finally:
        server.server_close()
        current = read_state()
        if current and current.get("instance") == server.instance:
            STATE.unlink(missing_ok=True)
        print("local_asr_service_idle_exit", flush=True)
