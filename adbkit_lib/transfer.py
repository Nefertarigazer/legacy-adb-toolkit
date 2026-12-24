"""Verified file transfer helpers (push/pull/write)."""

from __future__ import annotations

import os
import time
from typing import Any, Dict, List, Optional

from .adb import AdbClient, run_process_to_file
from .errors import TransferError
from .util import (
    ensure_parent_dir,
    hash_file,
    parse_ls_size,
    parse_md5,
    parse_sha256,
    sh_quote,
)


def _digest_parser(algo: str):
    return parse_sha256 if algo.lower() == "sha256" else parse_md5


def remote_file_size(session: AdbClient, remote_path: str, timeout: float = 15) -> Optional[int]:
    result = session.shell("ls -l %s" % sh_quote(remote_path), timeout=timeout)
    if result.timed_out:
        raise TransferError("timeout", "ls -l timed out for %s" % remote_path)
    size = parse_ls_size(result.stdout + "\n" + result.stderr)
    return size


def remote_hash(
    session: AdbClient,
    remote_path: str,
    algo: str = "md5",
    timeout: float = 30,
) -> Optional[str]:
    algo = algo.lower()
    q = sh_quote(remote_path)
    if algo == "md5":
        command = (
            "if command -v md5sum >/dev/null 2>&1; then md5sum %s; "
            "elif command -v md5 >/dev/null 2>&1; then md5 %s; "
            "else echo __ADBKIT_NO_HASH__; fi" % (q, q)
        )
        parser = parse_md5
    elif algo == "sha256":
        command = (
            "if command -v sha256sum >/dev/null 2>&1; then sha256sum %s; "
            "elif command -v sha256 >/dev/null 2>&1; then sha256 %s; "
            "else echo __ADBKIT_NO_HASH__; fi" % (q, q)
        )
        parser = parse_sha256
    else:
        raise TransferError("unsupported_hash", "unsupported hash algorithm: %s" % algo)
    result = session.shell(command, timeout=timeout)
    if result.timed_out:
        raise TransferError("timeout", "remote hash command timed out for %s" % remote_path)
    if "__ADBKIT_NO_HASH__" in result.stdout or "No such file" in result.stderr:
        return None
    return parser(result.stdout)


def _verify_remote(
    session: AdbClient,
    remote_path: str,
    expected_size: int,
    expected_hash: str,
    algo: str,
    verify_hash: bool = True,
    warnings: Optional[List[str]] = None,
) -> Dict[str, Any]:
    remote_size = remote_file_size(session, remote_path)
    if remote_size is None:
        raise TransferError(
            "verify_failed",
            "cannot read remote file size for %s" % remote_path,
            hint="check remote path permissions/existence",
        )
    result: Dict[str, Any] = {
        "remote_bytes": remote_size,
        "size_verified": remote_size == expected_size,
        "remote_hash": None,
        "hash_available": None,
        "hash_verified": False,
    }
    if remote_size != expected_size:
        raise TransferError(
            "verify_failed",
            "remote size %s != local size %s for %s" % (remote_size, expected_size, remote_path),
        )
    if not verify_hash:
        return result
    remote_digest = remote_hash(session, remote_path, algo)
    result["remote_hash"] = remote_digest
    if remote_digest is None:
        result["hash_available"] = False
        if warnings is not None:
            warnings.append(
                "device has no usable %s applet (or cannot read %s); size verified only"
                % (algo, remote_path)
            )
        result["hash_verified"] = False
        return result
    result["hash_available"] = True
    if remote_digest != expected_hash:
        raise TransferError(
            "verify_failed",
            "remote %s %s != local %s for %s" % (algo, remote_digest, expected_hash, remote_path),
        )
    result["hash_verified"] = True
    return result


def _push_chunked(
    session: AdbClient,
    local_path: str,
    remote_path: str,
    chunk_size: int,
    chunk_timeout: float,
    progress_cb=None,
) -> int:
    q = sh_quote(remote_path)
    total = os.path.getsize(local_path)
    prepare = session.shell(": > %s" % q, timeout=chunk_timeout)
    if prepare.timed_out or prepare.returncode != 0:
        raise TransferError(
            "transfer_failed",
            "cannot create/truncate remote file %s: %s" % (remote_path, prepare.short()),
        )
    if total == 0:
        return 0
    chunks = 0
    sent = 0
    with open(local_path, "rb") as f:
        while True:
            data = f.read(chunk_size)
            if not data:
                break
            command = "cat >> %s" % q
            result = session.exec_in(command, data, timeout=chunk_timeout)
            if result.timed_out or result.returncode != 0:
                raise TransferError(
                    "transfer_failed",
                    "exec-in chunk failed at offset %d: %s" % (sent, result.short()),
                )
            lowered = result.stderr.lower()
            if any(word in lowered for word in ("not found", "no space", "syntax error", "can't create", "denied")):
                raise TransferError(
                    "transfer_failed",
                    "exec-in chunk failed at offset %d: %s" % (sent, result.short()),
                )
            sent += len(data)
            chunks += 1
            if progress_cb:
                progress_cb(sent, total, chunks)
    return chunks


def push_file(
    session: AdbClient,
    local_path: str,
    remote_path: str,
    mode: str = "auto",
    chunk_size: int = 122880,
    hash_algo: str = "md5",
    timeout: float = 120,
    chunk_timeout: float = 30,
    verify: bool = True,
    warnings: Optional[List[str]] = None,
) -> Dict[str, Any]:
    local_abs = os.path.abspath(os.path.expanduser(local_path))
    if not os.path.isfile(local_abs):
        raise TransferError("local_not_found", "local file not found: %s" % local_path)
    if not remote_path:
        raise TransferError("usage", "remote path is empty")
    if int(chunk_size) <= 0:
        raise TransferError("usage", "chunk size must be positive")
    if mode not in ("auto", "native", "chunked"):
        raise TransferError("usage", "unsupported transfer mode: %s" % mode)
    warnings = warnings if warnings is not None else []
    size = os.path.getsize(local_abs)
    local_digest = hash_file(local_abs, hash_algo)
    started = time.monotonic()
    attempts: List[Dict[str, Any]] = []
    mode_used = None
    chunks = 0
    if mode in ("auto", "native"):
        native = session.push_native(local_abs, remote_path, timeout=timeout)
        native_ok = (not native.timed_out) and native.returncode == 0
        attempt: Dict[str, Any] = {
            "mode": "native",
            "ok": native_ok,
            "ms": native.duration_ms,
            "output": native.short(300),
        }
        if native_ok and verify:
            try:
                _verify_remote(session, remote_path, size, local_digest, hash_algo, True, warnings)
                attempt["verified"] = True
            except TransferError as exc:
                native_ok = False
                attempt["verified"] = False
                attempt["verify_error"] = exc.message
                warnings.append("native push verification failed: %s" % exc.message)
        elif native_ok:
            attempt["verified"] = False
        attempts.append(attempt)
        if native_ok:
            mode_used = "native"
        elif mode == "native":
            detail = attempt.get("verify_error") or native.short() or "unknown native push failure"
            raise TransferError(
                "transfer_failed",
                "native adb push failed: %s" % detail,
                hint="retry with --transfer-mode chunked (or auto)",
            )
        else:
            warnings.append("native adb push failed; falling back to verified chunked transfer")
    if mode_used is None:
        chunk_size = int(chunk_size)
        if mode == "auto" and chunk_size > 122880:
            # The 120 KiB chunk ceiling is the historically tested safe value on old adbd.
            pass
        try:
            chunks = _push_chunked(session, local_abs, remote_path, chunk_size, chunk_timeout)
        except TransferError:
            if session.is_network:
                warnings.append("chunked push interrupted; reconnecting once and retrying")
                session._recover_transport()
                chunks = _push_chunked(session, local_abs, remote_path, chunk_size, chunk_timeout)
            else:
                raise
        attempts.append({"mode": "chunked", "ok": True, "chunks": chunks, "chunk_size": chunk_size})
        mode_used = "chunked"
    verify_info: Dict[str, Any] = {
        "verified": False,
        "size_verified": False,
        "hash_available": None,
        "hash_verified": False,
        "remote_bytes": None,
        "remote_hash": None,
    }
    if verify:
        verify_info.update(_verify_remote(session, remote_path, size, local_digest, hash_algo, True, warnings))
        verify_info["verified"] = bool(verify_info.get("size_verified")) and (
            bool(verify_info.get("hash_verified")) or verify_info.get("hash_available") is False
        )
    verify_info.update(
        {
            "mode_used": mode_used,
            "attempts": attempts,
            "local": local_abs,
            "remote": remote_path,
            "bytes": size,
            "chunks": chunks,
            "chunk_size": chunk_size,
            "hash_algo": hash_algo,
            "local_hash": local_digest,
            "elapsed_ms": int((time.monotonic() - started) * 1000),
            "warnings": warnings,
        }
    )
    return verify_info


def pull_file(
    session: AdbClient,
    remote_path: str,
    local_path: str,
    timeout: float = 120,
    verify: bool = True,
    hash_algo: Optional[str] = None,
    warnings: Optional[List[str]] = None,
) -> Dict[str, Any]:
    if not remote_path:
        raise TransferError("usage", "remote path is empty")
    if not local_path:
        raise TransferError("usage", "local path is empty")
    warnings = warnings if warnings is not None else []
    local_abs = os.path.abspath(os.path.expanduser(local_path))
    ensure_parent_dir(local_abs)
    started = time.monotonic()
    attempts: List[Dict[str, Any]] = []
    native = session.pull_native(remote_path, local_abs, timeout=timeout)
    native_ok = (not native.timed_out) and native.returncode == 0 and os.path.isfile(local_abs)
    attempt: Dict[str, Any] = {
        "mode": "native",
        "ok": native_ok,
        "ms": native.duration_ms,
        "output": native.short(300),
    }
    attempts.append(attempt)
    mode_used = None
    if native_ok:
        # For directories adb pull succeeds on the directory; skip file-only verification there.
        if os.path.isdir(local_abs):
            mode_used = "native-dir"
        else:
            mode_used = "native"
    else:
        if os.path.isfile(local_abs):
            try:
                os.unlink(local_abs)
            except OSError:
                pass
        warnings.append("native adb pull failed; trying verified exec-out stream")
        if os.path.isdir(local_abs):
            raise TransferError(
                "transfer_failed",
                "cannot pull directory over fallback stream: %s" % native.short(),
                hint="check path and permissions; directories require native adb pull",
            )
        stream = run_process_to_file(
            [session.adb_path, "-s", session.serial or "", "exec-out", "cat", sh_quote(remote_path)],
            local_abs,
            timeout=timeout,
        )
        stream_ok = (not stream.timed_out) and stream.returncode == 0 and os.path.isfile(local_abs)
        attempts.append(
            {
                "mode": "exec-out",
                "ok": stream_ok,
                "ms": stream.duration_ms,
                "output": stream.short(300),
            }
        )
        if not stream_ok:
            try:
                if os.path.isfile(local_abs):
                    os.unlink(local_abs)
            except OSError:
                pass
            raise TransferError(
                "transfer_failed",
                "pull failed: native=%s; exec-out=%s" % (native.short(200), stream.short(200)),
                hint="check remote path/permissions; for app-private files use run-as or root shell",
            )
        mode_used = "exec-out"
    result: Dict[str, Any] = {
        "mode_used": mode_used,
        "attempts": attempts,
        "remote": remote_path,
        "local": local_abs,
        "bytes": os.path.getsize(local_abs) if os.path.isfile(local_abs) else 0,
        "verified": False,
        "size_verified": False,
        "hash_verified": False,
        "remote_bytes": None,
        "local_hash": None,
        "remote_hash": None,
        "hash_algo": hash_algo,
        "elapsed_ms": int((time.monotonic() - started) * 1000),
        "warnings": warnings,
    }
    if verify and os.path.isfile(local_abs):
        remote_size = remote_file_size(session, remote_path)
        result["remote_bytes"] = remote_size
        if remote_size is not None:
            result["size_verified"] = remote_size == result["bytes"]
            if not result["size_verified"]:
                raise TransferError(
                    "verify_failed",
                    "pulled size %s != remote size %s" % (result["bytes"], remote_size),
                )
        if hash_algo:
            local_digest = hash_file(local_abs, hash_algo)
            result["local_hash"] = local_digest
            remote_digest = remote_hash(session, remote_path, hash_algo)
            result["remote_hash"] = remote_digest
            if remote_digest is None:
                warnings.append("cannot read remote %s for verification" % hash_algo)
            elif remote_digest != local_digest:
                raise TransferError(
                    "verify_failed",
                    "pulled %s %s != remote %s" % (hash_algo, local_digest, remote_digest),
                )
            else:
                result["hash_verified"] = True
        result["verified"] = True
    return result


def write_remote_bytes(
    session: AdbClient,
    remote_path: str,
    data: bytes,
    chunk_size: int = 122880,
    hash_algo: str = "md5",
    timeout: float = 30,
    verify: bool = True,
    warnings: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Write bytes in place (`cat > path`), preserving an existing file's owner/mode."""
    if not remote_path:
        raise TransferError("usage", "remote path is empty")
    warnings = warnings if warnings is not None else []
    q = sh_quote(remote_path)
    started = time.monotonic()
    chunks = 0
    prepare = session.shell(": > %s" % q, timeout=timeout)
    if prepare.timed_out or prepare.returncode != 0:
        raise TransferError("transfer_failed", "cannot create %s: %s" % (remote_path, prepare.short()))
    if data:
        step = max(1, int(chunk_size))
        offset = 0
        while offset < len(data):
            part = data[offset:offset + step]
            res = session.exec_in("cat >> %s" % q, part, timeout=timeout)
            if res.timed_out or res.returncode != 0:
                raise TransferError(
                    "transfer_failed",
                    "write failed at offset %d: %s" % (offset, res.short()),
                )
            lowered = res.stderr.lower()
            if any(word in lowered for word in ("not found", "no space", "syntax error", "can't create", "denied")):
                raise TransferError(
                    "transfer_failed",
                    "write failed at offset %d: %s" % (offset, res.short()),
                )
            offset += len(part)
            chunks += 1
    expected_hash = hash_file_from_bytes(data, hash_algo)
    verify_info: Dict[str, Any] = {
        "verified": False,
        "size_verified": False,
        "hash_available": None,
        "hash_verified": False,
        "remote_bytes": None,
        "remote_hash": None,
    }
    if verify:
        verify_info.update(
            _verify_remote(session, remote_path, len(data), expected_hash, hash_algo, True, warnings)
        )
        verify_info["verified"] = bool(verify_info.get("size_verified")) and (
            bool(verify_info.get("hash_verified")) or verify_info.get("hash_available") is False
        )
    verify_info.update(
        {
            "mode_used": "in-place-write",
            "remote": remote_path,
            "bytes": len(data),
            "chunks": chunks,
            "hash_algo": hash_algo,
            "local_hash": expected_hash,
            "note": "cat > truncates in place; existing file owner/mode are preserved",
            "elapsed_ms": int((time.monotonic() - started) * 1000),
            "warnings": warnings,
        }
    )
    return verify_info


def hash_file_from_bytes(data: bytes, algo: str) -> str:
    import hashlib

    h = hashlib.new(algo.lower())
    h.update(data)
    return h.hexdigest()
