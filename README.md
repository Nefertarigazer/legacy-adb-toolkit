# adbkit — Reliable ADB diagnostics, transfer, and install toolkit

English | [简体中文](README.zh-CN.md)

`adbkit` is a general-purpose ADB toolkit for legacy Android devices and everyday multi-device debugging. It comes from practical work debugging old projectors and TV boxes, and keeps the mechanisms that held up on real hardware:

- One ADB transport selected and maintained per invocation
- Optional persistent heartbeat shell to reduce session drops from idle cleanup on the device
- Automatic reconnect only on real transport failures
- Chunked `exec-in` writes with remote size/hash verification, designed for old Android ROMs where large `adb push` operations are unstable
- Pre/post-install APK checks (package name, `codePath/base.apk` MD5, `lastUpdateTime`) with optional signer/model/size gates
- Pure Python standard library, no third-party dependencies, works on Windows / Linux / macOS

It does not hardcode any device model, package name, IP, or signer; provide them through CLI arguments or a local profile.

## Use cases

- Debugging Android projectors, TVs, and TV boxes, especially older models whose vendor ROMs have unstable `adb push`, missing shell utilities or hash applets, no usable USB data port, or hidden/disabled ADB.
- Reliable file push/pull, in-place config writes, screenshots, logcat capture, device health snapshots, and guarded APK installs on legacy devices.
- Giving another AI agent or script a consistent workflow with a JSON envelope, structured errors, and `AGENTS.md` / `SKILL.md`.
- Ordinary Android phones/tablets and newer devices through standard ADB commands.

## Device support and tested versions

- **Primary target: legacy Android devices and old vendor ROMs.** Real-device verification in this project has been done on an Android 5.1 (API 22) projector, covering `status`, `shell`, `logcat`, `metrics`, `screenshot`, `write`, chunked `push` with verification, verified `pull`, and a guarded `install --dry-run`.
- **Legacy handling built in:** automatic fallback from native `adb push` to chunked `adb exec-in` when large pushes fail; size verification via `ls -l` plus `md5sum`/`md5` without requiring `sha256sum`; install verification using `codePath/base.apk` MD5 / `lastUpdateTime`; shell quoting and command checks suitable for old ROMs.
- **Newer devices (Android 11+ and others):** core commands (`status`, `shell`, `logcat`, `screenshot`, `metrics`, `push`, `pull`, `write`, `install`) use standard ADB interfaces and are expected to work; native `adb push`/`pull` is preferred. Android 11+ wireless debugging is supported through `pair` followed by `connect` on the random debug port. **Not yet verified on physical modern hardware in this project:** the `pair` flow is covered by unit tests only, and behavior can vary on modern vendor ROMs. On non-root modern devices, `/data/app/.../base.apk` may not be readable by `shell`, so install verification may fall back to `Success` + `dumpsys package` + `lastUpdateTime`.
- **Not verified:** Android versions older than 5.1 (API 22) have not been tested on real hardware; devices with unusual shells or missing `sh`/`ls`/hash tools may only get reduced verification.

## Requirements

- Python 3.8+ (on Windows use `python` or `py`, not the WindowsApps `python3` alias)
- Android `adb` (platform-tools)
- Optional: `aapt`/`aapt2` and `apksigner` from Android build-tools (for APK inspection and signer verification)

Lookup order:

- `adb`: `--adb` → `ADBKIT_ADB` → `ADB` → `platform-tools` under `ANDROID_HOME`/`ANDROID_SDK_ROOT` → `PATH` → common SDK install locations
- `aapt`/`apksigner`: `--aapt`/`--apksigner` → `ADBKIT_AAPT`/`ADBKIT_APKSIGNER` → SDK `build-tools` versions → `PATH`

## Quick start

```powershell
# List devices (equivalent to adb devices -l, milliseconds, no network scan)
python adbkit.py devices --json

# Fast discovery: connected devices + adb mdns services + local ARP/neighbor cache (no port scan)
python adbkit.py discover --json

# Device overview / info for one package
python adbkit.py --serial 192.168.1.50:5555 status --json
python adbkit.py --serial 192.168.1.50:5555 status --package com.example.app --json

# Connect / disconnect a network device (one-off operations)
python adbkit.py connect 192.168.1.50:5555 --json
python adbkit.py disconnect 192.168.1.50:5555 --json

# Android 11+ wireless debugging: pair with the pairing code, then connect to the debug port shown on the Wireless debugging screen
python adbkit.py pair 192.168.1.50:37123 --code 123456 --json
python adbkit.py connect 192.168.1.50:5555 --json

# Run a device shell command (quote the whole command when it contains spaces/operators)
python adbkit.py --serial 192.168.1.50:5555 shell "getprop ro.product.model" --json

# Health metrics
python adbkit.py --serial 192.168.1.50:5555 metrics --json

# Screenshot (PNG; tries remote-png first, then exec-out)
python adbkit.py --serial 192.168.1.50:5555 screenshot .\shot.png --json

# logcat snapshot or timed sample; --grep is a host-side regex
python adbkit.py --serial 192.168.1.50:5555 logcat --grep "ActivityManager|AndroidRuntime" --max-lines 200 --out .\logcat.txt --json
python adbkit.py --serial 192.168.1.50:5555 logcat --duration 3 --grep "ActivityManager" --max-lines 20 --json

# Verified transfers
python adbkit.py --serial 192.168.1.50:5555 push .\local.bin /data/local/tmp/local.bin --transfer-mode auto --json
python adbkit.py --serial 192.168.1.50:5555 pull /data/local/tmp/local.bin .\pulled.bin --verify-hash --json
python adbkit.py --serial 192.168.1.50:5555 write /data/local/tmp/cfg.ini --content "key=value" --json
python adbkit.py --serial 192.168.1.50:5555 write /data/local/tmp/cfg.bin --file .\local.bin --json

# Install (run --dry-run first)
python adbkit.py --serial 192.168.1.50:5555 install .\app.apk --package com.example.app --require-model ExampleTV --dry-run --json
python adbkit.py --serial 192.168.1.50:5555 install .\app.apk --package com.example.app --require-signer <SHA256> --require-model ExampleTV --forbid-debug --json
```

On Linux/macOS, use `python3` instead of `python`.

## Command reference

### Sessions and device selection

Each command serves one target. Target source priority:

1. `--serial` (USB serial, `host:port`, or emulator serial)
2. `--ip` + `--port` (port defaults to 5555)
3. `--profile NAME` (or environment variable `ADBKIT_DEFAULT_PROFILE`)
4. If none is given, auto-select only when `adb devices` has exactly one device; multiple devices fail with `multiple_devices`

Device discovery:

- `devices`: runs only `adb devices -l`, reads the connection list already maintained by the adb server, returns in milliseconds, and does no network scan.
- `discover`: local discovery. Returns `connected` (connected devices), `mdns` / `mdns_status` (`adb mdns services`), `lan_neighbors` / `lan_status` (OS ARP/neighbor cache, e.g. Windows `arp -a`, Linux `ip neigh`, macOS `arp -an`; reads local caches only and sends no scan packets to the LAN), and `next_steps` (guidance when nothing is found). `--no-mdns` / `--no-lan` skip the corresponding part.
- `pair TARGET --code CODE`: calls `adb pair` for Android 11+ wireless debugging (requires adb >= 30). The pairing port and the debug port used later by `connect` are usually different and may change after a reboot or Wi-Fi switch.
- If no device appears, or ADB is disabled/hidden, follow [DEVICE-SETUP.md](DEVICE-SETUP.md). Do not subnet-scan or guess IPs.

Long-session behavior:

- Starts a persistent heartbeat shell by default: `while true; do touch /data/local/tmp/adbkit_hb ...; sleep 15; done`. Override the path with `--heartbeat-path` or profile `heartbeat_path` (for example when a device-side watchdog script watches a fixed path); on ordinary devices it is a harmless temporary file under `/data/local/tmp`.
- The heartbeat only keeps the current ADB transport active and opens no extra connections.
- During command execution, reconnect happens at most once and only on real transport errors (`offline` / `closed` / `reset` / `protocol fault`, etc.); normal command errors do not trigger reconnects.
- `adb disconnect` runs at exit only when this run created the network connection itself and `--keep` was not passed; existing connections are never disconnected passively.
- `--no-heartbeat` disables the heartbeat; `--keep` keeps a network connection created/reconnected by this run.
- For multi-step work in one Python process, use the `adbkit_lib` API directly (see `AGENTS.md`) and share one `AdbClient` plus one heartbeat.

### Profiles

Do not commit device information. Supported locations (load order; later overrides earlier):

1. User config: Windows `%APPDATA%\adbkit\profiles.json`; Linux/macOS `$XDG_CONFIG_HOME/adbkit/profiles.json` or `~/.config/adbkit/profiles.json`
2. Toolkit directory `profiles.json`
3. Toolkit directory `profiles.local.json` (git-ignored)
4. One or more JSON files listed in `ADBKIT_PROFILES` (separated by `os.pathsep`)

Schema example in `profiles.example.json`:

```json
{
  "profiles": {
    "my-device": {
      "ip": "192.168.1.50",
      "port": 5555,
      "heartbeat_interval": 15,
      "chunk_size": 122880,
      "transfer_mode": "chunked",
      "require_model": "ExampleTV"
    }
  }
}
```

Available profile fields: `serial`, `ip`, `port`, `adb`, `heartbeat_interval`, `heartbeat_path`, `connect_timeout`, `chunk_size`, `hash`, `transfer_mode`, `keep_connection`, `no_heartbeat`, `timeout`, `require_model`, `require_signer`, `forbid_debug`, `max_bytes`, `apksigner`, `aapt`.

If a profile named `default` exists, it is used when no `--profile` is given and merged as the base into every other profile before applying that profile's overrides. Keep machine-local `adb`/`apksigner`/`aapt` paths and default heartbeat settings in `profiles.local.json` under `default`, and per-device addresses in individual profiles.

### Device not listed / ADB not enabled

See [DEVICE-SETUP.md](DEVICE-SETUP.md) for the full troubleshooting flow and procedures. Key points:

1. **USB**: enable Developer options and USB debugging, then accept the RSA authorization prompt on the device.
2. **Legacy network ADB**: device and PC on the same LAN, router AP/client isolation off; enable network ADB on the device, then `connect <IP>:5555`. "Connection refused" means nothing is listening on 5555 on the device, not a wrong IP.
3. **Android 11+ wireless debugging**: enable Wireless debugging → `pair <IP>:<pairing-port> --code <code>` → `connect <IP>:<debug-port>`.
4. **ADB hidden / no USB data port**: you can sideload a trusted ADB-enabler APK from a USB drive (for example `code-ant/z7x-adb`, which sets `service.adb.tcp.port`/`persist.adb.tcp.port` and runs `ctl.start adbd`). Old devices often require `minSdk <= device API`, v1 signing, and a non-empty resource table; success depends on whether the ROM allows third-party APK installs, system property writes, and your SELinux policy. ADBHelper and android-tv-developer-enabler are only shortcuts to the Developer options screen and do not enable network ADB themselves; SimpleSSHD is a generic SSH fallback, not ADB. Details, risks, and AI-agent guidance are in [DEVICE-SETUP.md](DEVICE-SETUP.md).

### Compatibility: legacy-first, newer devices supported

- **Legacy devices / old ROMs are the primary target** (verified on an Android 5.1 / API 22 projector; also relevant to old TV boxes): large `push` failures fall back to chunked `exec-in` with size/hash verification; hashing prefers `md5sum`/`md5` and works without `sha256sum`; `install` verifies via `codePath/base.apk` MD5, `lastUpdateTime`, and `pm install` output. Explicit `--transfer-mode chunked` is recommended on old ROMs.
- **Newer devices (Android 11+ etc.)**: core commands (`status` / `shell` / `logcat` / `screenshot` / `metrics` / `push` / `pull` / `write` / `install`) use standard ADB interfaces; `push`/`pull` prefer native transfers. The main difference is wireless connectivity: use `pair` + `connect` on the random debug port (see above). On non-root newer devices, the installed `/data/app/.../base.apk` may be unreadable to `shell`, so `install` warns and falls back to `Success` + `dumpsys package` + `lastUpdateTime` verification (check `verified_by` / `warnings`).
- See section 7 of [DEVICE-SETUP.md](DEVICE-SETUP.md) for the full comparison table.

### Transfer commands

- `push LOCAL REMOTE`: default `--transfer-mode auto` tries native `adb push` first, then falls back to chunked writes if it fails or verification fails; `chunked` uses only chunked writes; `native` uses only native `adb push`.
- Chunked writes default to `--chunk-size 122880` (120 KiB, a value verified safe on old ROMs). Each chunk is appended via `adb exec-in sh -c "cat >> ..."`, with the remote file pre-created/truncated first.
- Verification: remote size from `ls -l` plus device-side `md5sum`/`md5` (or `sha256sum`/`sha256`, selected by `--hash`). If the device has no usable hash tool, a warning is emitted and only size verification is kept (`hash_available=false`, `hash_verified=false`, `verified=true`).
- `pull REMOTE LOCAL`: prefers native `adb pull`, falls back to `exec-out cat`; verifies remote size, and `--verify-hash` additionally verifies the `--hash` algorithm.
- `write REMOTE --content TEXT | --file PATH`: chunked in-place write via `cat >>` that truncates the existing file while preserving owner/mode; designed for replacing config/files while keeping owner/mode. It is not atomic; `pull` important files as a backup first. Creates a new file if the path does not exist.
- All transfer results include `mode_used`, `bytes`, `chunks`, `verified`, `size_verified`, `hash_verified`, `hash_available`, `remote_hash`, `local_hash`, and `warnings` in `result`.

### Install command

`install APK [--package PKG]` flow:

1. Inspect the APK locally (`md5`, `sha256`, package/version/minSdk/targetSdk from aapt/aapt2)
2. Read `apksigner` signers; if `--require-signer` is given, a mismatch fails immediately without touching the device; `--forbid-debug` rejects `CN=Android Debug`
3. Device preflight (model, SDK, ABI, root, `/data` space); `--require-model` mismatch fails immediately
4. Read pre-install `dumpsys package` info (if already installed)
5. Upload to `/data/local/tmp/adbkit-install-<runid>.apk` (using the same verified transfer as push)
6. Run `pm install -r <remote>` (keeps data, does not clear data or force-stop the app)
7. Poll `dumpsys package`: prefer comparing `codePath/base.apk` MD5 (falls back to `pm path` when needed); if the device has no MD5 tool, combine `Success` output, `codePath`, and a changed `lastUpdateTime`; finally try `lastUpdateTime` change
8. Always clean up `/data/local/tmp/adbkit-install-<runid>.apk` in `finally`, whether it succeeds or fails

`--dry-run` performs steps 1–4 only and is read-only. Use it first to check package name, version, signer, model, and free space.

Note: `--require-signer` requires `apksigner` to be available; if build-tools are missing or `apksigner` cannot be found, the command fails with `signer_required` instead of skipping verification. Without `--require-signer`, a missing `apksigner` is reported only in `warnings`.

### Other commands

- `status [--package PKG]`: device model/manufacturer/SDK/release/ABI/display ID/timezone/uptime/root, optionally with package info.
- `metrics [--package PKG]`: uptime, loadavg, memory, `/data` capacity, battery, temperature; optionally includes a `dumpsys meminfo` excerpt.
- `shell COMMAND`: run a device shell command; `returncode` is preserved in `result`, and only transport/timeout errors fail the command.
- `logcat`: `logcat -d -v time` snapshot by default; `--duration N` uses device-side background `logcat` + `sleep N` + `kill` for timing; `--grep` filters with a host-side regex; `--max-lines` limits returned text (`lines_total` reflects the total after filtering); `--out` saves the full filtered text.
- `screenshot PATH`: prefers device-side `screencap -p` to a temp file then `pull`, falls back to `exec-out screencap -p`; validates PNG signature/IHDR and returns width/height; cleans up the device temp PNG on exit.

## JSON contract and exit codes

All commands emit one JSON envelope with `--json`:

```json
{
  "tool": "adbkit",
  "version": "1.1.0",
  "command": "status",
  "success": true,
  "started_at": "2026-01-01T00:00:00.000Z",
  "ended_at": "2026-01-01T00:00:01.000Z",
  "elapsed_ms": 1000,
  "device": {
    "serial": "192.168.1.50:5555",
    "transport": "network",
    "connected_by_tool": false,
    "heartbeat": true
  },
  "result": { },
  "warnings": [],
  "error": null
}
```

On failure:

```json
{
  "success": false,
  "result": null,
  "error": {
    "type": "device_not_found",
    "message": "...",
    "hint": "..."
  }
}
```

Exit codes:

- `0`: success
- `1`: runtime error (device, transfer, install, verification, timeout, etc.)
- `2`: usage error (bad arguments/subcommand, unknown profile, missing required argument)

`device.heartbeat` indicates whether a persistent heartbeat shell was successfully started for this session. `device.serial` is `null` (top-level `null`) when no session was established (for example `devices` / `connect`).

## Common errors and troubleshooting

| Error type | Meaning / handling |
| --- | --- |
| `adb_not_found` | adb not found: pass `--adb PATH` or set `ADBKIT_ADB` / `ANDROID_HOME` |
| `multiple_devices` | Multiple devices connected: select one with `--serial` or a profile |
| `device_not_found` / `device_not_ready` | Target is offline; run `discover --json` first and check network ADB / USB authorization; follow [DEVICE-SETUP.md](DEVICE-SETUP.md) |
| `device_unauthorized` | Accept the USB debugging authorization prompt on the device |
| `connect_failed` | Device not ready after `adb connect`; check IP/port and whether network ADB is actually listening on the device |
| `pair_failed` / `pair_timeout` | Wireless debugging pairing failed: check the pairing code/port, keep the pairing dialog open, and confirm adb >= 30 |
| `signer_required` / `signer_mismatch` | `apksigner` not found or signer does not match `--require-signer`; run `--dry-run` to inspect `signers` first |
| `debug_signer` | `--forbid-debug` rejected an Android Debug certificate |
| `model_mismatch` | `--require-model` does not match the device `ro.product.model` |
| `verify_failed` | Transfer or install verification failed; inspect `remote_bytes`/`remote_hash`/`local_hash`/`package_after` in `result` |
| `transfer_failed` | Chunked/native transfer failed; try `--transfer-mode chunked` on old ROMs |

## Safety and boundaries

- Do not commit `profiles.local.json`, `profiles.json`, or configs containing secrets/LAN information; `.gitignore` ignores them.
- `shell` and `write` can modify the device; back up system files/configs with `pull` and confirm target paths before changing them.
- `install` keeps data by default (`pm install -r`) and never runs `pm clear` or force-stops the app.
- `push`/`pull` use `sh_quote` for POSIX single-quoting to avoid path injection via spaces/quotes; still only pass trusted input to device-side commands.
- This toolkit contains no private repository code or signing keys.

## Unit tests

```powershell
python -m unittest discover -s tests -v
```

Coverage: shell quoting, adb devices / md5 / sha256 / package / PNG / metrics / mDNS / ARP neighbor parsing, chunked transfer and verification, native fallback, corruption detection, install gates and verification, device discovery, wireless pairing arguments, profile merging, CLI JSON/exit codes. CI is defined in `.github/workflows/tests.yml`.

## License

MIT License, see [LICENSE](LICENSE). This project is not affiliated with Google/Android; `adb` is part of Android platform-tools.

## Repository layout

```
adbkit.py                   CLI entry point
adbkit_lib/
  adb.py                     adb process wrapper, single transport, reconnect, heartbeat
  transfer.py                chunked push/pull/write and verification
  install.py                 APK inspection, signer gates, install and verification
  cli.py                     argument parsing, command dispatch, JSON envelope
  util.py                    parsing/hashing/quoting helpers
  errors.py                  structured errors
tests/test_adbkit.py         standard-library unittest suite
profiles.example.json        profile example (no real device data)
AGENTS.md                    usage instructions for AI agents
SKILL.md                     concise skill card
README.md                    English README (default)
README.zh-CN.md              Simplified Chinese README
DEVICE-SETUP.md              device discovery, ADB enablement (including legacy/hidden ADB), compatibility (English)
DEVICE-SETUP.zh-CN.md        Simplified Chinese translation of DEVICE-SETUP
LICENSE                      MIT License
CHANGELOG.md                 version history
.github/workflows/tests.yml  CI tests
```
