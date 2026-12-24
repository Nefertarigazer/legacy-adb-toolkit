# Device discovery and ADB enablement guide

English | [简体中文](DEVICE-SETUP.zh-CN.md)

This guide is for people and AI agents. When `devices` or `discover` cannot find a device, or ADB is not enabled, work through it in order. Do not guess IP addresses, and do not scan the whole subnet.

## 1. Start with fast discovery (no port scan)

```powershell
python adbkit.py devices --json    # same as adb devices -l, milliseconds, only connected devices
python adbkit.py discover --json   # connected devices + adb mdns services + local ARP/neighbor cache
```

`discover` reads only the local neighbor cache and the mDNS service list. It does **not** scan subnets or ports, and usually returns in under a second. Result fields:

- `connected`: connected devices (same as `adb devices -l`)
- `mdns` / `mdns_status`: `_adb._tcp` / `_adb-tls-connect._tcp` services found by `adb mdns services`
- `lan_neighbors` / `lan_status`: IP, MAC, interface, and state entries from the local ARP/neighbor cache. These may be routers, phones, PCs, projectors, and so on; they are not all Android devices.
- `next_steps`: hints for what to do next when nothing is found

If you already know the device's IP, skip discovery and connect directly:

```powershell
python adbkit.py connect 192.168.1.50:5555 --json
```

## 2. New device, or a device with a working USB data connection

1. Enable Developer options: `Settings → About device/About phone → tap "Build number" 7 times`. The path varies by vendor; on some TVs and boxes it lives under "About → Build number" or "System information".
2. Turn on `USB debugging` and connect the device to the PC with a **USB data cable**.
3. When the device asks "Allow USB debugging?", tick the box and allow it. `unauthorized` means the prompt has not been accepted yet.
4. Run:

```powershell
python adbkit.py devices --json
```

`offline` usually clears up after replugging the cable or restarting the adb server. For `unauthorized`, confirm the authorization dialog on the device.

## 3. Legacy network ADB (fixed port, usually 5555)

This applies to devices without a usable USB data port whose system settings expose network ADB:

1. Make sure the device and PC are on the **same LAN** and the router has AP isolation / guest network isolation disabled.
2. Turn on "Network debugging / ADB over network / Remote debugging" in the device settings. The name differs by ROM. Some old devices do not listen on 5555 just because USB debugging is on.
3. Find the device IP from the router's DHCP client list (match by MAC or device name), the `lan_neighbors` field of `discover --json`, or `Settings → About → Status` on the device.
4. Connect:

```powershell
python adbkit.py connect 192.168.1.50:5555 --json
python adbkit.py --serial 192.168.1.50:5555 status --json
```

If `connect` is refused, nothing is listening on 5555 on the device; the IP is not necessarily wrong. Continue with section 4 or 5.

## 4. Newer devices (Android 11+ wireless debugging)

Since Android 11, network ADB uses wireless debugging with a pairing code and a random port that may change after a reboot or a Wi-Fi switch:

1. On the phone/device: `Settings → System → Developer options → Wireless debugging`. On TVs and boxes the entry point may differ.
2. Turn on Wireless debugging, tap "Pair device with pairing code", and note the **pairing address:port** and 6-digit pairing code shown on screen. Keep the pairing dialog open.
3. Pair from the PC (requires platform-tools / adb 30 or newer):

```powershell
python adbkit.py pair 192.168.1.50:37123 --code 123456 --json
```

4. Go back to the Wireless debugging main screen and read the "IP address and port" (the debug port, usually different from the pairing port):

```powershell
python adbkit.py connect 192.168.1.50:5555 --json
```

Notes:

- The pairing port and debug port are not the same. After pairing, `connect` uses the IP:port shown on the main Wireless debugging screen.
- Requires adb >= 30. Older adb builds report `unknown command pair`; update platform-tools.
- Wireless debugging often needs to be re-enabled or re-paired after a device reboot or network change.
- The `mdns` field of `discover --json` may list the Android 11+ `_adb-tls-connect._tcp.` service directly.

## 5. ADB hidden, no USB data port, or no network ADB toggle in settings

This is common on older Chinese TV boxes and projectors: the box only has USB-A ports for flash drives and peripherals (it cannot act as a USB device for a PC), settings has no network ADB switch, or the Developer options entry is hidden.

### 5.1 The idea

Install an "ADB enabler" APK from a **USB flash drive**, run it on the device to set properties and start/restart `adbd`, then take over from the PC over Wi-Fi with `adb connect IP:5555`. This is a general approach, but **whether it works depends on the ROM allowing third-party APK installs, system property writes, and the SELinux policy**. No enabler is guaranteed to work on every device.

### 5.2 Steps

1. Download a trusted APK on the PC (prefer official releases from open-source projects) and record its SHA-256.
2. Prepare a **FAT32** USB flash drive, copy the APK to its root, and eject it safely.
3. Plug the drive into the device and install the APK with the built-in file manager/installer. If you see "unknown sources", allow that source in settings first.
4. Open the app and follow its on-screen instructions. Some devices need one reboot before they listen on 5555.
5. Find the device's Wi-Fi IP (router DHCP list, or the neighbor table in `discover --json` on the PC), then:

```powershell
python adbkit.py connect <device-ip>:5555 --json
```

6. Once it works, continue with your task. Turn off or uninstall the enabler when remote debugging is no longer needed.

### 5.3 What common apps actually do, and their limits

| Type / examples | What it does | Limits and notes |
| --- | --- | --- |
| Developer options shortcuts: ADBHelper (`com.adbhelper.app`), android-tv-developer-enabler (BuddhaYi) | Opens the hidden Developer options / application development settings screen through a system settings Intent | **Does not enable network ADB by itself.** Useful if the device only lacks the Developer options entry; it cannot help if USB debugging is on but 5555 still refuses connections |
| Network ADB enabler: `code-ant/z7x-adb` (open source) | Sets `service.adb.tcp.port`, `persist.adb.tcp.port`, `persist.sys.usb.config`, and `sys.usb.config` via device-side `setprop`, and runs `ctl.start adbd`; retries on boot broadcast | Needs the ROM to allow APK installs, these property writes, and `ctl.start adbd` (many devices need SELinux Permissive or vendor allowances; stock Enforcing retail ROMs may reject it). The old `adbd` process may not listen on 5555 immediately; a reboot is usually needed (`persist.adb.tcp.port` persists across reboots). Port 5555 stays open on the LAN, which is a security risk; turn it off when done |
| SSH fallback: SimpleSSHD (open source, general purpose) | Runs a standard SSH server on the device (default port 2222) for running commands and transferring files | **Not ADB**, and cannot replace the adb protocol. Needs an SSH client and authentication (one-time password or authorized_keys). It is a foreground service; it stops listening only when you tap STOP in its UI |

Extra pitfalls on old devices (using Android 5.1 / API 22 as an example):

- **minSdk too high**: if an APK has `minSdk` 26, the old system installer fails with "There was a problem parsing the package". Rebuild it from source with `minSdk 21` (or no higher than the device API).
- **Signing scheme**: Android versions before 7.0 (API 24) only accept v1 (JAR) signatures. APKs signed only with v2/v3 may fail to install; add a v1 signature when rebuilding.
- **Picky installers**: some old vendor ROMs reject APKs with an empty resource table or missing icon/label resources. Add an `app_name` string and icon resources when rebuilding.
- **Property writes rejected**: if SELinux or the vendor blocks `setprop` or `ctl.start adbd`, the app may show "properties set" while nothing listens on 5555. Test with a reboot first; if it still does not listen, the ROM is blocking it. Do not keep retrying blindly.
- **Reboot to apply**: after writing `persist.adb.tcp.port=5555`, the device usually needs a reboot so `adbd` binds to 5555 at startup.
- **Security**: once network ADB is on, any host on the same LAN that can reach port 5555 can attempt ADB debugging (RSA approval is still required). Use it only on trusted networks and turn it off afterwards.

### 5.4 Safety and boundaries

- Use this only on **your own devices**. Do not install APKs from unknown sources; compare the official SHA-256 after downloading and review permissions/behavior where you can.
- Installing third-party APKs from a USB drive requires explicit user consent. Do not try privilege escalation, exploits, or flashing to bypass system restrictions.
- Do not guess vendor engineering-menu or factory-mode passwords from memory. They differ by model, and a wrong guess can break settings. Ask the user for the model and a screenshot of the settings page, then check official documentation.
- If the device accepts no third-party APKs, rejects property writes, and has no USB data port, the remaining options may be vendor tools, after-sales service, or UART access. Do not promise that hidden ADB can always be enabled remotely.

## 6. Guidance rules for AI agents

When a user says "connect my device" or "debug this device" and `devices` does not list it:

1. Run `python adbkit.py discover --json` first and read `connected`, `mdns`, `lan_neighbors`, and `next_steps`.
2. **Do not scan subnets or port 5555**, do not guess device IPs, and do not treat every host in the neighbor table as a phone or TV.
3. Ask the user for the minimum facts: device type/model, Android version, whether a USB data cable/port is available, whether Developer options / Wireless debugging are visible in settings, and whether the device is on the same Wi-Fi.
4. Guide in this order: USB debugging authorization → network ADB (legacy) → wireless debugging pairing (Android 11+) → USB-drive enabler install (only with user consent and understanding of risks) → SSH/vendor tools as a fallback.
5. Explain the risk at each step: allowing unknown sources, exposing a network ADB port, persistent properties. Suggest turning them off when debugging is done.
6. Never promise that hidden ADB can definitely be brought up on a specific device. Report actual results and failures honestly.

## 7. Compatibility quick reference

| Capability | Legacy devices (e.g. Android 5.1 / API 22) | Newer devices (Android 11+ etc.) |
| --- | --- | --- |
| `devices` / `discover` | `adb devices -l` works; mDNS may be empty; neighbor cache works | Works; wireless debugging may appear in mDNS |
| USB debugging | Works (requires a USB data cable) | Works |
| Network ADB | Fixed port 5555 (must be enabled on the device) | Wireless debugging: `pair` + `connect` on a random port; usually needs re-pairing after reboot |
| `shell` / `screenshot` / `logcat` / `metrics` | Works; some commands depend on the old busybox/toolbox | Works; `logcat -v time` and similar output may differ slightly |
| `push` / `pull` / `write` | Large `adb push` operations may hit EOF; the toolkit falls back to chunked `exec-in` with verification; prefer `--transfer-mode chunked` | Native `adb push`/`pull` is usually stable and preferred. System `/data/app` may be unreadable for hashing, but `/data/local/tmp` and `/sdcard` work |
| Hash verification | May only have `md5` or `md5sum`, with no `sha256sum`; otherwise falls back to size verification with a warning | Usually has `md5sum`/`sha256sum`; after a non-root install, `/data/app/.../base.apk` may be unreadable, so verification falls back to `Success` + `dumpsys package` + `lastUpdateTime` |
| `install` | Verified working; watch APK minSdk, v1 signing, and vendor installer limits | Works in principle; APKs must target the newer system/permissions; install verification may fall back to dumpsys |

Bottom line: the project's focus is **reliable debugging of legacy devices and old ROMs**, the area most general-purpose ADB tools overlook. Newer devices also work through `pair`, mDNS discovery, and install-verification fallbacks.
