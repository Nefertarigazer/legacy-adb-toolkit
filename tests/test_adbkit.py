import hashlib
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from adbkit_lib import cli, install, transfer  # noqa: E402
from adbkit_lib.adb import (  # noqa: E402
    AdbClient,
    DEFAULT_HEARTBEAT_PATH,
    ProcResult,
    _decode,
    _is_transport_failure,
)
from adbkit_lib.errors import AdbKitError, InstallError, TransferError, UsageError  # noqa: E402
from adbkit_lib.util import (  # noqa: E402
    normalize_digest,
    parse_adb_devices,
    parse_adb_mdns,
    parse_battery,
    parse_df,
    parse_ls_size,
    parse_md5,
    parse_meminfo,
    parse_neighbors,
    parse_package_info,
    parse_png_dimensions,
    parse_sha256,
    sh_quote,
)


def make_png(width, height):
    return b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0dIHDR" + width.to_bytes(4, "big") + height.to_bytes(4, "big") + b"\x00" * 16


class FakeClient:
    def __init__(self, files=None, packages=None, network=False):
        self.files = dict(files or {})
        self.packages = dict(packages or {})
        self.adb_path = "adb"
        self.serial = "192.0.2.1:5555" if network else "usb-1"
        self.is_network = network
        self.connected_by_tool = False
        self.heartbeat_proc = None
        self.warnings = []
        self._run_id = "testrun"
        self.shell_calls = []
        self.exec_in_calls = []
        self.recover_calls = 0
        self.pull_native_ok = True
        self.push_native_ok = False

    @property
    def run_id(self):
        return self._run_id

    def shell(self, command, timeout=60, retry_transport=False):
        self.shell_calls.append(command)
        if command.startswith("ls -l "):
            path = command.split("'")[1]
            if path in self.files:
                return ProcResult(0, "-rw-r--r-- 1 root root %d 2026-01-01 00:00 %s\n" % (len(self.files[path]), path), "", False, 1)
            return ProcResult(1, "", "ls: %s: No such file or directory" % path, False, 1)
        if "md5sum" in command or "md5 " in command:
            path = command.split("'")[1]
            data = self.files.get(path)
            if data is None:
                return ProcResult(1, "", "No such file", False, 1)
            return ProcResult(0, hashlib.md5(data).hexdigest() + "  " + path + "\n", "", False, 1)
        if command.startswith("dumpsys package "):
            pkg = command.split()[-1].strip("'")
            if pkg not in self.packages:
                return ProcResult(0, "", "", False, 1)
            info = self.packages[pkg]
            lines = ["Package [%s]" % pkg]
            for key in ("versionName", "versionCode", "lastUpdateTime", "firstInstallTime", "codePath"):
                if key in info:
                    lines.append("    %s=%s" % (key, info[key]))
            return ProcResult(0, "\n".join(lines) + "\n", "", False, 1)
        if command.startswith("pm path "):
            pkg = command.split()[-1].strip("'")
            if pkg in self.packages and "codePath" in self.packages[pkg]:
                return ProcResult(0, "package:%s/base.apk\n" % self.packages[pkg]["codePath"], "", False, 1)
            return ProcResult(1, "", "", False, 1)
        if command.startswith(": > "):
            path = command[4:].strip("'")
            self.files[path] = b""
            return ProcResult(0, "", "", False, 1)
        if command.startswith("rm -f "):
            path = command[6:].strip().strip("'")
            self.files.pop(path, None)
            return ProcResult(0, "", "", False, 1)
        if command.startswith("pm install "):
            remote = command.split()[-1].strip("'")
            data = self.files.get(remote)
            if data is None:
                return ProcResult(1, "", "Failure [INSTALL_FAILED_INVALID_URI]", False, 1)
            pkg = self.current_install_package
            self.packages[pkg] = dict(self.packages.get(pkg, {}))
            self.packages[pkg]["codePath"] = "/data/app/%s-1" % pkg
            self.packages[pkg]["lastUpdateTime"] = "2026-01-02 00:00:00"
            self.files["/data/app/%s-1/base.apk" % pkg] = data
            return ProcResult(0, "Success\n", "", False, 1)
        return ProcResult(0, "", "", False, 1)

    def exec_in(self, remote_command, data, timeout=30):
        self.exec_in_calls.append((remote_command, len(data)))
        path = remote_command.split("'")[1]
        if remote_command.startswith("cat >> "):
            self.files[path] = self.files.get(path, b"") + data
            return ProcResult(0, "", "", False, 1)
        return ProcResult(1, "", "unexpected command", False, 1)

    def push_native(self, local, remote, timeout=120):
        if not self.push_native_ok:
            return ProcResult(1, "", "adb: error: failed to read copy response: EOF", False, 1)
        with open(local, "rb") as f:
            self.files[remote] = f.read()
        return ProcResult(0, "", "", False, 1)

    def pull_native(self, remote, local, timeout=120):
        if not self.pull_native_ok or remote not in self.files:
            return ProcResult(1, "", "remote object does not exist", False, 1)
        with open(local, "wb") as f:
            f.write(self.files[remote])
        return ProcResult(0, "", "", False, 1)

    def _recover_transport(self):
        self.recover_calls += 1


class UtilTests(unittest.TestCase):
    def test_sh_quote(self):
        self.assertEqual(sh_quote(""), "''")
        self.assertEqual(sh_quote("abc"), "'abc'")
        self.assertEqual(sh_quote("a'b c"), "'a'\\''b c'")

    def test_parse_adb_devices(self):
        text = "List of devices attached\n192.0.2.5:5555 device product:x model:y transport_id:1\nABC123 unauthorized usb:1-1\n"
        devs = parse_adb_devices(text)
        self.assertEqual([d["serial"] for d in devs], ["192.0.2.5:5555", "ABC123"])
        self.assertEqual(devs[0]["state"], "device")
        self.assertEqual(devs[1]["state"], "unauthorized")

    def test_parse_adb_mdns(self):
        text = (
            "List of discovered mdns services\n"
            "adb-XYZ\t_adb._tcp.\t192.168.1.20:5555\n"
            "adb-ABC _adb-tls-connect._tcp. 192.168.1.21:37001\n"
            "bad line without address\n"
        )
        items = parse_adb_mdns(text)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["name"], "adb-XYZ")
        self.assertEqual(items[0]["service"], "_adb._tcp.")
        self.assertEqual(items[0]["target"], "192.168.1.20:5555")
        self.assertEqual(items[1]["host"], "192.168.1.21")
        self.assertEqual(items[1]["port"], 37001)

    def test_parse_neighbors_windows_linux_macos(self):
        win = (
            "接口: 192.0.2.10 --- 0x8\n"
            "  Internet 地址         物理地址              类型\n"
            "  198.51.100.20          02-00-00-00-00-01     动态\n"
            "  198.51.100.255         ff-ff-ff-ff-ff-ff     静态\n"
        )
        items = parse_neighbors(win)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["ip"], "198.51.100.20")
        self.assertEqual(items[0]["mac"], "02:00:00:00:00:01")
        self.assertEqual(items[0]["iface"], "192.0.2.10")
        self.assertEqual(items[0]["state"], "dynamic")

        linux = "198.51.100.20 dev wlan0 lladdr 02:00:00:00:00:01 REACHABLE\n"
        items = parse_neighbors(linux)
        self.assertEqual(items[0]["iface"], "wlan0")
        self.assertEqual(items[0]["state"], "reachable")

        macos = "? (198.51.100.20) at 02:00:00:00:00:01 on en0 ifscope [ethernet]\n"
        items = parse_neighbors(macos)
        self.assertEqual(items[0]["iface"], "en0")
        self.assertEqual(items[0]["mac"], "02:00:00:00:00:01")

        self.assertEqual(parse_neighbors("  198.51.100.7  00-00-00-00-00-00  incomplete\n"), [])

    def test_parse_ls_size_old_android_and_gnu(self):
        self.assertEqual(parse_ls_size("-rw-r--r-- root root 12345 2026-12-24 13:54 /data/local/tmp/x"), 12345)
        self.assertEqual(parse_ls_size("-rw-r--r-- 1 shell shell 77 2026-12-24 13:54 /sdcard/x"), 77)
        self.assertEqual(parse_ls_size("-rw-r--r-- 1 shell shell 88 Jan 02 03:04 /x"), 88)
        self.assertIsNone(parse_ls_size("no file"))

    def test_parse_hashes_and_digest(self):
        md5 = "d41d8cd98f00b204e9800998ecf8427e"
        self.assertEqual(parse_md5(md5 + "  /x"), md5)
        sha = "a" * 64
        self.assertEqual(parse_sha256(sha + "  /x"), sha)
        self.assertEqual(normalize_digest("AA:BB"), "aabb")

    def test_parse_package_info(self):
        text = "Package [com.example.app]\n  versionName=1.2.12\n  versionCode=33 targetSdk=34\n  lastUpdateTime=2026-12-24 14:02:30\n  codePath=/data/app/com.example.app-2\n"
        info = parse_package_info(text)
        self.assertEqual(info["versionCode"], "33")
        self.assertEqual(info["versionName"], "1.2.12")
        self.assertEqual(info["codePath"], "/data/app/com.example.app-2")

    def test_parse_png(self):
        self.assertEqual(parse_png_dimensions(make_png(1024, 600)), (1024, 600))
        self.assertIsNone(parse_png_dimensions(b"not a png"))
        self.assertIsNone(parse_png_dimensions(b"\x89PNG\r\n\x1a\nshort"))

    def test_parse_metrics_helpers(self):
        self.assertEqual(parse_battery("Current Battery Service state:\n  level: 80\n  scale: 100\n  temperature: 300\n").get("level"), 80)
        mem = parse_meminfo("MemTotal: 1024 kB\nMemFree: 512 kB\n")
        self.assertEqual(mem["MemTotal"], 1024)
        df = parse_df("Filesystem Size Used Free Blksize\n/dev/block 100 40 60 4096\n")
        self.assertEqual(df["free_kb"], 60)

    def test_transport_failure_detection(self):
        self.assertTrue(_is_transport_failure("error: device offline"))
        self.assertTrue(_is_transport_failure("adb: error: failed to read copy response: EOF") is False)
        self.assertFalse(_is_transport_failure("Success"))

    def test_decode_utf8_then_fallback(self):
        text = "接口: 192.0.2.10 动态"
        self.assertEqual(_decode(text.encode("utf-8")), text)
        self.assertEqual(_decode(text.encode("gbk"), "gbk"), text)
        self.assertIn("192.0.2.10", _decode(text.encode("gbk")))

    def test_heartbeat_path_default_and_override(self):
        self.assertEqual(AdbClient("adb").heartbeat_path, DEFAULT_HEARTBEAT_PATH)
        self.assertEqual(AdbClient("adb", heartbeat_path="/data/local/tmp/custom").heartbeat_path, "/data/local/tmp/custom")


class SettingsTests(unittest.TestCase):
    def test_default_profile_is_merged_into_selected_profile(self):
        profiles = {
            "default": {"adb": "/opt/adb", "heartbeat_path": "/data/local/tmp/shared"},
            "device-a": {"ip": "192.0.2.9", "heartbeat_path": "/data/local/tmp/device-a"},
        }
        with mock.patch.object(cli, "load_profiles", return_value=(profiles, [])), \
             mock.patch.dict(os.environ, {"ADBKIT_DEFAULT_PROFILE": ""}):
            settings = cli.Settings(types.SimpleNamespace(profile=None))
            self.assertEqual(settings.profile_name, "default")
            self.assertEqual(settings.adb, "/opt/adb")
            self.assertEqual(settings.heartbeat_path, "/data/local/tmp/shared")

            settings = cli.Settings(types.SimpleNamespace(profile="device-a"))
            self.assertEqual(settings.profile_name, "device-a")
            self.assertEqual(settings.adb, "/opt/adb")
            self.assertEqual(settings.ip, "192.0.2.9")
            self.assertEqual(settings.heartbeat_path, "/data/local/tmp/device-a")

            settings = cli.Settings(
                types.SimpleNamespace(profile="device-a", heartbeat_path="/data/local/tmp/cli")
            )
            self.assertEqual(settings.heartbeat_path, "/data/local/tmp/cli")


class TransferTests(unittest.TestCase):
    def test_push_chunked_verifies(self):
        with tempfile.TemporaryDirectory() as td:
            local = os.path.join(td, "data.bin")
            data = bytes(range(256)) * 1000
            with open(local, "wb") as f:
                f.write(data)
            client = FakeClient()
            result = transfer.push_file(
                client, local, "/data/local/tmp/data.bin", mode="chunked", chunk_size=122880, warnings=[]
            )
            self.assertEqual(result["mode_used"], "chunked")
            self.assertTrue(result["verified"])
            self.assertTrue(result["hash_verified"])
            self.assertEqual(client.files["/data/local/tmp/data.bin"], data)
            self.assertGreater(len(client.exec_in_calls), 1)
            self.assertEqual(client.exec_in_calls[0][0], "cat >> '/data/local/tmp/data.bin'")

    def test_push_auto_falls_back_from_native(self):
        with tempfile.TemporaryDirectory() as td:
            local = os.path.join(td, "x.bin")
            with open(local, "wb") as f:
                f.write(b"hello world")
            client = FakeClient()
            result = transfer.push_file(client, local, "/tmp/x", mode="auto", chunk_size=4, warnings=[])
            self.assertEqual(result["mode_used"], "chunked")
            self.assertEqual(client.files["/tmp/x"], b"hello world")
            self.assertTrue(result["verified"])

    def test_push_native_mode_failure_does_not_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            local = os.path.join(td, "x.bin")
            with open(local, "wb") as f:
                f.write(b"hello")
            client = FakeClient()
            with self.assertRaises(TransferError):
                transfer.push_file(client, local, "/tmp/x", mode="native", warnings=[])
            self.assertEqual(client.exec_in_calls, [])

    def test_push_detects_corruption(self):
        with tempfile.TemporaryDirectory() as td:
            local = os.path.join(td, "x.bin")
            with open(local, "wb") as f:
                f.write(b"hello")
            client = FakeClient()
            original_exec = client.exec_in

            def corrupt(command, data, timeout=30):
                client.exec_in_calls.append((command, len(data)))
                client.files["/tmp/x"] = b"HELLO"
                return ProcResult(0, "", "", False, 1)

            client.exec_in = corrupt
            with self.assertRaises(TransferError) as ctx:
                transfer.push_file(client, local, "/tmp/x", mode="chunked", warnings=[])
            self.assertEqual(ctx.exception.kind, "verify_failed")

    def test_push_missing_local(self):
        client = FakeClient()
        with self.assertRaises(TransferError) as ctx:
            transfer.push_file(client, "/definitely/not/here", "/tmp/x", warnings=[])
        self.assertEqual(ctx.exception.kind, "local_not_found")

    def test_pull_native_and_size_verify(self):
        with tempfile.TemporaryDirectory() as td:
            local = os.path.join(td, "out.bin")
            client = FakeClient(files={"/tmp/a": b"abc"})
            result = transfer.pull_file(client, "/tmp/a", local, verify=True, warnings=[])
            self.assertEqual(result["mode_used"], "native")
            self.assertTrue(result["verified"])
            with open(local, "rb") as f:
                self.assertEqual(f.read(), b"abc")

    def test_pull_fallback_exec_out(self):
        with tempfile.TemporaryDirectory() as td:
            local = os.path.join(td, "out.bin")
            client = FakeClient(files={"/tmp/a": b"abc"})
            client.pull_native_ok = False

            def fake_run_to_file(args, output_path, timeout):
                with open(output_path, "wb") as f:
                    f.write(b"abc")
                return ProcResult(0, "", "", False, 1)

            with mock.patch.object(transfer, "run_process_to_file", side_effect=fake_run_to_file):
                result = transfer.pull_file(client, "/tmp/a", local, verify=True, warnings=[])
            self.assertEqual(result["mode_used"], "exec-out")
            self.assertTrue(result["size_verified"])

    def test_write_preserves_in_place_and_verifies(self):
        client = FakeClient(files={"/tmp/cfg": b"old content"})
        result = transfer.write_remote_bytes(client, "/tmp/cfg", b"new content", chunk_size=3, warnings=[])
        self.assertEqual(client.files["/tmp/cfg"], b"new content")
        self.assertTrue(result["verified"])
        self.assertTrue(result["hash_verified"])


class InstallTests(unittest.TestCase):
    def _make_apk(self, td, content=b"fake apk bytes"):
        path = os.path.join(td, "app.apk")
        with open(path, "wb") as f:
            f.write(content)
        return path

    def _fake_inspect(self, path, aapt_path=None):
        with open(path, "rb") as f:
            raw = f.read()
        return {
            "path": path,
            "bytes": os.path.getsize(path),
            "md5": hashlib.md5(raw).hexdigest(),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "package": "com.example.app",
            "version_code": "2",
            "version_name": "1.1",
            "min_sdk": "21",
            "target_sdk": "34",
            "aapt": "fake",
            "warnings": [],
        }

    def test_install_verifies_md5(self):
        with tempfile.TemporaryDirectory() as td:
            apk = self._make_apk(td)
            client = FakeClient(packages={"com.example.app": {"codePath": "/data/app/old", "lastUpdateTime": "2026-01-01 00:00:00"}})
            client.current_install_package = "com.example.app"
            with mock.patch.object(install, "inspect_apk", side_effect=self._fake_inspect), \
                 mock.patch.object(install, "get_signers", return_value=([], [])), \
                 mock.patch.object(install, "_device_preflight", return_value={"model": "m", "sdk": "34"}):
                result = install.install_apk(client, apk, warnings=[])
            self.assertTrue(result["verified"])
            self.assertIn("installed_apk_md5", result["verified_by"])
            self.assertNotIn("/data/local/tmp/adbkit-install-testrun.apk", client.files)

    def test_install_rejects_signer_mismatch_before_device(self):
        with tempfile.TemporaryDirectory() as td:
            apk = self._make_apk(td)
            client = FakeClient()
            with mock.patch.object(install, "inspect_apk", side_effect=self._fake_inspect), \
                 mock.patch.object(install, "get_signers", return_value=([{"dn": "CN=x", "sha256": "aa"}], [])):
                with self.assertRaises(InstallError) as ctx:
                    install.install_apk(client, apk, require_signer="bb", warnings=[])
            self.assertEqual(ctx.exception.kind, "signer_mismatch")
            self.assertEqual(client.shell_calls, [])

    def test_install_rejects_debug_signer(self):
        with tempfile.TemporaryDirectory() as td:
            apk = self._make_apk(td)
            client = FakeClient()
            with mock.patch.object(install, "inspect_apk", side_effect=self._fake_inspect), \
                 mock.patch.object(install, "get_signers", return_value=([{"dn": "CN=Android Debug,O=Android,C=US", "sha256": "aa"}], [])):
                with self.assertRaises(InstallError) as ctx:
                    install.install_apk(client, apk, forbid_debug=True, warnings=[])
            self.assertEqual(ctx.exception.kind, "debug_signer")

    def test_install_model_mismatch(self):
        with tempfile.TemporaryDirectory() as td:
            apk = self._make_apk(td)
            client = FakeClient()
            with mock.patch.object(install, "inspect_apk", side_effect=self._fake_inspect), \
                 mock.patch.object(install, "get_signers", return_value=([], [])), \
                 mock.patch.object(install, "_device_preflight", return_value={"model": "other"}):
                with self.assertRaises(InstallError) as ctx:
                    install.install_apk(client, apk, require_model="wanted", warnings=[])
            self.assertEqual(ctx.exception.kind, "model_mismatch")

    def test_install_dry_run_no_device_write(self):
        with tempfile.TemporaryDirectory() as td:
            apk = self._make_apk(td)
            client = FakeClient()
            with mock.patch.object(install, "inspect_apk", side_effect=self._fake_inspect), \
                 mock.patch.object(install, "get_signers", return_value=([{"dn": "CN=x", "sha256": "aa"}], [])), \
                 mock.patch.object(install, "_device_preflight", return_value={"model": "m"}):
                result = install.install_apk(client, apk, dry_run=True, warnings=[])
            self.assertTrue(result["verified"])
            self.assertEqual(client.exec_in_calls, [])
            self.assertFalse(any(cmd.startswith("pm install") for cmd in client.shell_calls))
            self.assertEqual(client.files, {})

    def test_install_max_bytes(self):
        with tempfile.TemporaryDirectory() as td:
            apk = self._make_apk(td, b"x" * 100)
            client = FakeClient()
            with mock.patch.object(install, "inspect_apk", side_effect=self._fake_inspect), \
                 mock.patch.object(install, "get_signers", return_value=([], [])):
                with self.assertRaises(InstallError) as ctx:
                    install.install_apk(client, apk, max_bytes=10, warnings=[])
            self.assertEqual(ctx.exception.kind, "apk_too_large")


class DiscoveryTests(unittest.TestCase):
    def _settings(self):
        return types.SimpleNamespace(adb=None, serial=None, ip=None, port=5555)

    def test_discover_collects_fast_sources(self):
        devices_res = ProcResult(
            0,
            "List of devices attached\n192.168.1.50:5555 device product:x model:y\n",
            "",
            False,
            1,
        )
        mdns_res = ProcResult(
            0,
            "List of discovered mdns services\nadb-X\t_adb._tcp.\t192.168.1.20:5555\n",
            "",
            False,
            1,
        )
        neighbors = [{"ip": "192.168.1.20", "mac": "aa:bb:cc:dd:ee:ff", "iface": "eth0", "state": "reachable"}]
        with mock.patch.object(cli, "find_adb", return_value="adb"), \
             mock.patch.object(cli, "run_process", side_effect=[devices_res, mdns_res]) as rp, \
             mock.patch.object(cli, "_run_neighbor_command", return_value=(neighbors, None)):
            result, client = cli.cmd_discover(
                types.SimpleNamespace(no_mdns=False, no_lan=False), self._settings()
            )
        self.assertIsNone(client)
        self.assertEqual(result["connected"][0]["serial"], "192.168.1.50:5555")
        self.assertEqual(result["mdns"][0]["target"], "192.168.1.20:5555")
        self.assertEqual(result["lan_neighbors"][0]["ip"], "192.168.1.20")
        self.assertEqual(result["mdns_status"], "ok")
        self.assertEqual(result["lan_status"], "ok")
        self.assertEqual(result["next_steps"], [])
        self.assertEqual(
            rp.call_args_list,
            [
                mock.call(["adb", "devices", "-l"], timeout=12),
                mock.call(["adb", "mdns", "services"], timeout=6),
            ],
        )

    def test_discover_empty_gives_next_steps_and_skips(self):
        empty_devices = ProcResult(0, "List of devices attached\n", "", False, 1)
        empty_mdns = ProcResult(0, "List of discovered mdns services\n", "", False, 1)
        with mock.patch.object(cli, "find_adb", return_value="adb"), \
             mock.patch.object(cli, "run_process", side_effect=[empty_devices, empty_mdns]), \
             mock.patch.object(cli, "_run_neighbor_command", return_value=([], "no ip/arp command available")):
            result, _ = cli.cmd_discover(
                types.SimpleNamespace(no_mdns=False, no_lan=False), self._settings()
            )
        self.assertTrue(any("DEVICE-SETUP.md" in step for step in result["next_steps"]))
        self.assertTrue(any("pair" in step for step in result["next_steps"]))
        self.assertEqual(result["lan_status"], "unavailable")

        with mock.patch.object(cli, "find_adb", return_value="adb"), \
             mock.patch.object(cli, "run_process", return_value=empty_devices) as rp, \
             mock.patch.object(cli, "_run_neighbor_command") as neigh:
            result, _ = cli.cmd_discover(
                types.SimpleNamespace(no_mdns=True, no_lan=True), self._settings()
            )
        self.assertEqual(rp.call_count, 1)
        neigh.assert_not_called()
        self.assertEqual(result["mdns_status"], "skipped")
        self.assertEqual(result["lan_status"], "skipped")

    def test_pair_success_and_failure(self):
        ok = ProcResult(0, "Successfully paired to 192.168.1.20:37001 [guid=adb-x]\n", "", False, 1)
        with mock.patch.object(cli, "find_adb", return_value="adb"), \
             mock.patch.object(cli, "run_process", return_value=ok) as rp:
            result, _ = cli.cmd_pair(
                types.SimpleNamespace(target="192.168.1.20:37001", code="123456"), self._settings()
            )
        self.assertTrue(result["paired"])
        rp.assert_called_once_with(["adb", "pair", "192.168.1.20:37001", "123456"], timeout=20)

        bad = ProcResult(1, "", "Failed: Wrong password or connection was dropped.\n", False, 1)
        with mock.patch.object(cli, "find_adb", return_value="adb"), \
             mock.patch.object(cli, "run_process", return_value=bad):
            with self.assertRaises(AdbKitError) as ctx:
                cli.cmd_pair(
                    types.SimpleNamespace(target="192.168.1.20:37001", code="000000"), self._settings()
                )
        self.assertEqual(ctx.exception.kind, "pair_failed")

        with self.assertRaises(UsageError):
            cli.cmd_pair(types.SimpleNamespace(target="192.168.1.20:37001", code=None), self._settings())


class CliTests(unittest.TestCase):
    def _run(self, args):
        env = dict(os.environ)
        env["PYTHONUTF8"] = "1"
        proc = subprocess.run(
            [sys.executable, os.path.join(ROOT, "adbkit.py")] + args,
            capture_output=True, text=True, env=env,
        )
        return proc

    def test_version_json(self):
        proc = self._run(["version", "--json"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["command"], "version")
        self.assertTrue(payload["success"])
        self.assertEqual(payload["error"], None)

    def test_missing_command_exit_code(self):
        proc = self._run([])
        self.assertEqual(proc.returncode, 2)

    def test_unknown_profile_is_json_error(self):
        proc = self._run(["--profile", "no-such-profile", "devices", "--json"])
        self.assertEqual(proc.returncode, 2)
        payload = json.loads(proc.stdout)
        self.assertFalse(payload["success"])
        self.assertEqual(payload["error"]["type"], "usage")

    def test_shell_without_target_is_error_not_traceback(self):
        proc = self._run(["shell", "--serial", "no-such-serial", "echo", "hi", "--json"])
        self.assertEqual(proc.returncode, 1)
        payload = json.loads(proc.stdout)
        self.assertFalse(payload["success"])
        self.assertIsInstance(payload["error"]["type"], str)

    def test_write_requires_content_or_file(self):
        proc = self._run(["write", "/tmp/x", "--serial", "none", "--json"])
        self.assertEqual(proc.returncode, 2)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["error"]["type"], "usage")

    def test_pair_requires_code_json_usage_error(self):
        proc = self._run(["pair", "192.0.2.1:37001", "--json"])
        self.assertEqual(proc.returncode, 2)
        payload = json.loads(proc.stdout)
        self.assertFalse(payload["success"])
        self.assertEqual(payload["error"]["type"], "usage")


if __name__ == "__main__":
    unittest.main(verbosity=2)
