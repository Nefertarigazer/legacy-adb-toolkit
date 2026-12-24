"""ADB process execution, target selection, persistent session and heartbeat."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence

from .errors import AdbKitError, AdbNotFoundError, DeviceError, UsageError
from .util import parse_adb_devices, sh_quote, utc_now


DEFAULT_ADB_TIMEOUT = 15
DEFAULT_CHUNK_SIZE = 122880
DEFAULT_HEARTBEAT_PATH = "/data/local/tmp/adbkit_hb"


@dataclass
class ProcResult:
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool
    duration_ms: int

    @property
    def text(self) -> str:
        return (self.stdout or "") + (self.stderr or "")

    def short(self, limit: int = 400) -> str:
        value = " ".join(self.text.split())
        return value if len(value) <= limit else value[: limit - 1] + "…"


def _creationflags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def _decode(data: Optional[bytes], fallback_encoding: Optional[str] = None) -> str:
    if not data:
        return ""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        if fallback_encoding:
            try:
                return data.decode(fallback_encoding, errors="replace")
            except (LookupError, UnicodeDecodeError):
                pass
        return data.decode("utf-8", errors="replace")


def run_process(
    args: Sequence[str],
    timeout: float = DEFAULT_ADB_TIMEOUT,
    input_bytes: Optional[bytes] = None,
    fallback_encoding: Optional[str] = None,
) -> ProcResult:
    started = time.monotonic()
    try:
        proc = subprocess.Popen(
            list(args),
            stdin=subprocess.PIPE if input_bytes is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=_creationflags(),
        )
    except FileNotFoundError as exc:
        raise AdbNotFoundError("executable not found: %s" % args[0]) from exc
    except OSError as exc:
        raise AdbKitError("process_error", "cannot start %s: %s" % (args[0], exc)) from exc
    try:
        out, err = proc.communicate(input=input_bytes, timeout=timeout)
        timed_out = False
        code = int(proc.returncode if proc.returncode is not None else -1)
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        partial_out = exc.output or b""
        partial_err = exc.stderr or b""
        try:
            proc.kill()
        except OSError:
            pass
        try:
            tail_out, tail_err = proc.communicate(timeout=5)
        except Exception:
            tail_out, tail_err = b"", b"error: command timed out"
        out = (partial_out or b"") + (tail_out or b"")
        err = (partial_err or b"") + (tail_err or b"")
        code = int(proc.returncode if proc.returncode is not None else -1)
    return ProcResult(
        returncode=code,
        stdout=_decode(out, fallback_encoding),
        stderr=_decode(err, fallback_encoding),
        timed_out=timed_out,
        duration_ms=int((time.monotonic() - started) * 1000),
    )


def run_process_to_file(args: Sequence[str], output_path: str, timeout: float) -> ProcResult:
    started = time.monotonic()
    timed_out = False
    try:
        with open(output_path, "wb") as out_file:
            proc = subprocess.Popen(
                list(args),
                stdin=subprocess.DEVNULL,
                stdout=out_file,
                stderr=subprocess.PIPE,
                creationflags=_creationflags(),
            )
            try:
                _, err = proc.communicate(timeout=timeout)
                code = int(proc.returncode if proc.returncode is not None else -1)
            except subprocess.TimeoutExpired:
                timed_out = True
                try:
                    proc.kill()
                except OSError:
                    pass
                try:
                    _, err = proc.communicate(timeout=5)
                except Exception:
                    err = b"error: command timed out"
                code = -1
    except OSError as exc:
        raise AdbKitError("process_error", "cannot start %s: %s" % (args[0], exc)) from exc
    return ProcResult(
        returncode=code,
        stdout="",
        stderr=_decode(err),
        timed_out=timed_out,
        duration_ms=int((time.monotonic() - started) * 1000),
    )


def _candidate_adb_paths(explicit: Optional[str] = None) -> List[Optional[str]]:
    candidates: List[Optional[str]] = [explicit]
    if explicit:
        return candidates
    candidates.append(os.environ.get("ADBKIT_ADB"))
    candidates.append(os.environ.get("ADB"))
    exe = "adb.exe" if os.name == "nt" else "adb"
    for env_key in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        root = os.environ.get(env_key)
        if root:
            candidates.append(os.path.join(root, "platform-tools", exe))
    found = shutil.which("adb")
    if found:
        candidates.append(found)
    home = os.path.expanduser("~")
    if os.name == "nt":
        local_app_data = os.environ.get("LOCALAPPDATA") or os.path.join(home, "AppData", "Local")
        candidates.extend(
            [
                os.path.join(local_app_data, "Android", "Sdk", "platform-tools", "adb.exe"),
                os.path.join(home, "Android", "Sdk", "platform-tools", "adb.exe"),
            ]
        )
    else:
        candidates.extend(
            [
                os.path.join(home, "Android", "Sdk", "platform-tools", "adb"),
                "/usr/bin/adb",
                "/usr/local/bin/adb",
            ]
        )
    return candidates


def find_adb(explicit: Optional[str] = None) -> str:
    for path in _candidate_adb_paths(explicit):
        if not path:
            continue
        expanded = os.path.expanduser(os.path.expandvars(path))
        if os.path.isfile(expanded):
            return os.path.abspath(expanded)
    raise AdbNotFoundError(
        "adb executable not found",
        hint="pass --adb PATH or set ADBKIT_ADB / ANDROID_HOME; platform-tools must be installed",
    )


def _is_transport_failure(text: str) -> bool:
    value = (text or "").lower()
    patterns = (
        "device offline",
        "device not found",
        "no devices/emulators found",
        "error: closed",
        "connection reset",
        "protocol fault",
        "broken pipe",
    )
    return any(p in value for p in patterns)


class AdbClient:
    """Owns one selected ADB target and (optionally) one persistent heartbeat shell."""

    def __init__(
        self,
        adb_path: str,
        heartbeat: bool = True,
        heartbeat_interval: int = 15,
        connect_timeout: int = 90,
        keep_connection: bool = False,
        verbose: bool = False,
        heartbeat_path: Optional[str] = None,
    ):
        self.adb_path = adb_path
        self.serial: Optional[str] = None
        self.is_network = False
        self.heartbeat_enabled = heartbeat
        self.heartbeat_interval = max(3, int(heartbeat_interval))
        self.heartbeat_path = heartbeat_path or DEFAULT_HEARTBEAT_PATH
        self.connect_timeout = max(1, int(connect_timeout))
        self.keep_connection = keep_connection
        self.verbose = verbose
        self._closed = False
        self.connected_by_tool = False
        self.warnings: List[str] = []
        self.heartbeat_proc: Optional[subprocess.Popen] = None
        self.heartbeat_started = False
        self._heartbeat_files: List[str] = []
        self._heartbeat_handles: List[Any] = []
        self._run_id = os.urandom(4).hex()

    # ---------- low-level process wrappers ----------

    def run_global(self, args: Sequence[str], timeout: float = DEFAULT_ADB_TIMEOUT) -> ProcResult:
        return run_process([self.adb_path] + list(args), timeout=timeout)

    def run_device(
        self,
        args: Sequence[str],
        timeout: float = DEFAULT_ADB_TIMEOUT,
        retry_transport: bool = False,
    ) -> ProcResult:
        if not self.serial:
            raise UsageError("no device selected")
        result = run_process([self.adb_path, "-s", self.serial] + list(args), timeout=timeout)
        if retry_transport and _is_transport_failure(result.text) and self.is_network:
            self.warnings.append("transport dropped during %s; reconnecting once" % (args[0] if args else "adb"))
            self._recover_transport()
            result = run_process([self.adb_path, "-s", self.serial] + list(args), timeout=timeout)
        return result

    # ---------- device discovery / transport ----------

    def list_devices(self) -> List[Dict[str, Any]]:
        result = self.run_global(["devices", "-l"], timeout=12)
        if result.timed_out:
            raise DeviceError(
                "adb_timeout",
                "adb devices timed out",
                hint="another adb command may be stuck; check adb server/processes",
            )
        if result.returncode != 0 and not result.stdout.strip():
            raise DeviceError("adb_failed", "adb devices failed: %s" % result.short())
        return parse_adb_devices(result.stdout)

    def _find_device(self, serial: str) -> Optional[Dict[str, Any]]:
        for item in self.list_devices():
            if item.get("serial") == serial:
                return item
        return None

    def _probe_shell_raw(self, timeout: float = 10) -> bool:
        if not self.serial:
            return False
        marker = "adbkit-ok-%s" % self._run_id
        command = "echo %s; touch %s 2>/dev/null" % (marker, self.heartbeat_path)
        result = run_process([self.adb_path, "-s", self.serial, "shell", command], timeout=timeout)
        return (not result.timed_out) and marker in result.stdout

    def _wait_until_device(self, timeout: float) -> Optional[str]:
        deadline = time.monotonic() + timeout
        last_state = None
        while True:
            item = self._find_device(self.serial or "")
            last_state = item.get("state") if item else None
            if last_state == "device":
                return last_state
            if last_state == "unauthorized":
                deadline_check = time.monotonic() >= deadline
                if deadline_check:
                    return last_state
            if time.monotonic() >= deadline:
                return last_state
            time.sleep(0.6)

    def _connect_network_once(self) -> ProcResult:
        if not self.serial:
            raise UsageError("no target serial")
        return self.run_global(["connect", self.serial], timeout=10)

    def _recover_transport(self) -> None:
        self.stop_heartbeat()
        if not self.serial:
            raise DeviceError("device_not_found", "no device selected")
        if self.is_network:
            self.run_global(["disconnect", self.serial], timeout=5)
            last_out = ""
            for _ in range(3):
                res = self._connect_network_once()
                last_out = res.short()
                state = self._wait_until_device(min(8, max(3, self.connect_timeout // 3)))
                if state == "device":
                    break
                time.sleep(0.5)
            item = self._find_device(self.serial)
            state = item.get("state") if item else None
            if state != "device":
                raise DeviceError(
                    "device_not_ready",
                    "device %s is %s after reconnect (%s)" % (self.serial, state or "absent", last_out),
                    hint="check WiFi/USB connection; accept the USB debugging prompt if unauthorized",
                )
        else:
            state = self._wait_until_device(self.connect_timeout)
            if state != "device":
                raise DeviceError(
                    "device_" + (state or "not_found"),
                    "device %s is %s" % (self.serial, state or "absent"),
                    hint="check the USB cable and enable USB debugging",
                )
        probe_ok = self._probe_shell_raw(10)
        if not probe_ok and self.is_network:
            self.run_global(["disconnect", self.serial], timeout=5)
            self._connect_network_once()
            if self._wait_until_device(8) == "device":
                probe_ok = self._probe_shell_raw(10)
        if not probe_ok:
            raise DeviceError(
                "shell_probe_failed",
                "device %s is visible but shell probe failed" % self.serial,
                hint="disconnect/reconnect or check authorization/ROM state",
            )
        if self.heartbeat_enabled:
            self.start_heartbeat()

    def open(
        self,
        explicit_serial: Optional[str] = None,
        explicit_ip: Optional[str] = None,
        port: int = 5555,
    ) -> str:
        if explicit_serial:
            self.serial = explicit_serial
        elif explicit_ip:
            self.serial = "%s:%d" % (explicit_ip, int(port))
        else:
            devices = self.list_devices()
            if len(devices) == 1:
                self.serial = devices[0]["serial"]
            elif not devices:
                raise DeviceError(
                    "device_not_found",
                    "no ADB devices found",
                    hint="connect over USB, or pass --ip/--serial (e.g. 192.168.1.20:5555)",
                )
            else:
                serials = ", ".join(d["serial"] + "(" + d["state"] + ")" for d in devices)
                raise DeviceError(
                    "multiple_devices",
                    "multiple ADB devices found: %s" % serials,
                    hint="select one with --serial or run `adbkit.py devices`",
                )
        self.is_network = (":" in self.serial) and not self.serial.startswith("emulator-")
        item = self._find_device(self.serial)
        state = item.get("state") if item else None
        if state == "device":
            if not self._probe_shell_raw(10):
                if not self.is_network:
                    raise DeviceError(
                        "shell_probe_failed",
                        "device %s is visible but shell probe failed" % self.serial,
                    )
                self._recover_transport()
                self.connected_by_tool = True
            else:
                self.connected_by_tool = False
        else:
            if not self.is_network:
                raise DeviceError(
                    "device_" + (state or "not_found"),
                    "USB device %s is %s" % (self.serial, state or "absent"),
                    hint="check USB debugging authorization",
                )
            self.warnings.append("connected to network target %s" % self.serial)
            self._recover_transport()
            self.connected_by_tool = True
        return self.serial

    # ---------- heartbeat ----------

    def start_heartbeat(self) -> bool:
        if not self.heartbeat_enabled or not self.serial:
            return False
        if self.heartbeat_proc is not None and self.heartbeat_proc.poll() is None:
            return True
        command = (
            "while true; do touch %s 2>/dev/null; echo adbkit-hb-%s; sleep %d; done"
            % (self.heartbeat_path, self._run_id, self.heartbeat_interval)
        )
        out_file = tempfile.NamedTemporaryFile(prefix="adbkit-hb-", suffix=".out", delete=False)
        err_file = tempfile.NamedTemporaryFile(prefix="adbkit-hb-", suffix=".err", delete=False)
        out_name, err_name = out_file.name, err_file.name
        out_file.close()
        err_file.close()
        self._heartbeat_files.extend([out_name, err_name])
        args = [self.adb_path, "-s", self.serial, "shell", command]
        out_handle = open(out_name, "wb")
        err_handle = open(err_name, "wb")
        self._heartbeat_handles.extend([out_handle, err_handle])
        try:
            self.heartbeat_proc = subprocess.Popen(
                args,
                stdin=subprocess.DEVNULL,
                stdout=out_handle,
                stderr=err_handle,
                creationflags=_creationflags(),
            )
        except OSError as exc:
            raise DeviceError("heartbeat_failed", "cannot start heartbeat shell: %s" % exc) from exc
        time.sleep(0.6)
        if self.heartbeat_proc.poll() is not None:
            err_text = ""
            try:
                with open(err_name, "r", encoding="utf-8", errors="replace") as f:
                    err_text = f.read().strip()
            except OSError:
                pass
            self.heartbeat_proc = None
            if _is_transport_failure(err_text) or "device" in err_text.lower():
                raise DeviceError("heartbeat_failed", "heartbeat shell exited early: %s" % err_text)
            self.warnings.append("heartbeat shell exited early: %s" % (err_text or "no stderr"))
            return False
        self.heartbeat_started = True
        return True

    def stop_heartbeat(self) -> None:
        proc = self.heartbeat_proc
        self.heartbeat_proc = None
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        proc.kill()
            except OSError:
                pass
        for handle in self._heartbeat_handles:
            try:
                handle.close()
            except OSError:
                pass
        self._heartbeat_handles = []
        files = list(self._heartbeat_files)
        self._heartbeat_files = []
        for path in files:
            try:
                os.unlink(path)
            except OSError:
                pass

    # ---------- device commands ----------

    def shell(self, command: str, timeout: float = 60, retry_transport: bool = False) -> ProcResult:
        result = self.run_device(["shell", command], timeout=timeout, retry_transport=retry_transport)
        result.stdout = (result.stdout or "").replace("\r\n", "\n").replace("\r", "\n")
        result.stderr = (result.stderr or "").replace("\r\n", "\n").replace("\r", "\n")
        return result

    def exec_in(self, remote_command: str, data: bytes, timeout: float = 30) -> ProcResult:
        args = [self.adb_path, "-s", self.serial or "", "exec-in", "sh", "-c", remote_command]
        return run_process(args, timeout=timeout, input_bytes=data)

    def push_native(self, local_path: str, remote_path: str, timeout: float = 120) -> ProcResult:
        return self.run_device(["push", local_path, remote_path], timeout=timeout)

    def pull_native(self, remote_path: str, local_path: str, timeout: float = 120) -> ProcResult:
        return self.run_device(["pull", remote_path, local_path], timeout=timeout)

    def close(self) -> None:
        self.stop_heartbeat()
        if self._closed:
            return
        self._closed = True
        if self.serial and self.is_network and self.connected_by_tool and not self.keep_connection:
            try:
                self.run_global(["disconnect", self.serial], timeout=5)
            except Exception:
                pass

    def __enter__(self) -> "AdbClient":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def timestamp(self) -> str:
        return utc_now()

    @property
    def run_id(self) -> str:
        return self._run_id
