# Changelog

## 1.1.0

### Added

- `discover`: fast local device discovery combining `adb devices -l`, `adb mdns services`, and the local OS ARP/neighbor cache (Windows `arp -a`, Linux `ip neigh`, macOS `arp -an`). Never scans ports or subnets; returns `next_steps` when nothing is found.
- `pair`: Android 11+ wireless debugging pairing via `adb pair`, with JSON usage/runtime errors.
- `DEVICE-SETUP.md`: device discovery and ADB enablement guide covering USB debugging, legacy network ADB, Android 11+ wireless debugging, hidden-ADB/no-USB-data-port U-disk enabler sideloading, tool limitations, AI guidance rules, and old/modern device compatibility notes.
- `DEVICE-SETUP.zh-CN.md`: Simplified Chinese translation of `DEVICE-SETUP.md`.
- English `README.md` as the GitHub landing page with `README.zh-CN.md` for Chinese readers; both have a language switcher and describe projector/TV use cases, tested legacy versions (Android 5.1 / API 22), and newer-device status.
- Configurable heartbeat touch path via `--heartbeat-path` or profile `heartbeat_path` (default `/data/local/tmp/adbkit_hb`).
- `default` profile behavior: used when no profile is selected, merged as the base into other profiles (useful for machine-local SDK tool paths).
- ANSI encoding fallback for Windows `arp -a` output in non-English locales.

### Changed

- Removed hardcoded developer SDK paths; Android tool discovery now uses explicit arguments, environment variables, `PATH`, and standard per-user SDK locations.
- Sanitized examples and test fixtures to remove device-specific identifiers.

## 1.0.0

- Initial release: single-transport ADB session with optional heartbeat and transport-only reconnect, verified native/chunked push, verified pull, in-place write, screenshot, logcat, status/metrics, APK inspection and guarded install with post-install verification, structured JSON envelope, exit codes 0/1/2, local profiles.
