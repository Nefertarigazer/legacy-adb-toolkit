"""Generic APK inspection, signature gate and verified install flow."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from typing import Any, Dict, List, Optional, Tuple

from .adb import AdbClient, ProcResult, run_process
from .errors import InstallError
from .transfer import push_file, remote_hash
from .util import (
    hash_file,
    normalize_digest,
    parse_key_values,
    parse_package_info,
    sh_quote,
    utc_now,
)


def _sdk_roots() -> List[str]:
    roots: List[str] = []
    for key in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        value = os.environ.get(key)
        if value:
            roots.append(value)
    home = os.path.expanduser("~")
    if os.name == "nt":
        local_app_data = os.environ.get("LOCALAPPDATA") or os.path.join(home, "AppData", "Local")
        roots.extend(
            [
                os.path.join(local_app_data, "Android", "Sdk"),
                os.path.join(home, "Android", "Sdk"),
            ]
        )
    else:
        roots.extend([os.path.join(home, "Android", "Sdk"), "/opt/android-sdk", "/usr/lib/android-sdk"])
    seen = set()
    out = []
    for root in roots:
        expanded = os.path.abspath(os.path.expanduser(os.path.expandvars(root)))
        if expanded not in seen:
            seen.add(expanded)
            out.append(expanded)
    return out


def _version_key(name: str):
    parts = re.findall(r"\d+", name)
    return tuple(int(p) for p in parts) if parts else (0,)


def _tool_candidates(names: List[str], explicit: Optional[str], env_names: Tuple[str, ...]) -> List[str]:
    candidates: List[str] = []
    if explicit:
        candidates.append(os.path.expandvars(os.path.expanduser(explicit)))
        return candidates
    for env_name in env_names:
        value = os.environ.get(env_name)
        if value:
            candidates.append(os.path.expandvars(os.path.expanduser(value)))
    for root in _sdk_roots():
        build_tools = os.path.join(root, "build-tools")
        if os.path.isdir(build_tools):
            try:
                versions = sorted(os.listdir(build_tools), key=_version_key, reverse=True)
            except OSError:
                versions = []
            for version in versions:
                for name in names:
                    candidates.append(os.path.join(build_tools, version, name))
    for name in names:
        found = shutil.which(name)
        if found:
            candidates.append(found)
    return candidates


def _find_tool(names: List[str], explicit: Optional[str], env_names: Tuple[str, ...]) -> Optional[str]:
    for path in _tool_candidates(names, explicit, env_names):
        if path and os.path.isfile(path):
            return os.path.abspath(path)
    return None


def find_apksigner(explicit: Optional[str] = None) -> Optional[str]:
    names = ["apksigner.bat", "apksigner"] if os.name == "nt" else ["apksigner", "apksigner.bat"]
    return _find_tool(names, explicit, ("ADBKIT_APKSIGNER",))


def find_aapt(explicit: Optional[str] = None) -> Optional[str]:
    names = ["aapt.exe", "aapt"] if os.name == "nt" else ["aapt", "aapt2", "aapt.exe", "aapt2.exe"]
    found = _find_tool(names, explicit, ("ADBKIT_AAPT",))
    if found:
        return found
    names2 = ["aapt2.exe", "aapt2"] if os.name == "nt" else ["aapt2", "aapt"]
    return _find_tool(names2, explicit, ("ADBKIT_AAPT",))


def _run_tool(executable: str, args: List[str], timeout: float = 30) -> ProcResult:
    argv = [executable] + args
    if os.name == "nt" and executable.lower().endswith((".bat", ".cmd")):
        cmdline = subprocess.list2cmdline(argv)
        return run_process([os.environ.get("COMSPEC", "cmd.exe"), "/d", "/s", "/c", cmdline], timeout=timeout)
    return run_process(argv, timeout=timeout)


def inspect_apk(apk_path: str, aapt_path: Optional[str] = None) -> Dict[str, Any]:
    path = os.path.abspath(os.path.expanduser(apk_path))
    if not os.path.isfile(path):
        raise InstallError("apk_not_found", "APK not found: %s" % apk_path)
    size = os.path.getsize(path)
    if size <= 0:
        raise InstallError("apk_empty", "APK is empty: %s" % apk_path)
    warnings: List[str] = []
    info: Dict[str, Any] = {
        "path": path,
        "bytes": size,
        "md5": hash_file(path, "md5"),
        "sha256": hash_file(path, "sha256"),
        "package": None,
        "version_code": None,
        "version_name": None,
        "min_sdk": None,
        "target_sdk": None,
        "aapt": None,
        "warnings": warnings,
    }
    aapt = find_aapt(aapt_path)
    if not aapt:
        warnings.append("aapt/aapt2 not found; package name/version metadata unavailable")
        return info
    info["aapt"] = aapt
    result = _run_tool(aapt, ["dump", "badging", path], timeout=45)
    text = result.stdout
    if result.timed_out or not text.strip():
        warnings.append("aapt dump badging failed: %s" % result.short(300))
        return info
    pkg = re.search(r"package:\s+name='([^']*)'", text)
    if pkg:
        info["package"] = pkg.group(1)
    vc = re.search(r"versionCode='([^']*)'", text)
    if vc:
        info["version_code"] = vc.group(1)
    vn = re.search(r"versionName='([^']*)'", text)
    if vn:
        info["version_name"] = vn.group(1)
    sdk = re.search(r"sdkVersion:'([^']*)'", text)
    if sdk:
        info["min_sdk"] = sdk.group(1)
    tsdk = re.search(r"targetSdkVersion:'([^']*)'", text)
    if tsdk:
        info["target_sdk"] = tsdk.group(1)
    return info


def get_signers(apk_path: str, apksigner_path: Optional[str] = None) -> Tuple[List[Dict[str, str]], List[str]]:
    warnings: List[str] = []
    tool = find_apksigner(apksigner_path)
    if not tool:
        warnings.append("apksigner not found; APK signature was not inspected")
        return [], warnings
    result = _run_tool(tool, ["verify", "--print-certs", apk_path], timeout=45)
    text = result.stdout + "\n" + result.stderr
    dns = re.findall(r"certificate DN:\s*(.+)", text)
    digests = re.findall(r"certificate SHA-256 digest:\s*([0-9a-fA-F:]+)", text)
    signers: List[Dict[str, str]] = []
    seen = set()
    for idx, digest in enumerate(digests):
        dn = dns[idx].strip() if idx < len(dns) else ""
        normalized = normalize_digest(digest)
        key = (dn, normalized)
        if key in seen:
            continue
        seen.add(key)
        signers.append({"dn": dn, "sha256": normalized})
    if not signers:
        warnings.append("apksigner did not report any certificate (rc=%s): %s" % (result.returncode, result.short(300)))
    return signers, warnings


def _package_section(text: str, package: Optional[str]) -> str:
    if not package:
        return text
    match = re.search(r"Package \[%s\]" % re.escape(package), text)
    if not match:
        return text
    start = match.start()
    next_match = re.search(r"\nPackage \[", text[start + 5:])
    if next_match:
        return text[start:start + 5 + next_match.start()]
    return text[start:]


def query_package_info(session: AdbClient, package: str, timeout: float = 20) -> Dict[str, str]:
    result = session.shell("dumpsys package %s" % sh_quote(package), timeout=timeout, retry_transport=True)
    if result.timed_out:
        raise InstallError("timeout", "dumpsys package %s timed out" % package)
    info = parse_package_info(_package_section(result.stdout, package))
    if not info.get("codePath"):
        pm = session.shell("pm path %s" % sh_quote(package), timeout=timeout, retry_transport=True)
        for line in pm.stdout.replace("\r", "").splitlines():
            line = line.strip()
            if line.startswith("package:"):
                apk = line[len("package:"):].strip()
                if apk.endswith("/base.apk"):
                    info.setdefault("codePath", apk[: -len("/base.apk")])
                else:
                    info.setdefault("apkPath", apk)
                break
    return info


def _device_preflight(session: AdbClient, timeout: float = 20) -> Dict[str, Any]:
    command = (
        'echo "model=$(getprop ro.product.model)"; '
        'echo "manufacturer=$(getprop ro.product.manufacturer)"; '
        'echo "brand=$(getprop ro.product.brand)"; '
        'echo "sdk=$(getprop ro.build.version.sdk)"; '
        'echo "release=$(getprop ro.build.version.release)"; '
        'echo "abi=$(getprop ro.product.cpu.abi)"; '
        'echo "id=$(id)"; '
        "echo @@DF_DATA@@; df /data 2>/dev/null"
    )
    result = session.shell(command, timeout=timeout, retry_transport=True)
    if result.timed_out:
        raise InstallError("timeout", "device preflight timed out")
    lines = result.stdout.splitlines()
    props: Dict[str, str] = {}
    df_lines: List[str] = []
    in_df = False
    for line in lines:
        if line.strip() == "@@DF_DATA@@":
            in_df = True
            continue
        if in_df:
            df_lines.append(line)
        elif "=" in line:
            key, value = line.split("=", 1)
            props[key.strip()] = value.strip()
    uid_line = props.get("id", "")
    return {
        "model": props.get("model", ""),
        "manufacturer": props.get("manufacturer", ""),
        "brand": props.get("brand", ""),
        "sdk": props.get("sdk", ""),
        "release": props.get("release", ""),
        "abi": props.get("abi", ""),
        "id": uid_line,
        "root": "uid=0" in uid_line,
        "df_data": " | ".join(line.strip() for line in df_lines if line.strip()),
    }


def install_apk(
    session: AdbClient,
    apk_path: str,
    package: Optional[str] = None,
    require_signer: Optional[str] = None,
    forbid_debug: bool = False,
    require_model: Optional[str] = None,
    max_bytes: Optional[int] = None,
    transfer_mode: str = "auto",
    chunk_size: int = 122880,
    hash_algo: str = "md5",
    timeout: float = 120,
    install_timeout: float = 180,
    chunk_timeout: float = 30,
    dry_run: bool = False,
    apksigner_path: Optional[str] = None,
    aapt_path: Optional[str] = None,
    warnings: Optional[List[str]] = None,
) -> Dict[str, Any]:
    warnings = warnings if warnings is not None else []
    started = time.monotonic()
    info = inspect_apk(apk_path, aapt_path=aapt_path)
    warnings.extend(info.pop("warnings", []))
    if max_bytes is not None and info["bytes"] > max_bytes:
        raise InstallError(
            "apk_too_large",
            "APK is %d bytes (> max-bytes %d)" % (info["bytes"], max_bytes),
        )
    effective_package = package or info.get("package")
    if package and info.get("package") and package != info["package"]:
        warnings.append("--package %s differs from aapt package %s" % (package, info["package"]))
    signers, signer_warnings = get_signers(info["path"], apksigner_path=apksigner_path)
    warnings.extend(signer_warnings)
    expected = normalize_digest(require_signer) if require_signer else ""
    signers_ok = None
    if require_signer:
        if not signers:
            raise InstallError(
                "signer_required",
                "APK signature could not be verified (require-signer was set)",
                hint="install Android build-tools apksigner or pass --apksigner PATH",
            )
        signers_ok = any(s.get("sha256") == expected for s in signers)
        if not signers_ok:
            actual = ", ".join(s.get("sha256", "") for s in signers) or "<none>"
            raise InstallError(
                "signer_mismatch",
                "APK signer %s does not match required %s" % (actual, expected),
            )
    if forbid_debug:
        for signer in signers:
            if "CN=Android Debug" in signer.get("dn", ""):
                raise InstallError(
                    "debug_signer",
                    "APK is signed with the Android Debug certificate: %s" % signer.get("dn"),
                    hint="build a release APK or drop --forbid-debug",
                )
    preflight = _device_preflight(session)
    if require_model and preflight.get("model") != require_model:
        raise InstallError(
            "model_mismatch",
            "device model %r does not match required %r" % (preflight.get("model"), require_model),
        )
    before = query_package_info(session, effective_package) if effective_package else {}
    result: Dict[str, Any] = {
        "mode": "preflight" if dry_run else "install",
        "dry_run": bool(dry_run),
        "apk": info,
        "package": effective_package,
        "require_signer": expected or None,
        "signature_ok": signers_ok,
        "signers": signers,
        "preflight": preflight,
        "package_before": before,
        "package_after": {},
        "transfer": None,
        "install_output": "",
        "success_output": False,
        "verified": False,
        "verified_by": [],
        "remote_temp": None,
        "elapsed_ms": 0,
        "warnings": warnings,
    }
    if dry_run:
        result["verified"] = True
        result["verified_by"] = ["dry_run"]
        result["elapsed_ms"] = int((time.monotonic() - started) * 1000)
        return result
    remote_temp = "/data/local/tmp/adbkit-install-%s.apk" % session.run_id
    result["remote_temp"] = remote_temp
    try:
        transfer = push_file(
            session,
            info["path"],
            remote_temp,
            mode=transfer_mode,
            chunk_size=chunk_size,
            hash_algo=hash_algo,
            timeout=timeout,
            chunk_timeout=chunk_timeout,
            verify=True,
            warnings=warnings,
        )
        result["transfer"] = transfer
        before_update = before.get("lastUpdateTime", "")
        install_cmd = "pm install -r %s" % sh_quote(remote_temp)
        pm = session.shell(install_cmd, timeout=install_timeout)
        if pm.timed_out:
            raise InstallError("install_timeout", "pm install timed out after %ss" % install_timeout)
        combined = (pm.stdout + "\n" + pm.stderr).replace("\r", "\n")
        result["install_output"] = " | ".join(
            line.strip() for line in combined.splitlines() if line.strip()
        )
        failure_match = re.search(r"\bFailure\b|INSTALL_FAILED|INSTALL_PARSE_FAILED", combined)
        if failure_match:
            raise InstallError(
                "install_failed",
                "pm install reported failure: %s" % result["install_output"],
            )
        success_output = "Success" in combined or "success" in combined.lower()
        result["success_output"] = success_output
        verified_by: List[str] = []
        after: Dict[str, str] = {}
        installed_hash: Optional[str] = None
        last_update_changed = False
        if effective_package:
            for attempt in range(20):
                after = query_package_info(session, effective_package)
                code_path = after.get("codePath", "")
                installed_path = after.get("apkPath") or (
                    code_path.rstrip("/") + "/base.apk" if code_path else ""
                )
                if installed_path:
                    installed_hash = remote_hash(session, installed_path, "md5", timeout=20)
                after_update = after.get("lastUpdateTime", "")
                last_update_changed = bool(after_update and after_update != before_update)
                if installed_hash == info["md5"]:
                    break
                if installed_hash is None and (success_output or last_update_changed) and attempt >= 4:
                    break
                if not success_output and installed_hash is not None and installed_hash != info["md5"] and attempt >= 5:
                    break
                if attempt >= 19:
                    break
                time.sleep(0.5)
            result["package_after"] = after
            if installed_hash is not None:
                if installed_hash != info["md5"]:
                    raise InstallError(
                        "verify_failed",
                        "installed base.apk md5 %s != local %s; output: %s"
                        % (installed_hash, info["md5"], result["install_output"]),
                    )
                verified_by.append("installed_apk_md5")
                if last_update_changed:
                    verified_by.append("last_update_time")
            elif success_output and after:
                warnings.append(
                    "could not hash installed base.apk (no usable md5 applet or file unreadable); "
                    "verified by pm output and dumpsys package only"
                )
                verified_by.extend(["pm_install_success", "dumpsys_package"])
                if last_update_changed:
                    verified_by.append("last_update_time")
            elif last_update_changed and after:
                warnings.append("pm install output did not contain Success; verified by changed lastUpdateTime")
                verified_by.append("last_update_time_changed")
            elif success_output:
                raise InstallError(
                    "verify_failed",
                    "pm install reported Success but package %s was not found" % effective_package,
                )
            else:
                raise InstallError(
                    "verify_failed",
                    "install not verified for %s: output=%s; installedMd5=%s; lastUpdateTime %r -> %r"
                    % (
                        effective_package,
                        result["install_output"],
                        installed_hash,
                        before_update,
                        after.get("lastUpdateTime", ""),
                    ),
                )
        else:
            if success_output:
                verified_by.append("pm_install_success")
            elif pm.returncode == 0:
                verified_by.append("pm_install_exit_code")
                warnings.append("package name unknown; success verified only by pm install exit code")
            else:
                raise InstallError(
                    "verify_failed",
                    "pm install failed without usable verification: %s" % result["install_output"],
                )
        result["verified"] = True
        result["verified_by"] = verified_by
        result["elapsed_ms"] = int((time.monotonic() - started) * 1000)
        return result
    finally:
        try:
            session.shell("rm -f %s" % sh_quote(remote_temp), timeout=10)
        except Exception:
            pass
