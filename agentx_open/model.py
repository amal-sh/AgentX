"""Talks to a model on this computer: a model file that Agent X starts itself, Ollama, LM Studio, or another local program.

All of them answer in the same way (the "OpenAI" web format), so one small client is enough. Only addresses on this
computer are accepted, because the model is shown what is on the screen.
"""
from __future__ import annotations

import atexit
import ctypes
import json
import re
import secrets
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from ctypes import wintypes
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parent.parent
RUNNERS = (ROOT / "runner" / "llama-server.exe", ROOT / "offline" / "runner-gpu" / "llama-server.exe")
PLACES = {"Ollama": "http://127.0.0.1:11434/v1", "LM Studio": "http://127.0.0.1:1234/v1"}
CONTEXT = 8192
_direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # never through a proxy


class NoModel(RuntimeError):
    """A problem with the model, in words for the user."""


class Stopped(Exception):
    pass


def local_address(text: str) -> str:
    """The address, if it is on this computer."""
    text = text.strip().rstrip("/")
    text = text if "://" in text else "http://" + text
    parts = urllib.parse.urlsplit(text)
    if parts.scheme != "http" or parts.hostname not in ("127.0.0.1", "localhost", "::1") or parts.username:
        raise NoModel("Only a model on this computer can be used, for example 127.0.0.1:8080")
    if parts.path in ("", "/"):
        text += "/v1"
    return text.replace("//localhost", "//127.0.0.1", 1)

SLOW = 25  # seconds for one answer. Below that, thinking is worth its time: without it a real Gemma got careless


def _reason(e: urllib.error.HTTPError) -> str:
    """What the model program itself says about a problem, in short."""
    try:
        said = json.loads(e.read())["error"]
        return " ".join(str(said["message"] if isinstance(said, dict) else said).split())[:160]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return ""


def _used(reply: dict, out: dict) -> dict:
    """What an answer cost, in tokens. Empty when the program doesn't say it."""
    try:
        cost = reply["usage"]
        wrote, thought = cost["completion_tokens"], (cost.get("completion_tokens_details") or {}).get("reasoning_tokens")
        if thought is None:  # then about as much of it as its share of the letters
            hidden, shown = len(out.get("reasoning_content") or out.get("reasoning") or ""), len(out.get("content") or "")
            thought = wrote * hidden // max(1, hidden + shown)
        return {"read": int(cost["prompt_tokens"]), "wrote": int(wrote), "thought": int(thought)}
    except (KeyError, TypeError, ValueError, AttributeError):
        return {}


class Model:
    """One connected model."""

    def __init__(self, address: str, name: str = "", key: str = "", process=None, job=None):
        self.address, self.name, self._key, self._process, self._job = address, name, key, process, job
        self._level = 0  # the strictest answer format that this program understands
        self._sight: tuple[str | None, bool] = None, False
        self._brief = True
        self._thinks_long: str | None = None  # the name of a model whose long thinking made it slow
        self.used: dict = {}  # of the last answer, in tokens: read, wrote, and how much of that was hidden thinking
        atexit.register(self.close)

    def _call(self, path: str, body: dict | None = None, timeout: float = 5, root: str = "") -> dict:
        head = {"Content-Type": "application/json", **({"Authorization": f"Bearer {self._key}"} if self._key else {})}
        with _direct.open(urllib.request.Request((root or self.address) + path, json.dumps(body).encode() if body else None, head), timeout=timeout) as reply:
            return json.loads(reply.read())

    def names(self) -> list[str]:
        try:
            return [m["id"] for m in self._call("/models").get("data") or [] if "embed" not in m["id"].lower()]
        except (OSError, ValueError, KeyError, TypeError):
            raise NoModel("No model program answers there. Is it running?") from None

    @property
    def sees(self) -> bool:
        """Whether this model understands pictures, as its own program says. Not sure: no."""
        if self._sight[0] != self.name:
            self._sight = self.name, self._can_see()
        return self._sight[1]

    def _can_see(self) -> bool:
        root, mine = self.address.removesuffix("/v1"), lambda rows, key: next((r for r in rows or [] if r.get(key) == self.name), {})
        ways = (lambda: mine(self._call("/api/v1/models", root=root).get("models"), "key")["capabilities"]["vision"],  # LM Studio
                lambda: mine(self._call("/api/v0/models", root=root).get("data"), "id")["type"] == "vlm",  # an older LM Studio
                lambda: "vision" in self._call("/api/show", {"model": self.name}, root=root)["capabilities"],  # Ollama
                lambda: self._call("/props", root=root)["modalities"]["vision"])  # llama.cpp
        for way in ways:
            try:
                return bool(way())
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                continue
        return False

    def context(self) -> int:
        """How much text LM Studio loaded this model for. A big one needs much of the graphics card. 0: not known."""
        try:
            rows = self._call("/api/v0/models", timeout=2, root=self.address.removesuffix("/v1"))["data"]
            return int(next(r["loaded_context_length"] for r in rows if r.get("id") == self.name))
        except (OSError, ValueError, KeyError, TypeError, AttributeError, StopIteration):
            return 0

    def ask(self, messages: list[dict], schemas: list[dict], stopped: Callable[[], bool] = lambda: False, seconds: float = 180, quick: bool = False) -> str:
        """quick: a question that needs no long thinking first."""
        start = time.monotonic()
        said = self.wait_for(lambda: self._ask(messages, schemas, seconds, quick), stopped, seconds)
        if not quick and time.monotonic() - start > SLOW and self.used.get("thought", 0) > self.used.get("wrote", 0) / 2:
            self._thinks_long = self.name
        return said

    @property
    def thinks_long(self) -> bool:
        """It was slow, and mostly because of its hidden thinking."""
        return self._thinks_long == self.name

    def wait_for(self, question: Callable[[], str], stopped: Callable[[], bool], seconds: float) -> str:
        """The model's answer. It ends early when the emergency stop is pressed."""
        got: list = []

        def job():
            try:
                got.append(question())
            except Exception as e:
                got.append(e)
        threading.Thread(target=job, daemon=True).start()
        end = time.monotonic() + seconds
        while not got:
            if stopped():
                raise Stopped
            if time.monotonic() > end:
                raise NoModel(f"The model took longer than {seconds:.0f} seconds. A smaller one may work better.")
            time.sleep(0.05)
        if isinstance(got[0], Exception):
            if self._process and self._process.poll() is not None:
                raise NoModel("The model stopped by itself. It may be too big for this computer.")
            if isinstance(got[0], urllib.error.HTTPError):
                said = _reason(got[0])
                if re.search(r"no models? (?:is |are )?(?:currently )?loaded", said, re.I):
                    raise NoModel("No model is loaded in the model program any more. Load it there again. If it runs on another computer, check the connection.")
                raise NoModel(f"The model program reported a problem ({got[0].code}{': ' + said if said else ''}).")
            raise NoModel("The model didn't answer. Is it still running?")
        return got[0]

    def _ask(self, messages, schemas, seconds, quick=False) -> str:
        body = {"model": self.name, "messages": messages, "temperature": 0, "max_tokens": 1500, "stream": False}
        if self._process:  # our own runner can switch long thinking off
            body["chat_template_kwargs"] = {"enable_thinking": False}
        elif quick and self._brief:
            try:
                return self._ask_with({**body, "reasoning_effort": "none"}, schemas, seconds)
            except urllib.error.HTTPError as e:
                if e.code not in (400, 422):
                    raise
                self._brief = False  # this program or model doesn't know it
        return self._ask_with(body, schemas, seconds)

    def _ask_with(self, body: dict, schemas, seconds) -> str:
        for level in range(self._level, len(schemas) + 1):  # the last level: no limits at all
            extra = {"response_format": {"type": "json_schema", "json_schema": {"name": "step", "strict": True, "schema": schemas[level]}}} if level < len(schemas) else {}
            try:
                reply = self._call("/chat/completions", {**body, **extra}, seconds)
                out = reply["choices"][0]["message"]
                self._level, self.used = level, _used(reply, out)
                return out.get("content") or out.get("reasoning_content") or ""
            except urllib.error.HTTPError as e:
                if level == len(schemas) or e.code not in (400, 422, 500, 501):
                    raise
        return ""

    def close(self) -> None:
        atexit.unregister(self.close)
        if self._process and self._process.poll() is None:
            self._process.kill()
            self._process.wait(5)


class _Basic(ctypes.Structure):
    _fields_ = [("a", ctypes.c_int64), ("b", ctypes.c_int64), ("flags", wintypes.DWORD), ("c", ctypes.c_size_t), ("d", ctypes.c_size_t),
                ("e", wintypes.DWORD), ("f", ctypes.c_size_t), ("g", wintypes.DWORD), ("h", wintypes.DWORD)]


class _Limits(ctypes.Structure):
    _fields_ = [("basic", _Basic), ("io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4)]


def _close_with_us(process: subprocess.Popen):
    """Windows ends the runner whenever Agent X ends, even after a crash. Keep the returned handle."""
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.restype, k.CreateJobObjectW.argtypes = wintypes.HANDLE, [ctypes.c_void_p, wintypes.LPCWSTR]
    k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    job, wanted = k.CreateJobObjectW(None, None), _Limits()
    wanted.basic.flags = 0x2000
    if not (job and k.SetInformationJobObject(job, 9, ctypes.byref(wanted), ctypes.sizeof(wanted)) and k.AssignProcessToJobObject(job, int(process._handle))):
        process.kill()
        raise NoModel("Windows couldn't start the model safely.")
    return job


def card_is_busy(run=subprocess.run) -> bool:
    """Another program, such as a training or a game, has nearly filled an NVIDIA card. Taking the rest could crash it."""
    try:
        said = run(["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=10, creationflags=subprocess.CREATE_NO_WINDOW).stdout
        return max(int(x) for x in said.split()) < 1500
    except (OSError, ValueError, subprocess.SubprocessError):
        return False  # no NVIDIA card: the runner decides


def from_file(file: str | Path, wait: float = 180, more: list[str] = (), kind: type[Model] = Model) -> Model:
    """Start a GGUF model file with the runner that comes with Agent X."""
    file = Path(file)
    try:
        with file.open("rb") as f:
            good = f.read(4) == b"GGUF"
    except OSError:
        raise NoModel("I can't read that file.") from None
    if not good:
        raise NoModel("That isn't a GGUF model file.")
    if re.search(r"mmproj", file.name, re.I):
        raise NoModel("That is only the picture part of a model. Choose the main file.")
    runner = next((r for r in RUNNERS if r.exists()), None)
    if not runner:
        raise NoModel("The program that runs model files is missing. Use Ollama or LM Studio instead.")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    key = secrets.token_hex(16)
    process = subprocess.Popen([str(runner), "-m", str(file), "-c", str(CONTEXT), "-np", "1", "--jinja", "--offline", "--no-mmproj", "--host", "127.0.0.1", "--port", str(port), "--api-key", key, *more, *(["-dev", "none"] if card_is_busy() else [])],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
    model = kind(f"http://127.0.0.1:{port}/v1", file.stem, key, process, _close_with_us(process))
    end = time.monotonic() + wait
    while True:
        try:
            with _direct.open(f"http://127.0.0.1:{port}/health", timeout=2):
                return model
        except OSError:
            if process.poll() is not None or time.monotonic() > end:
                missing = process.poll() == 0xC0000135  # Windows' number for a missing part
                model.close()
                if missing:
                    raise NoModel("Windows is missing the Microsoft Visual C++ Redistributable (x64). Install it from Microsoft, then try again.") from None
                raise NoModel("That model didn't start. It may be too big or too new for this program.") from None
            time.sleep(0.2)


def connect(place: str, address: str = "") -> Model:
    """Ollama, LM Studio, or another program on this computer. Choose .name from .names() afterwards."""
    model = Model(PLACES.get(place) or local_address(address))
    names = model.names()
    if not names:
        raise NoModel(f"{place} is running but has no models yet.")
    model.name = names[0]
    return model
