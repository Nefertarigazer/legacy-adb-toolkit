# AGENTS.md — adbkit usage instructions for AI agents

This repository is a reusable, self-contained ADB toolkit. Read `README.md` for full command details. Use it instead of ad-hoc `adb` scripts when debugging, transferring files, capturing device state, or installing APKs.

## Non-negotiable workflow

1. **Discover the target first.** Run `python adbkit.py devices --json` (or `python adbkit.py --profile NAME devices --json`). It is just `adb devices -l` (fast, no network scan). If the target is not listed, run `python adbkit.py discover --json`: it combines connected devices, `adb mdns services`, and the local OS ARP/neighbor cache (no subnet/port sweep). Never assume a device serial, IP, package name, or signer, and never scan the LAN or guess IPs.
2. **Prefer JSON.** Pass `--json` and parse the JSON envelope. Check `success`, `error`, `warnings`, `result`, and `device` instead of scraping human output.
3. **Select exactly one target.** Use `--serial SERIAL` or `--ip HOST --port 5555` or `--profile NAME`. If multiple devices are connected, the toolkit fails with `multiple_devices` instead of guessing.
4. **Use one transport per task.** A single CLI invocation is fine for one operation. For multi-step work in one script, import `adbkit_lib` and reuse one `AdbClient` plus one heartbeat (see Python API below) instead of spawning many CLI invocations.
5. **Respect the contract.** Exit codes: `0` success, `1` runtime/device/transfer/install error, `2` usage error. JSON envelope: `{tool, version, command, success, started_at, ended_at, elapsed_ms, device, result, warnings, error}`.
6. **Do not fix by guessing.** On `verify_failed` or `transfer_failed`, inspect `result` fields and `warnings`; do not silently skip verification. On old or flaky ROMs use `--transfer-mode chunked` (default chunk size `122880`).
7. **Stay non-destructive by default.** Do not run `pm clear`, `rm -rf`, force-stop, or system-file rewrites unless the user explicitly asks. `install` uses `pm install -r` and preserves app data.

## Common commands

```powershell
python adbkit.py devices --json
python adbkit.py discover --json
python adbkit.py pair HOST:PAIRING_PORT --code CODE --json
python adbkit.py connect HOST:DEBUG_PORT --json
python adbkit.py --serial SERIAL status --json
python adbkit.py --serial SERIAL status --package PKG --json
python adbkit.py --serial SERIAL metrics --json
python adbkit.py --serial SERIAL shell "getprop ro.product.model" --json
python adbkit.py --serial SERIAL logcat --grep "REGEX" --max-lines 200 --out .\logcat.txt --json
python adbkit.py --serial SERIAL screenshot .\shot.png --json
python adbkit.py --serial SERIAL push .\local.bin /data/local/tmp/local.bin --transfer-mode chunked --json
python adbkit.py --serial SERIAL pull /data/local/tmp/local.bin .\pulled.bin --verify-hash --json
python adbkit.py --serial SERIAL write /data/local/tmp/cfg.txt --content "key=value" --json
python adbkit.py --serial SERIAL install .\app.apk --package PKG --require-signer SHA256 --require-model MODEL --dry-run --json
```

Notes:

- Quote shell commands containing spaces/operators: `shell "ls -l /data/local/tmp"` (unquoted flags can be parsed as CLI options).
- `--dry-run` on `install` is read-only: it inspects APK, signer, device model, and current package info. Use it before every real install.
- `--require-signer` compares SHA-256 with colons optional. Find the actual digest in `--dry-run` output `result.signers[].sha256`.
- `--forbid-debug` rejects `CN=Android Debug` signers.
- `write` truncates and rewrites in place (preserving owner/mode). Back up important files with `pull` first.
- `--hash md5|sha256` affects transfer verification; `--verify-hash` is required on `pull` to also compare hashes. Devices lacking a hash applet fall back to size verification with a warning.
- `--keep` keeps a network connection created by this run; default disconnects only connections the toolkit itself created. `--no-heartbeat` disables the persistent heartbeat shell.
- `screenshot` and transfers clean their own temporary files under `/data/local/tmp`. If you create other temp files, remove them when finished.
- `discover` is local-only and fast (typically < 1s): `connected`, `mdns`, `lan_neighbors`, `next_steps`. `lan_neighbors` is the OS neighbor cache, not a list of guaranteed Android devices.
- `pair` is for Android 11+ wireless debugging: use the **pairing** port/code from the "Pair device with pairing code" dialog, then run `connect` with the **debug** host:port shown on the Wireless debugging main screen. Keep the pairing dialog open. Pairing port, debug port, and the debug port after reboot/Wi-Fi change can differ.

## When no device is found (AI guidance)

Do **not** brute-force scan ports or subnets. Use this order and read `DEVICE-SETUP.md` (or `DEVICE-SETUP.zh-CN.md` for Chinese readers) for details before guiding the user:

1. Run `discover --json` and inspect `connected`, `mdns`, `lan_neighbors`, `next_steps`.
2. Ask the user for the minimum facts: device type/model, Android version, whether a USB **data** cable/port exists, whether Developer options / Wireless debugging are visible, and whether PC and device are on the same Wi-Fi.
3. Guide by device class:
   - **USB-capable**: enable Developer options (tap build number 7 times) + USB debugging, accept the RSA prompt, then select with `--serial`.
   - **Legacy network ADB** (old TV boxes/projectors, fixed port usually 5555): enable network ADB on device; find IP from the router DHCP list or `lan_neighbors`; `connect IP:5555`. "Connection refused" means the device is not listening on 5555, not a wrong IP.
   - **Android 11+**: enable Wireless debugging → `pair HOST:PAIRING_PORT --code CODE` → `connect HOST:DEBUG_PORT`. Requires adb >= 30.
   - **ADB hidden / no USB data port / vendor ROM hides the toggle**: the generic fallback is sideloading an ADB enabler APK from a FAT32 USB drive on the device. Explain risks and ask for explicit user approval before suggesting installation. Only use trusted official releases and verify SHA-256. A property-setting enabler (e.g. code-ant/z7x-adb) sets `service.adb.tcp.port` / `persist.adb.tcp.port` and runs `ctl.start adbd`; success depends on the ROM allowing third-party APK install, property writes, and SELinux policy. Old Android (e.g. 5.1/API 22) may need `minSdk <= 21`, v1 signing, and a non-empty resource table/icon; a reboot is often needed before 5555 listens.
   - **Do not confuse helpers**: ADBHelper (`com.adbhelper.app`) and android-tv-developer-enabler only open the hidden Developer settings screen; they do **not** enable network ADB. SimpleSSHD is a generic SSH fallback, not ADB. Do not claim any enabler is guaranteed on a specific device.
4. Never fabricate vendor factory-menu codes or promise that hidden ADB can always be enabled; report actual results and failures honestly.
5. After debugging, suggest turning off/removing the enabler and not leaving ADB exposed on untrusted networks (network ADB is a powerful shell endpoint on the LAN).

## Old vs new devices

- **Primary target: old/flaky ROMs** (verified on Android 5.1 / API 22). Use `--transfer-mode chunked` when native `adb push` fails; transfers verify size + MD5/SHA-256 (older ROMs may only have `md5`/`md5sum`; if no hash applet, size-only verification is reported with a warning). `install` verifies installed `base.apk` MD5 when readable, otherwise falls back to `Success` + `dumpsys package` + `lastUpdateTime`.
- **Modern devices (Android 11+)** work for all standard commands. Wireless debugging needs `pair` + `connect` on a random port. On non-root modern devices, installed `base.apk` under `/data/app` may be unreadable to `shell`, so `install` may only verify by `Success`/`dumpsys`/`lastUpdateTime`; read `warnings` and `verified_by` instead of assuming MD5 verification happened.

## Profiles

Local, uncommitted profiles may live in `profiles.local.json` (toolkit root), `%APPDATA%\adbkit\profiles.json` (Windows), `~/.config/adbkit/profiles.json` (Linux/macOS), or files listed in `ADBKIT_PROFILES`. `profiles.example.json` shows the schema. `ADBKIT_DEFAULT_PROFILE` selects a profile when `--profile` is not given. A profile named `default` is used when no profile is selected and is merged as the base into every other profile (useful for machine-local `adb`/`apksigner`/`aapt` paths and `heartbeat_path`). Never commit real device IPs/serials or secrets.

## Python API (single transport for multi-step tasks)

```python
import sys
sys.path.insert(0, r"<path-to-adbkit>")  # directory containing adbkit.py

from adbkit_lib.adb import AdbClient, find_adb
from adbkit_lib.transfer import push_file, pull_file, write_remote_bytes
from adbkit_lib.install import install_apk

client = AdbClient(find_adb(), heartbeat=True, heartbeat_interval=15)
client.open(explicit_ip="192.168.1.50", port=5555)   # or explicit_serial="USB_SERIAL"
client.start_heartbeat()
try:
    print(client.shell("getprop ro.product.model").stdout)
    print(push_file(client, r".\local.bin", "/data/local/tmp/local.bin",
                    mode="auto", chunk_size=122880, warnings=client.warnings))
    print(pull_file(client, "/data/local/tmp/local.bin", r".\pulled.bin",
                    verify=True, hash_algo="md5", warnings=client.warnings))
    print(install_apk(client, r".\app.apk", package="com.example.app",
                      require_model="ExampleTV", dry_run=True,
                      warnings=client.warnings))
finally:
    client.close()
```

`AdbClient` methods: `open(explicit_serial=None, explicit_ip=None, port=5555)`, `start_heartbeat()`, `stop_heartbeat()`, `shell(command, timeout=60, retry_transport=False)`, `exec_in(remote_command, data, timeout=30)`, `push_native(local, remote)`, `pull_native(remote, local)`, `list_devices()`, `close()`. `find_adb(explicit=None)` resolves adb using the same rules as the CLI.

## Heartbeat and reconnect behavior

- The heartbeat shell runs `while true; do touch /data/local/tmp/adbkit_hb; echo ...; sleep 15; done` on the selected transport. Override the touch path with `--heartbeat-path` or profile `heartbeat_path` when a device-side watchdog expects a specific file; otherwise it is a harmless temp file under `/data/local/tmp`.
- Keep one heartbeat per transport. `AdbClient.close()` stops it.
- Automatic reconnect happens only on transport-class failures (`device offline`, `closed`, `connection reset`, `protocol fault`, `broken pipe`, etc.) and only once per command; normal command failures do not trigger reconnects.

## Legacy device notes

- Keep device-specific IPs, models, package names, signers, and any watchdog heartbeat paths in a local `profiles.local.json` (ignored by git), not in source or docs. Use `--dry-run` and explicit gates (`--require-model`, `--require-signer`, `--forbid-debug`) for guarded installs on old ROMs.
- For old or flaky ROMs, `transfer_mode: "chunked"` avoids unstable native `adb push`; the CLI falls back to chunked automatically in `auto` mode.
