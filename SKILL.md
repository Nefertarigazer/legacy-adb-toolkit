---
name: adbkit
description: Reusable ADB toolkit for device status, shell, logcat, screenshots, verified push/pull/write, and guarded APK installs using one transport plus optional heartbeat.
---

# adbkit

Run from this directory with `python adbkit.py ...`; always add `--json` for machine-readable results.

1. `python adbkit.py devices --json` (fast `adb devices -l`, no port scan).
2. If nothing is listed, `python adbkit.py discover --json` (connected + mDNS + local ARP/neighbor cache, still no subnet scan). Read `DEVICE-SETUP.md` for USB, legacy network ADB, Android 11+ `pair` + `connect`, and U-disk ADB-enabler guidance; never scan ports or guess IPs.
3. Pick one target with `--serial SERIAL`, `--ip HOST --port PORT`, or `--profile NAME`.
4. For one-off operations use the CLI (see `README.md`); for multi-step scripts reuse one `AdbClient` from `adbkit_lib` (see `AGENTS.md`).
5. Use `--transfer-mode chunked` on old/flaky ROMs; transfers verify size and MD5/SHA-256. Old devices are the primary target; modern devices also work (Android 11+ needs `pair` first, and non-root install verification may fall back to dumpsys).
6. Before any `install`, run with `--dry-run`; use `--require-signer`, `--require-model`, `--forbid-debug` when guardrails are needed.
7. Check JSON `success`/`error` and exit codes: 0 ok, 1 runtime error, 2 usage error. Clean up any temporary files you create.
