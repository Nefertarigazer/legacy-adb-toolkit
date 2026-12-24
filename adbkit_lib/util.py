"""Shared helpers: quoting, hashing, parsing and result formatting."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple


PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def sh_quote(value: str) -> str:
    """Quote one argument for a POSIX/Android sh shell."""
    if value == "":
        return "''"
    return "'" + value.replace("'", "'\\''") + "'"


def hash_file(path: str, algo: str = "md5", block_size: int = 1024 * 1024) -> str:
    algo = algo.lower()
    if algo not in ("md5", "sha256"):
        raise ValueError("unsupported hash algorithm: %s" % algo)
    h = hashlib.new(algo)
    with open(path, "rb") as f:
        while True:
            block = f.read(block_size)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


def hash_bytes(data: bytes, algo: str = "md5") -> str:
    h = hashlib.new(algo.lower())
    h.update(data)
    return h.hexdigest()


def normalize_digest(value: Optional[str]) -> str:
    return (value or "").replace(":", "").strip().lower()


def parse_adb_devices(text: str) -> List[Dict[str, Any]]:
    """Parse `adb devices -l` output into [{serial, state, details}]."""
    devices: List[Dict[str, Any]] = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("List of devices") or line.startswith("* daemon"):
            continue
        m = re.match(r"^(\S+)\s+(\S+)(?:\s+(.*))?$", line)
        if not m:
            continue
        serial, state, details = m.group(1), m.group(2), (m.group(3) or "").strip()
        if state == "no" and details.startswith("permissions"):
            state = "no permissions"
        devices.append({"serial": serial, "state": state, "details": details})
    return devices


def parse_adb_mdns(text: str) -> List[Dict[str, Any]]:
    """Parse `adb mdns services` output into [{name, service, host, port, target}]."""
    services: List[Dict[str, Any]] = []
    for raw in (text or "").replace("\r", "").splitlines():
        line = raw.strip()
        if not line:
            continue
        lower = line.lower()
        if lower.startswith("list of discovered") or lower.startswith("* daemon"):
            continue
        tabs = [part.strip() for part in line.split("\t") if part.strip()]
        if len(tabs) >= 3:
            name, service, address = tabs[0], tabs[1], tabs[2]
        else:
            m = re.match(r"^(\S+)\s+(\S+)\s+(\S+:\d+)$", line)
            if not m:
                continue
            name, service, address = m.group(1), m.group(2), m.group(3)
        if ":" not in address:
            continue
        host, port_text = address.rsplit(":", 1)
        try:
            port = int(port_text)
        except ValueError:
            continue
        if not host or port <= 0:
            continue
        services.append(
            {
                "name": name,
                "service": service,
                "host": host,
                "port": port,
                "target": "%s:%d" % (host, port),
            }
        )
    return services


_MAC_PATTERN = re.compile(r"\b([0-9a-fA-F]{2}(?:[:-][0-9a-fA-F]{2}){5})\b")
_IPV4_PATTERN = re.compile(r"(\d{1,3}(?:\.\d{1,3}){3})")
_NEIGHBOR_STATES = {
    "reachable",
    "stale",
    "delay",
    "probe",
    "permanent",
    "failed",
    "incomplete",
    "none",
    "noarp",
}


def parse_neighbors(text: str) -> List[Dict[str, Any]]:
    """Parse OS ARP/neighbor cache output (Windows `arp -a`, Linux `ip neigh`, BSD/macOS `arp -an`)."""
    neighbors: List[Dict[str, Any]] = []
    seen = set()
    current_iface = ""
    for raw in (text or "").replace("\r", "").splitlines():
        line = raw.strip()
        if not line:
            continue
        header = re.match(r"^(?:Interface|接口):\s*(\d{1,3}(?:\.\d{1,3}){3})", line)
        if header:
            current_iface = header.group(1)
            continue
        ip_match = _IPV4_PATTERN.search(line)
        mac_match = _MAC_PATTERN.search(line)
        if not ip_match or not mac_match:
            continue
        ip = ip_match.group(1)
        octets = [int(part) for part in ip.split(".")]
        if any(part > 255 for part in octets) or octets[0] >= 224:
            continue
        mac = ":".join(mac_match.group(1).replace("-", ":").lower().split(":"))
        if mac in ("00:00:00:00:00:00", "ff:ff:ff:ff:ff:ff"):
            continue
        iface = current_iface
        iface_match = re.search(r"\b(?:on|dev)\s+(\S+)", line)
        if iface_match:
            iface = iface_match.group(1)
        state = ""
        win_state = re.search(r"\b(dynamic|static|动态|静态)\b", line)
        if win_state:
            token = win_state.group(1).lower()
            state = {"动态": "dynamic", "静态": "static"}.get(token, token)
        else:
            tokens = line.split()
            if tokens and tokens[-1].lower() in _NEIGHBOR_STATES:
                state = tokens[-1].lower()
        key = (ip, mac)
        if key in seen:
            continue
        seen.add(key)
        neighbors.append({"ip": ip, "mac": mac, "iface": iface, "state": state})
    return neighbors


def parse_ls_size(text: str) -> Optional[int]:
    """Extract a file size from common Android `ls -l` formats."""
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        # Old Android/toybox formats: mode owner group SIZE 2026-12-24 13:54 name
        m = re.search(
            r"(?:^|\s)(\d+)\s+(?:\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}|[A-Z][a-z]{2}\s+\d+\s+[\d:]+)",
            line,
        )
        if m:
            return int(m.group(1))
        # GNU/BSD ls formats with link count before owner/group.
        m = re.search(
            r"^[dlcbps-][rwxstST-]{9}[+@.]?\s+\d+\s+\S+\s+\S+\s+(\d+)\s+"
            r"(?:\d{4}-\d{2}-\d{2}|[A-Z][a-z]{2}\s+\d+)",
            line,
        )
        if m:
            return int(m.group(1))
    return None


def parse_md5(text: str) -> Optional[str]:
    m = re.search(r"\b([0-9a-fA-F]{32})\b", text or "")
    return m.group(1).lower() if m else None


def parse_sha256(text: str) -> Optional[str]:
    m = re.search(r"\b([0-9a-fA-F]{64})\b", text or "")
    return m.group(1).lower() if m else None


def parse_key_values(text: str) -> Dict[str, str]:
    result: Dict[str, str] = {}
    for raw in (text or "").replace("\r", "").splitlines():
        if "=" not in raw:
            continue
        key, value = raw.split("=", 1)
        key = key.strip()
        if key:
            result[key] = value.strip()
    return result


def parse_package_info(text: str) -> Dict[str, str]:
    """Parse selected dumpsys package key=value lines."""
    wanted = (
        "versionName",
        "versionCode",
        "lastUpdateTime",
        "firstInstallTime",
        "codePath",
        "resourcePath",
    )
    result: Dict[str, str] = {}
    for raw in (text or "").replace("\r", "").splitlines():
        line = raw.strip()
        for key in wanted:
            prefix = key + "="
            if line.startswith(prefix):
                value = line[len(prefix):].strip()
                if key == "versionCode":
                    m = re.match(r"(\S+)", value)
                    if m:
                        value = m.group(1)
                result[key] = value
    return result


def parse_png_dimensions(path_or_bytes) -> Optional[Tuple[int, int]]:
    if isinstance(path_or_bytes, (bytes, bytearray)):
        data = bytes(path_or_bytes[:32])
    else:
        with open(path_or_bytes, "rb") as f:
            data = f.read(32)
    if len(data) < 24 or not data.startswith(PNG_SIGNATURE) or data[12:16] != b"IHDR":
        return None
    width = int.from_bytes(data[16:20], "big")
    height = int.from_bytes(data[20:24], "big")
    return width, height


def parse_battery(text: str) -> Dict[str, Any]:
    data: Dict[str, Any] = {}
    for raw in (text or "").replace("\r", "").splitlines():
        line = raw.strip()
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip().lower()
        value = value.strip()
        if key in ("level", "scale", "temperature", "voltage", "status", "health", "plugged"):
            try:
                data[key] = int(value)
            except ValueError:
                data[key] = value
    return data


def parse_meminfo(text: str) -> Dict[str, int]:
    result: Dict[str, int] = {}
    for raw in (text or "").replace("\r", "").splitlines():
        m = re.match(r"^(\w+):\s+(\d+)", raw.strip())
        if m:
            result[m.group(1)] = int(m.group(2))
    return result


def _size_to_bytes(token: str) -> Optional[int]:
    m = re.match(r"^(\d+(?:\.\d+)?)([KMGTP]?)$", token.strip(), re.IGNORECASE)
    if not m:
        return None
    value = float(m.group(1))
    unit = m.group(2).upper()
    multiplier = {"": 1024, "K": 1024, "M": 1024 ** 2, "G": 1024 ** 3, "T": 1024 ** 4, "P": 1024 ** 5}[unit]
    return int(value * multiplier)


def parse_df(text: str) -> Dict[str, Any]:
    lines = [line.strip() for line in (text or "").replace("\r", "").splitlines() if line.strip()]
    out: Dict[str, Any] = {"raw": " | ".join(lines)}
    for line in lines:
        if line.startswith("Filesystem"):
            continue
        parts = line.split()
        if len(parts) < 4:
            continue
        sizes: List[int] = []
        for token in parts[1:]:
            if token.endswith("%"):
                continue
            value = _size_to_bytes(token)
            if value is not None:
                sizes.append(value)
            if len(sizes) == 3:
                break
        if len(sizes) == 3:
            out["total_bytes"] = sizes[0]
            out["used_bytes"] = sizes[1]
            out["free_bytes"] = sizes[2]
            out["total_kb"] = sizes[0] // 1024
            out["used_kb"] = sizes[1] // 1024
            out["free_kb"] = sizes[2] // 1024
            break
    return out


def ensure_parent_dir(path: str) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)


def find_existing(candidates: Iterable[Optional[str]]) -> Optional[str]:
    for path in candidates:
        if not path:
            continue
        path = os.path.expanduser(str(path))
        if os.path.isfile(path):
            return os.path.abspath(path)
    return None


def safe_excerpt(text: Optional[str], limit: int = 600) -> str:
    value = (text or "").strip().replace("\r", "")
    if len(value) > limit:
        return value[: limit - 1] + "…"
    return value


def print_json(obj: Any) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False, indent=2) + "\n")
    sys.stdout.flush()
