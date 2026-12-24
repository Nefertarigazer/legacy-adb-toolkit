"""Command-line interface for adbkit."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

from . import __version__
from .adb import (
    AdbClient,
    DEFAULT_CHUNK_SIZE,
    DEFAULT_HEARTBEAT_PATH,
    find_adb,
    run_process,
    run_process_to_file,
)
from .errors import AdbKitError, DeviceError, InstallError, TransferError, UsageError
from .install import install_apk, query_package_info
from .transfer import pull_file, push_file, remote_file_size, write_remote_bytes
from .util import (
    ensure_parent_dir,
    find_existing,
    parse_adb_devices,
    parse_adb_mdns,
    parse_battery,
    parse_df,
    parse_key_values,
    parse_meminfo,
    parse_neighbors,
    parse_png_dimensions,
    print_json,
    safe_excerpt,
    utc_now,
)


TOOLKIT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _profile_files() -> List[str]:
    files: List[str] = []
    if os.name == "nt":
        appdata = os.environ.get("APPDATA")
        if appdata:
            files.append(os.path.join(appdata, "adbkit", "profiles.json"))
        else:
            files.append(os.path.join(os.path.expanduser("~"), "AppData", "Roaming", "adbkit", "profiles.json"))
    else:
        xdg = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
        files.append(os.path.join(xdg, "adbkit", "profiles.json"))
    files.append(os.path.join(TOOLKIT_ROOT, "profiles.json"))
    files.append(os.path.join(TOOLKIT_ROOT, "profiles.local.json"))
    env_paths = os.environ.get("ADBKIT_PROFILES")
    if env_paths:
        files.extend(p for p in env_paths.split(os.pathsep) if p)
    return files


def load_profiles() -> Tuple[Dict[str, Any], List[str]]:
    profiles: Dict[str, Any] = {}
    loaded: List[str] = []
    for path in _profile_files():
        if not path or not os.path.isfile(path):
            continue
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception as exc:
            raise UsageError("cannot read profiles file %s: %s" % (path, exc))
        if not isinstance(data, dict):
            raise UsageError("profiles file %s must contain a JSON object" % path)
        if isinstance(data.get("profiles"), dict):
            data = data["profiles"]
        for name, value in data.items():
            if isinstance(value, dict):
                profiles[name] = value
        loaded.append(os.path.abspath(path))
    return profiles, loaded


def _get(args: argparse.Namespace, name: str, default=None):
    return getattr(args, name, default)


class Settings:
    def __init__(self, args: argparse.Namespace):
        profiles, loaded_files = load_profiles()
        self.profiles = profiles
        self.loaded_files = loaded_files
        profile_name = _get(args, "profile") or os.environ.get("ADBKIT_DEFAULT_PROFILE")
        if not profile_name and "default" in profiles:
            profile_name = "default"
        self.profile_name = profile_name
        if profile_name:
            if profile_name not in profiles:
                raise UsageError(
                    "profile %r not found" % profile_name,
                    hint="available profiles: %s" % (", ".join(sorted(profiles)) or "<none>"),
                )
            self.profile = dict(profiles.get("default", {}))
            if profile_name != "default":
                self.profile.update(profiles[profile_name])
        else:
            self.profile = {}

        def pick(name: str, default=None):
            value = _get(args, name)
            if value is not None:
                return value
            if name in self.profile:
                return self.profile[name]
            return default

        self.json = bool(_get(args, "json", False))
        self.verbose = bool(_get(args, "verbose", False))
        self.serial = pick("serial")
        self.ip = pick("ip")
        self.port = int(pick("port", 5555))
        self.adb = pick("adb")
        self.heartbeat_path = pick("heartbeat_path", DEFAULT_HEARTBEAT_PATH)
        self.heartbeat_interval = int(pick("heartbeat_interval", 15))
        self.connect_timeout = int(pick("connect_timeout", 90))
        self.chunk_size = int(pick("chunk_size", DEFAULT_CHUNK_SIZE))
        self.hash_algo = pick("hash", "md5")
        self.transfer_mode = pick("transfer_mode", "auto")
        self.keep_connection = bool(pick("keep", False) or self.profile.get("keep_connection", False))
        self.no_heartbeat = bool(pick("no_heartbeat", False) or self.profile.get("no_heartbeat", False))
        self.timeout_override = pick("timeout")
        self.require_model = pick("require_model")
        self.require_signer = pick("require_signer")
        self.max_bytes = pick("max_bytes")
        self.forbid_debug = bool(pick("forbid_debug", False) or self.profile.get("forbid_debug", False))
        self.apksigner = pick("apksigner")
        self.aapt = pick("aapt")
        self.default_timeout = float(self.timeout_override if self.timeout_override is not None else self.profile.get("timeout", 60))

    def command_timeout(self, default: float) -> float:
        if self.timeout_override is not None:
            return float(self.timeout_override)
        if "timeout" in self.profile:
            return float(self.profile["timeout"])
        return float(default)


def _make_client(settings: Settings) -> AdbClient:
    adb = find_adb(settings.adb)
    client = AdbClient(
        adb,
        heartbeat=not settings.no_heartbeat,
        heartbeat_interval=settings.heartbeat_interval,
        connect_timeout=settings.connect_timeout,
        keep_connection=settings.keep_connection,
        verbose=settings.verbose,
        heartbeat_path=settings.heartbeat_path,
    )
    try:
        client.open(settings.serial, settings.ip, settings.port)
        client.start_heartbeat()
    except Exception:
        try:
            client.close()
        except Exception:
            pass
        raise
    return client


def _device_dict(client: AdbClient) -> Dict[str, Any]:
    if not client.serial:
        return {}
    return {
        "serial": client.serial,
        "transport": "network" if client.is_network else "usb",
        "connected_by_tool": client.connected_by_tool,
        "heartbeat": bool(
            client.heartbeat_started
            or (client.heartbeat_proc is not None and client.heartbeat_proc.poll() is None)
        ),
    }


def _warnings(client: Optional[AdbClient], result: Optional[Dict[str, Any]] = None) -> List[str]:
    out: List[str] = []
    if client is not None:
        out.extend(client.warnings)
    if isinstance(result, dict):
        out.extend(result.get("warnings", []) or [])
    deduped: List[str] = []
    for item in out:
        if item not in deduped:
            deduped.append(item)
    return deduped


# ---------------- command implementations ----------------


def cmd_devices(args, settings: Settings) -> Tuple[Dict[str, Any], Optional[AdbClient]]:
    adb = find_adb(settings.adb)
    res = run_process([adb, "devices", "-l"], timeout=12)
    if res.timed_out:
        raise DeviceError("adb_timeout", "adb devices timed out")
    devices = parse_adb_devices(res.stdout)
    return {
        "adb": adb,
        "devices": devices,
        "count": len(devices),
    }, None


def _resolve_cli_target(settings: Settings, positional: Optional[str]) -> str:
    if positional:
        return positional
    if settings.serial:
        return settings.serial
    if settings.ip:
        return "%s:%d" % (settings.ip, settings.port)
    raise UsageError("no target specified", hint="pass SERIAL / --serial / --ip or use a profile")


def _run_neighbor_command() -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """Read the local OS ARP/neighbor cache only; never scans the network."""
    if os.name == "nt":
        cmd = ["arp", "-a"]
    else:
        ip_bin = shutil.which("ip")
        arp_bin = shutil.which("arp")
        if ip_bin:
            cmd = [ip_bin, "neigh", "show"]
        elif arp_bin:
            cmd = [arp_bin, "-an"]
        else:
            return [], "no ip/arp command available"
    try:
        res = run_process(cmd, timeout=5, fallback_encoding="mbcs" if os.name == "nt" else None)
    except Exception as exc:
        return [], "neighbor table command failed: %s" % exc
    if res.timed_out:
        return [], "neighbor table command timed out"
    text = (res.stdout or "") + "\n" + (res.stderr or "")
    return parse_neighbors(text), None


def cmd_discover(args, settings: Settings) -> Tuple[Dict[str, Any], Optional[AdbClient]]:
    adb = find_adb(settings.adb)
    warnings: List[str] = []
    connected: List[Dict[str, Any]] = []
    res = run_process([adb, "devices", "-l"], timeout=12)
    if res.timed_out:
        raise DeviceError("adb_timeout", "adb devices timed out")
    connected = parse_adb_devices(res.stdout)

    mdns_services: List[Dict[str, Any]] = []
    mdns_status = "skipped"
    if not getattr(args, "no_mdns", False):
        mdns_res = run_process([adb, "mdns", "services"], timeout=6)
        mdns_text = ((mdns_res.stdout or "") + "\n" + (mdns_res.stderr or "")).lower()
        mdns_services = parse_adb_mdns(mdns_res.stdout)
        if mdns_res.timed_out:
            mdns_status = "timeout"
            warnings.append("adb mdns services timed out; skipped")
        elif mdns_res.returncode != 0 and not mdns_services:
            if any(token in mdns_text for token in ("unknown command", "not supported", "unrecognized")):
                mdns_status = "unsupported"
                warnings.append("adb mdns services is not supported by this adb version")
            else:
                mdns_status = "error"
                warnings.append("adb mdns services failed: %s" % mdns_res.short(200))
        else:
            mdns_status = "ok"

    lan_neighbors: List[Dict[str, Any]] = []
    lan_status = "skipped"
    if not getattr(args, "no_lan", False):
        lan_neighbors, lan_error = _run_neighbor_command()
        if lan_error:
            lan_status = "unavailable"
            warnings.append("LAN neighbor table unavailable: %s" % lan_error)
        else:
            lan_status = "ok"

    next_steps: List[str] = []
    if not connected and not mdns_services:
        next_steps = [
            "USB: enable Developer options and USB debugging, then accept the RSA authorization prompt",
            "Network ADB (legacy): get the device IP (router DHCP list or lan_neighbors here) and run `adbkit.py connect IP:5555`",
            "Android 11+ Wireless debugging: Developer options -> Wireless debugging -> Pair device with pairing code; run `adbkit.py pair HOST:PAIR_PORT --code CODE`, then `adbkit.py connect HOST:DEBUG_PORT`",
            "ADB hidden or no USB data port: see DEVICE-SETUP.md for the USB-drive sideload enabler method",
        ]
    return {
        "adb": adb,
        "connected": connected,
        "mdns": mdns_services,
        "mdns_status": mdns_status,
        "lan_neighbors": lan_neighbors,
        "lan_status": lan_status,
        "next_steps": next_steps,
        "warnings": warnings,
    }, None


def cmd_pair(args, settings: Settings) -> Tuple[Dict[str, Any], Optional[AdbClient]]:
    target = _resolve_cli_target(settings, getattr(args, "target", None))
    code = (getattr(args, "code", None) or "").strip()
    if not code:
        raise UsageError(
            "pair requires --code CODE",
            hint="use the pairing code shown in Android 11+ Wireless debugging",
        )
    adb = find_adb(settings.adb)
    res = run_process([adb, "pair", target, code], timeout=20)
    combined = ((res.stdout or "") + "\n" + (res.stderr or "")).replace("\r", "\n")
    output = " | ".join(line.strip() for line in combined.splitlines() if line.strip())
    lowered = output.lower()
    if res.timed_out:
        raise DeviceError(
            "pair_timeout",
            "adb pair timed out for %s" % target,
            hint="keep the Wireless debugging pairing dialog open and retry",
        )
    if (
        res.returncode != 0
        or "failed" in lowered
        or "unknown command" in lowered
        or ("success" not in lowered and "paired" not in lowered)
    ):
        raise DeviceError(
            "pair_failed",
            "adb pair %s failed: %s" % (target, output or res.short()),
            hint="check the pairing code, keep the pairing dialog open, and use adb >= 30 (platform-tools)",
        )
    return {"target": target, "paired": True, "output": output}, None


def cmd_connect(args, settings: Settings) -> Tuple[Dict[str, Any], Optional[AdbClient]]:
    target = _resolve_cli_target(settings, getattr(args, "target", None))
    adb = find_adb(settings.adb)
    res = run_process([adb, "connect", target], timeout=12)
    state = None
    deadline = time.monotonic() + min(settings.connect_timeout, 15)
    while True:
        dev_res = run_process([adb, "devices", "-l"], timeout=10)
        for dev in parse_adb_devices(dev_res.stdout):
            if dev["serial"] == target:
                state = dev["state"]
                break
        if state == "device" or time.monotonic() >= deadline:
            break
        time.sleep(0.6)
    if state != "device":
        raise DeviceError(
            "connect_failed",
            "connect %s -> state %s (%s)" % (target, state or "absent", res.short()),
            hint="check the IP/port and that network ADB is enabled; unauthorized requires accepting the device prompt",
        )
    return {
        "target": target,
        "state": state,
        "output": res.short(),
        "connect_calls": 1,
    }, None


def cmd_disconnect(args, settings: Settings) -> Tuple[Dict[str, Any], Optional[AdbClient]]:
    target = _resolve_cli_target(settings, getattr(args, "target", None))
    adb = find_adb(settings.adb)
    res = run_process([adb, "disconnect", target], timeout=10)
    return {
        "target": target,
        "output": res.short(),
        "returncode": res.returncode,
    }, None


def cmd_status(args, settings: Settings) -> Tuple[Dict[str, Any], Optional[AdbClient]]:
    with _make_client(settings) as client:
        command = (
            'echo "model=$(getprop ro.product.model)"; '
            'echo "manufacturer=$(getprop ro.product.manufacturer)"; '
            'echo "brand=$(getprop ro.product.brand)"; '
            'echo "sdk=$(getprop ro.build.version.sdk)"; '
            'echo "release=$(getprop ro.build.version.release)"; '
            'echo "abi=$(getprop ro.product.cpu.abi)"; '
            'echo "display=$(getprop ro.build.display.id)"; '
            'echo "timezone=$(getprop persist.sys.timezone)"; '
            'echo "uptime=$(cat /proc/uptime)"; '
            'echo "id=$(id)"'
        )
        res = client.shell(command, timeout=settings.command_timeout(20), retry_transport=True)
        if res.timed_out:
            raise DeviceError("timeout", "status query timed out")
        props = parse_key_values(res.stdout)
        uptime_raw = props.get("uptime", "")
        uptime_seconds = None
        if uptime_raw:
            try:
                uptime_seconds = float(uptime_raw.split()[0])
            except (ValueError, IndexError):
                pass
        package = getattr(args, "package", None)
        package_info = query_package_info(client, package) if package else None
        result = {
            "model": props.get("model", ""),
            "manufacturer": props.get("manufacturer", ""),
            "brand": props.get("brand", ""),
            "sdk": props.get("sdk", ""),
            "release": props.get("release", ""),
            "abi": props.get("abi", ""),
            "display": props.get("display", ""),
            "timezone": props.get("timezone", ""),
            "uptime_seconds": uptime_seconds,
            "id": props.get("id", ""),
            "root": "uid=0" in props.get("id", ""),
            "device": _device_dict(client),
        }
        if package_info is not None:
            result["package"] = package
            result["package_info"] = package_info
        return result, client


def cmd_shell(args, settings: Settings) -> Tuple[Dict[str, Any], Optional[AdbClient]]:
    parts = getattr(args, "shell_command", None) or []
    command = " ".join(parts).strip() if isinstance(parts, list) else str(parts).strip()
    if not command:
        raise UsageError("shell command is empty")
    with _make_client(settings) as client:
        timeout = settings.command_timeout(60)
        res = client.shell(command, timeout=timeout)
        if res.timed_out:
            raise DeviceError("timeout", "shell command timed out after %ss" % timeout)
        return {
            "command": command,
            "stdout": res.stdout,
            "stderr": res.stderr,
            "returncode": res.returncode,
            "timed_out": res.timed_out,
            "elapsed_ms": res.duration_ms,
        }, client


def cmd_logcat(args, settings: Settings) -> Tuple[Dict[str, Any], Optional[AdbClient]]:
    grep = getattr(args, "grep", None)
    max_lines = getattr(args, "max_lines", None)
    out_path = getattr(args, "out", None)
    duration = float(getattr(args, "duration", 0) or 0)
    sleep_seconds = None
    if max_lines is None:
        max_lines = 500
    if max_lines <= 0:
        max_lines = 500
    with _make_client(settings) as client:
        if duration > 0:
            sleep_seconds = max(1, int(round(duration)))
            command = "logcat -v time & p=$!; sleep %d; kill $p 2>/dev/null; wait $p 2>/dev/null" % sleep_seconds
            raw = client.shell(command, timeout=sleep_seconds + 15)
            if raw.timed_out:
                raise DeviceError("timeout", "logcat timed stream timed out")
            if raw.returncode != 0 and not raw.stdout.strip():
                raise DeviceError("logcat_failed", "logcat failed: %s" % raw.short())
            mode = "follow"
        else:
            raw = client.run_device(
                ["logcat", "-d", "-v", "time"],
                timeout=settings.command_timeout(30),
                retry_transport=True,
            )
            if raw.timed_out:
                raise DeviceError("timeout", "logcat snapshot timed out")
            if raw.returncode != 0 and not raw.stdout.strip():
                raise DeviceError("logcat_failed", "logcat failed: %s" % raw.short())
            mode = "snapshot"
        text = (raw.stdout or "").replace("\r\n", "\n").replace("\r", "\n")
        lines = text.splitlines()
        pattern = None
        if grep:
            try:
                pattern = re.compile(grep)
            except re.error as exc:
                raise UsageError("invalid --grep regex: %s" % exc)
            lines = [line for line in lines if pattern.search(line)]
        total = len(lines)
        returned = lines[-max_lines:] if total > max_lines else lines
        truncated = total > len(returned)
        result: Dict[str, Any] = {
            "mode": mode,
            "grep": grep,
            "lines_total": total,
            "lines_returned": len(returned),
            "truncated": truncated,
            "text": "\n".join(returned),
            "duration_seconds": sleep_seconds if mode == "follow" else None,
        }
        if out_path:
            local = os.path.abspath(os.path.expanduser(out_path))
            ensure_parent_dir(local)
            with open(local, "w", encoding="utf-8", newline="\n") as f:
                f.write("\n".join(lines))
                if lines:
                    f.write("\n")
            result["path"] = local
            result["bytes_written"] = os.path.getsize(local)
        return result, client


def cmd_screenshot(args, settings: Settings) -> Tuple[Dict[str, Any], Optional[AdbClient]]:
    local = os.path.abspath(os.path.expanduser(getattr(args, "path")))
    ensure_parent_dir(local)
    with _make_client(settings) as client:
        remote = "/data/local/tmp/adbkit-shot-%s.png" % client.run_id
        attempts: List[Dict[str, Any]] = []
        mode_used = None
        try:
            cmd = client.shell("screencap -p %s" % remote, timeout=20)
            remote_ok = (not cmd.timed_out) and cmd.returncode == 0
            if remote_ok:
                try:
                    pulled = pull_file(client, remote, local, timeout=30, verify=False)
                    attempts.append({"mode": "remote-png", "ok": True, "ms": pulled["elapsed_ms"]})
                    dims = parse_png_dimensions(local) if os.path.isfile(local) else None
                    if dims:
                        mode_used = "remote-png"
                except TransferError as exc:
                    attempts.append({"mode": "remote-png", "ok": False, "output": exc.message})
            else:
                attempts.append({"mode": "remote-png", "ok": False, "output": cmd.short()})
            if mode_used is None:
                if os.path.isfile(local):
                    try:
                        os.unlink(local)
                    except OSError:
                        pass
                stream = run_process_to_file(
                    [client.adb_path, "-s", client.serial or "", "exec-out", "screencap", "-p"],
                    local,
                    timeout=20,
                )
                dims = parse_png_dimensions(local) if os.path.isfile(local) else None
                attempts.append(
                    {"mode": "exec-out", "ok": bool(dims), "ms": stream.duration_ms, "output": stream.short(200)}
                )
                if dims:
                    mode_used = "exec-out"
            dims = parse_png_dimensions(local) if os.path.isfile(local) else None
            if not dims:
                if os.path.isfile(local):
                    try:
                        os.unlink(local)
                    except OSError:
                        pass
                raise TransferError(
                    "screenshot_failed",
                    "screencap did not produce a valid PNG: %s"
                    % "; ".join("%s=%s" % (a["mode"], a.get("ok")) for a in attempts),
                    hint="check that the screen is on and screencap is available",
                )
            width, height = dims
            return {
                "path": local,
                "bytes": os.path.getsize(local),
                "width": width,
                "height": height,
                "mode_used": mode_used,
                "attempts": attempts,
            }, client
        finally:
            try:
                client.shell("rm -f %s" % remote, timeout=8)
            except Exception:
                pass


def cmd_push(args, settings: Settings) -> Tuple[Dict[str, Any], Optional[AdbClient]]:
    with _make_client(settings) as client:
        timeout = settings.command_timeout(120)
        chunk_timeout = float(getattr(args, "chunk_timeout", None) or settings.profile.get("chunk_timeout", 30))
        result = push_file(
            client,
            getattr(args, "local"),
            getattr(args, "remote"),
            mode=settings.transfer_mode,
            chunk_size=settings.chunk_size,
            hash_algo=settings.hash_algo,
            timeout=timeout,
            chunk_timeout=chunk_timeout,
            verify=not getattr(args, "no_verify", False),
            warnings=client.warnings,
        )
        return result, client


def cmd_pull(args, settings: Settings) -> Tuple[Dict[str, Any], Optional[AdbClient]]:
    with _make_client(settings) as client:
        timeout = settings.command_timeout(120)
        hash_algo = settings.hash_algo if getattr(args, "verify_hash", False) else None
        result = pull_file(
            client,
            getattr(args, "remote"),
            getattr(args, "local"),
            timeout=timeout,
            verify=not getattr(args, "no_verify", False),
            hash_algo=hash_algo,
            warnings=client.warnings,
        )
        return result, client


def cmd_write(args, settings: Settings) -> Tuple[Dict[str, Any], Optional[AdbClient]]:
    content = getattr(args, "content", None)
    file_path = getattr(args, "file", None)
    if content is None and file_path is None:
        raise UsageError("write requires --content TEXT or --file PATH")
    if content is not None and file_path is not None:
        raise UsageError("write accepts only one of --content or --file")
    if file_path is not None:
        path = os.path.abspath(os.path.expanduser(file_path))
        if not os.path.isfile(path):
            raise TransferError("local_not_found", "local file not found: %s" % file_path)
        with open(path, "rb") as f:
            data = f.read()
    else:
        data = str(content).encode("utf-8")
    with _make_client(settings) as client:
        timeout = settings.command_timeout(30)
        result = write_remote_bytes(
            client,
            getattr(args, "remote"),
            data,
            chunk_size=settings.chunk_size,
            hash_algo=settings.hash_algo,
            timeout=timeout,
            verify=not getattr(args, "no_verify", False),
            warnings=client.warnings,
        )
        return result, client


def cmd_install(args, settings: Settings) -> Tuple[Dict[str, Any], Optional[AdbClient]]:
    with _make_client(settings) as client:
        timeout = settings.command_timeout(120)
        install_timeout = float(getattr(args, "install_timeout", None) or 180)
        chunk_timeout = float(getattr(args, "chunk_timeout", None) or settings.profile.get("chunk_timeout", 30))
        package = getattr(args, "package", None)
        require_signer = getattr(args, "require_signer", None) or settings.require_signer
        require_model = getattr(args, "require_model", None) or settings.require_model
        max_bytes = getattr(args, "max_bytes", None)
        if max_bytes is None:
            max_bytes = settings.max_bytes
        forbid_debug = bool(getattr(args, "forbid_debug", False) or settings.forbid_debug)
        apksigner_path = getattr(args, "apksigner", None) or settings.apksigner
        aapt_path = getattr(args, "aapt", None) or settings.aapt
        result = install_apk(
            client,
            getattr(args, "apk"),
            package=package,
            require_signer=require_signer,
            forbid_debug=forbid_debug,
            require_model=require_model,
            max_bytes=int(max_bytes) if max_bytes is not None else None,
            transfer_mode=settings.transfer_mode,
            chunk_size=settings.chunk_size,
            hash_algo=settings.hash_algo,
            timeout=timeout,
            install_timeout=install_timeout,
            chunk_timeout=chunk_timeout,
            dry_run=bool(getattr(args, "dry_run", False)),
            apksigner_path=apksigner_path,
            aapt_path=aapt_path,
            warnings=client.warnings,
        )
        return result, client


def cmd_metrics(args, settings: Settings) -> Tuple[Dict[str, Any], Optional[AdbClient]]:
    with _make_client(settings) as client:
        command = (
            "echo @@UPTIME@@; cat /proc/uptime; "
            "echo @@LOAD@@; cat /proc/loadavg; "
            "echo @@MEM@@; cat /proc/meminfo; "
            "echo @@DF@@; df /data 2>/dev/null; "
            "echo @@BATTERY@@; dumpsys battery 2>/dev/null; "
            "echo @@TEMP@@; cat /sys/class/thermal/thermal_zone0/temp 2>/dev/null"
        )
        res = client.shell(command, timeout=settings.command_timeout(25), retry_transport=True)
        if res.timed_out:
            raise DeviceError("timeout", "metrics query timed out")
        sections: Dict[str, List[str]] = {}
        current = None
        for line in res.stdout.splitlines():
            stripped = line.strip()
            if stripped in ("@@UPTIME@@", "@@LOAD@@", "@@MEM@@", "@@DF@@", "@@BATTERY@@", "@@TEMP@@"):
                current = stripped.strip("@")
                sections[current] = []
            elif current is not None:
                sections[current].append(line)
        uptime_text = " ".join(sections.get("UPTIME", [])).strip()
        uptime_seconds = None
        if uptime_text:
            try:
                uptime_seconds = float(uptime_text.split()[0])
            except (ValueError, IndexError):
                pass
        load_text = " ".join(sections.get("LOAD", [])).strip()
        load = []
        try:
            load = [float(x) for x in load_text.split()[:3]]
        except ValueError:
            pass
        mem_raw = "\n".join(sections.get("MEM", []))
        mem = parse_meminfo(mem_raw)
        df_raw = "\n".join(sections.get("DF", []))
        battery_raw = "\n".join(sections.get("BATTERY", []))
        temp_raw = " ".join(sections.get("TEMP", [])).strip()
        temp_c = None
        if temp_raw:
            try:
                raw_temp = int(temp_raw.split()[0])
                temp_c = raw_temp / 1000.0 if raw_temp > 1000 else float(raw_temp)
            except (ValueError, IndexError):
                pass
        available_kb = mem.get("MemAvailable")
        if available_kb is None:
            available_kb = (mem.get("MemFree") or 0) + (mem.get("Buffers") or 0) + (mem.get("Cached") or 0)
        battery = parse_battery(battery_raw)
        result: Dict[str, Any] = {
            "uptime_seconds": uptime_seconds,
            "loadavg": load if load else load_text or None,
            "memory": {
                "total_kb": mem.get("MemTotal"),
                "free_kb": mem.get("MemFree"),
                "available_kb": available_kb,
                "available_note": "MemAvailable" if mem.get("MemAvailable") is not None else "MemFree+Buffers+Cached estimate",
                "buffers_kb": mem.get("Buffers"),
                "cached_kb": mem.get("Cached"),
            },
            "data_storage": parse_df(df_raw),
            "battery": battery,
            "thermal_zone0_c": temp_c,
            "device": _device_dict(client),
        }
        package = getattr(args, "package", None)
        if package:
            mem_res = client.shell("dumpsys meminfo %s 2>/dev/null" % package, timeout=20)
            interesting = []
            for line in mem_res.stdout.splitlines():
                if re.search(r"TOTAL|Java Heap|Native Heap|Graphics|Views|Activities", line):
                    interesting.append(line.strip())
            result["package"] = package
            result["package_meminfo"] = interesting[:20]
        return result, client


# ---------------- parser / dispatch ----------------


def _add_common(parser: argparse.ArgumentParser, suppress: bool) -> None:
    d = argparse.SUPPRESS if suppress else None
    b = argparse.SUPPRESS if suppress else False
    parser.add_argument("--serial", default=d, help="ADB serial or host:port (overrides profile/env)")
    parser.add_argument("--ip", default=d, help="network ADB host/IP (port defaults to 5555)")
    parser.add_argument("--port", type=int, default=d, help="network ADB port (default 5555)")
    parser.add_argument("--profile", default=d, help="profile name from profiles.json / profiles.local.json")
    parser.add_argument("--adb", default=d, help="path to adb executable")
    parser.add_argument("--json", action="store_true", default=b, help="emit machine-readable JSON")
    parser.add_argument("--verbose", action="store_true", default=b, help="verbose diagnostics on stderr")
    parser.add_argument("--keep", action="store_true", default=b, help="do not disconnect a connection created by this run")
    parser.add_argument("--no-heartbeat", action="store_true", default=b, help="do not open a persistent heartbeat shell")
    parser.add_argument("--connect-timeout", type=int, default=d, help="seconds to wait for device authorization/connection")
    parser.add_argument("--heartbeat-interval", type=int, default=d, help="heartbeat interval seconds (default 15)")
    parser.add_argument("--heartbeat-path", default=d, help="device-side heartbeat touch file (default /data/local/tmp/adbkit_hb)")
    parser.add_argument("--chunk-size", type=int, default=d, help="chunked transfer size in bytes (default 122880)")
    parser.add_argument("--hash", choices=["md5", "sha256"], default=d, help="hash algorithm for transfer verification")
    parser.add_argument("--transfer-mode", choices=["auto", "native", "chunked"], default=d, help="push/install transfer mode")
    parser.add_argument("--timeout", type=float, default=d, help="command timeout seconds")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="adbkit",
        description="Reusable ADB session, verified file transfer and APK install toolkit.",
    )
    _add_common(parser, suppress=False)
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")
    common = argparse.ArgumentParser(add_help=False)
    _add_common(common, suppress=True)

    p_devices = sub.add_parser("devices", parents=[common], help="list connected ADB devices")
    p_devices.set_defaults(handler=cmd_devices, needs_device=False)

    p_discover = sub.add_parser(
        "discover",
        parents=[common],
        help="fast local discovery: connected devices, mDNS services, LAN neighbor cache (no port scan)",
    )
    p_discover.add_argument("--no-mdns", action="store_true", help="skip `adb mdns services`")
    p_discover.add_argument("--no-lan", action="store_true", help="skip the local ARP/neighbor cache")
    p_discover.set_defaults(handler=cmd_discover, needs_device=False)

    p_pair = sub.add_parser("pair", parents=[common], help="pair a device for Android 11+ wireless debugging")
    p_pair.add_argument("target", nargs="?", help="host:pairing_port shown in the pairing dialog")
    p_pair.add_argument("--code", help="pairing code shown on the device (required)")
    p_pair.set_defaults(handler=cmd_pair, needs_device=False)

    p_connect = sub.add_parser("connect", parents=[common], help="connect a network ADB target")
    p_connect.add_argument("target", nargs="?", help="serial or host:port (optional with --serial/--ip/profile)")
    p_connect.set_defaults(handler=cmd_connect, needs_device=False)

    p_disconnect = sub.add_parser("disconnect", parents=[common], help="disconnect a network ADB target")
    p_disconnect.add_argument("target", nargs="?", help="serial or host:port (optional with --serial/--ip/profile)")
    p_disconnect.set_defaults(handler=cmd_disconnect, needs_device=False)

    p_status = sub.add_parser("status", parents=[common], help="device properties and optional package info")
    p_status.add_argument("--package", help="also query dumpsys package info for this package")
    p_status.set_defaults(handler=cmd_status, needs_device=True)

    p_shell = sub.add_parser("shell", parents=[common], help="run a device shell command")
    p_shell.add_argument("shell_command", nargs="+", metavar="COMMAND", help="shell command (quote it if it contains spaces/operators)")
    p_shell.set_defaults(handler=cmd_shell, needs_device=True)

    p_logcat = sub.add_parser("logcat", parents=[common], help="logcat snapshot or timed stream")
    p_logcat.add_argument("--grep", help="host-side regex filter")
    p_logcat.add_argument("--max-lines", type=int, default=500, help="max lines returned in result (default 500)")
    p_logcat.add_argument("--out", help="write filtered lines to a local file")
    p_logcat.add_argument("--duration", type=float, default=0, help="stream for N seconds instead of snapshot")
    p_logcat.set_defaults(handler=cmd_logcat, needs_device=True)

    p_shot = sub.add_parser("screenshot", parents=[common], help="capture a PNG screenshot")
    p_shot.add_argument("path", help="local output PNG path")
    p_shot.set_defaults(handler=cmd_screenshot, needs_device=True)

    p_push = sub.add_parser("push", parents=[common], help="push a file with size/hash verification")
    p_push.add_argument("local", help="local file")
    p_push.add_argument("remote", help="remote file path")
    p_push.add_argument("--chunk-timeout", type=float, default=None, help="timeout per chunk seconds")
    p_push.add_argument("--no-verify", action="store_true", help="skip remote size/hash verification")
    p_push.set_defaults(handler=cmd_push, needs_device=True)

    p_pull = sub.add_parser("pull", parents=[common], help="pull a file (native pull or exec-out fallback)")
    p_pull.add_argument("remote", help="remote file path")
    p_pull.add_argument("local", help="local output path")
    p_pull.add_argument("--verify-hash", action="store_true", help="also verify remote/local hash using --hash")
    p_pull.add_argument("--no-verify", action="store_true", help="skip remote size/hash verification")
    p_pull.set_defaults(handler=cmd_pull, needs_device=True)

    p_write = sub.add_parser("write", parents=[common], help="write a file remotely in place (preserves owner/mode)")
    p_write.add_argument("remote", help="remote file path")
    p_write.add_argument("--content", help="literal UTF-8 content")
    p_write.add_argument("--file", help="local file to upload as content")
    p_write.add_argument("--no-verify", action="store_true", help="skip remote size/hash verification")
    p_write.set_defaults(handler=cmd_write, needs_device=True)

    p_install = sub.add_parser("install", parents=[common], help="verify and install an APK with -r")
    p_install.add_argument("apk", help="local APK path")
    p_install.add_argument("--package", help="package name override (otherwise parsed with aapt/aapt2)")
    p_install.add_argument("--require-signer", help="require APK signer SHA-256 (colons optional)")
    p_install.add_argument("--forbid-debug", action="store_true", help="reject APKs signed with CN=Android Debug")
    p_install.add_argument("--require-model", help="require exact ro.product.model before installing")
    p_install.add_argument("--max-bytes", type=int, default=None, help="reject APK larger than this many bytes")
    p_install.add_argument("--dry-run", action="store_true", help="inspect and preflight only, do not transfer/install")
    p_install.add_argument("--install-timeout", type=float, default=180, help="pm install timeout seconds")
    p_install.add_argument("--chunk-timeout", type=float, default=None, help="timeout per chunk seconds")
    p_install.add_argument("--apksigner", help="path to apksigner(.bat)")
    p_install.add_argument("--aapt", help="path to aapt/aapt2")
    p_install.set_defaults(handler=cmd_install, needs_device=True)

    p_metrics = sub.add_parser("metrics", parents=[common], help="compact device health snapshot")
    p_metrics.add_argument("--package", help="optional package for meminfo excerpt")
    p_metrics.set_defaults(handler=cmd_metrics, needs_device=True)

    p_version = sub.add_parser("version", parents=[common], help="print adbkit version")
    p_version.set_defaults(handler=lambda a, s: ({"version": __version__}, None), needs_device=False)
    return parser


def _print_text(command: str, result: Dict[str, Any], client: Optional[AdbClient]) -> None:
    if command == "devices":
        for dev in result.get("devices", []):
            print("%s\t%s\t%s" % (dev.get("serial"), dev.get("state"), dev.get("details", "")))
        if not result.get("devices"):
            print("no devices")
        return
    if command == "discover":
        print("connected:")
        for dev in result.get("connected", []):
            print("  %s\t%s\t%s" % (dev.get("serial"), dev.get("state"), dev.get("details", "")))
        if not result.get("connected"):
            print("  (none)")
        print("mdns (%s):" % result.get("mdns_status"))
        for svc in result.get("mdns", []):
            print("  %s\t%s\t%s" % (svc.get("name"), svc.get("service"), svc.get("target")))
        print("lan neighbors (%s):" % result.get("lan_status"))
        for item in result.get("lan_neighbors", []):
            print(
                "  %s\t%s\t%s\t%s"
                % (item.get("ip"), item.get("mac"), item.get("iface", ""), item.get("state", ""))
            )
        for step in result.get("next_steps", []):
            print("next: %s" % step)
        return
    if command == "pair":
        print("paired=%s target=%s" % (result.get("paired"), result.get("target")))
        if result.get("output"):
            print(result["output"])
        return
    if command == "status":
        for key in ("model", "manufacturer", "brand", "sdk", "release", "abi", "display", "timezone", "id"):
            if result.get(key) not in (None, ""):
                print("%s=%s" % (key, result[key]))
        if result.get("uptime_seconds") is not None:
            print("uptime_seconds=%s" % result["uptime_seconds"])
        print("root=%s" % result.get("root"))
        if result.get("package_info"):
            print("package=%s %s" % (result.get("package"), result["package_info"]))
        return
    if command == "shell":
        if result.get("stdout"):
            print(result["stdout"], end="" if result["stdout"].endswith("\n") else "\n")
        if result.get("stderr"):
            print(result["stderr"], file=sys.stderr, end="" if result["stderr"].endswith("\n") else "\n")
        if result.get("returncode") not in (0, None):
            print("returncode=%s" % result["returncode"])
        return
    if command == "logcat":
        if result.get("text"):
            print(result["text"])
        print(
            "mode=%s lines=%s returned=%s truncated=%s%s"
            % (
                result.get("mode"),
                result.get("lines_total"),
                result.get("lines_returned"),
                result.get("truncated"),
                " path=%s" % result["path"] if result.get("path") else "",
            ),
            file=sys.stderr,
        )
        return
    if command == "screenshot":
        print(
            "screenshot=%s bytes=%s size=%sx%s mode=%s"
            % (
                result.get("path"),
                result.get("bytes"),
                result.get("width"),
                result.get("height"),
                result.get("mode_used"),
            )
        )
        return
    if command in ("push", "pull", "write", "install"):
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    if command == "metrics":
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    print(json.dumps(result, ensure_ascii=False, indent=2))


def main(argv: Optional[List[str]] = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    command = args.command
    if not command:
        parser.print_help()
        sys.exit(2)
    started_at = utc_now()
    started_mono = time.monotonic()
    client: Optional[AdbClient] = None
    device_info = None
    warnings: List[str] = []
    result: Any = None
    error_obj = None
    success = False
    try:
        settings = Settings(args)
        handler = args.handler
        result, client = handler(args, settings)
        device_info = _device_dict(client) if client is not None else None
        success = True
    except AdbKitError as exc:
        error_obj = exc.to_dict()
        if _get(args, "verbose", False):
            import traceback

            traceback.print_exc()
    except KeyboardInterrupt:
        error_obj = {"type": "interrupted", "message": "interrupted by user"}
    except Exception as exc:  # pragma: no cover - defensive CLI boundary
        error_obj = {"type": "internal_error", "message": "%s: %s" % (type(exc).__name__, exc)}
        if _get(args, "verbose", False):
            import traceback

            traceback.print_exc()
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:
                pass
        warnings = _warnings(client, result if isinstance(result, dict) else None)
    ended_at = utc_now()
    elapsed_ms = int((time.monotonic() - started_mono) * 1000)
    envelope = {
        "tool": "adbkit",
        "version": __version__,
        "command": command,
        "success": success,
        "started_at": started_at,
        "ended_at": ended_at,
        "elapsed_ms": elapsed_ms,
        "device": device_info,
        "result": result,
        "warnings": warnings,
        "error": error_obj,
    }
    json_mode = bool(_get(args, "json", False))
    if json_mode:
        print_json(envelope)
    else:
        if success:
            _print_text(command, result if isinstance(result, dict) else {}, client)
            for w in warnings:
                print("warning: %s" % w, file=sys.stderr)
        else:
            if error_obj:
                msg = "%s: %s" % (error_obj.get("type"), error_obj.get("message"))
                if error_obj.get("hint"):
                    msg += "\nhint: %s" % error_obj["hint"]
                print(msg, file=sys.stderr)
        if command == "shell" and success:
            for w in warnings:
                print("warning: %s" % w, file=sys.stderr)
    if success:
        exit_code = 0
    elif error_obj and error_obj.get("type") == "usage":
        exit_code = 2
    else:
        exit_code = 1
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
