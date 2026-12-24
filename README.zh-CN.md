# adbkit — 通用 ADB 诊断、传输与安装工具包

[English](README.md) | 简体中文

`adbkit` 是面向老 Android 设备与日常多设备调试的通用 ADB 工具包，沉淀自老旧投影仪和电视盒子的实际调试经验，保留了在真机上验证过的机制：

- 每次调用只选定并维护一个 ADB 传输
- 可选持久心跳 shell，减少设备端空闲回收导致的会话断开
- 仅在真实传输失败时自动重连
- 分块 `exec-in` 写入 + 设备端大小/哈希校验，适配旧 Android ROM 上 `adb push` 大文件不稳的问题
- APK 安装前后校验（包名、`codePath/base.apk` MD5、`lastUpdateTime`），可选的签名/机型/大小门禁
- 纯 Python 标准库实现，无第三方依赖，Windows / Linux / macOS 均可用

它不绑定任何特定设备型号、应用包名、IP 或签名；这些通过命令行参数或本地 profile 提供。

## 适用场景

- 调试 Android 投影仪、电视和电视盒子，尤其是老型号：厂商 ROM 上 `adb push` 不稳定、缺少 shell 工具或哈希命令、没有可用的 USB 数据口，或者 ADB 被隐藏或未开启。
- 在老设备上可靠地推送/拉取文件、原地替换配置、截图、抓取 logcat、查看健康指标，以及带门禁的 APK 安装。
- 给其他 AI agent 或脚本提供统一的工作流（JSON 信封、结构化错误、`AGENTS.md` / `SKILL.md`）。
- 普通 Android 手机、平板及新设备也可通过标准 ADB 命令使用。

## 设备支持与验证版本

- **主要目标：老 Android 设备 / 老厂商 ROM。** 本项目在 Android 5.1（API 22）投影仪上做过真机验证，覆盖 `status`、`shell`、`logcat`、`metrics`、`screenshot`、`write`、带校验的分块 `push`、带哈希校验的 `pull`，以及带门禁的 `install --dry-run`。
- **内置老设备适配：** 原生 `adb push` 大文件失败时自动回退分块 `adb exec-in` 并校验；用 `ls -l` + `md5sum`/`md5` 校验大小与哈希，不要求设备有 `sha256sum`；安装后用 `codePath/base.apk` MD5 / `lastUpdateTime` 校验；shell 引号和命令检查也照顾旧 ROM 限制。
- **新设备（Android 11+ 等）：** `status` / `shell` / `logcat` / `screenshot` / `metrics` / `push` / `pull` / `write` / `install` 等核心命令使用标准 ADB 接口，预期可以正常使用；`push`/`pull` 会优先原生方式。Android 11+ 无线调试通过 `pair` + 随机端口 `connect` 支持。本项目尚未在真实现代设备上验证：`pair` 流程目前只有单元测试覆盖，现代厂商 ROM 的行为可能有差异。非 root 新设备上安装后的 `/data/app/.../base.apk` 可能无法被 shell 读取哈希，此时安装校验会回退到 `Success` + `dumpsys package` + `lastUpdateTime`。
- **尚未验证：** Android 5.1（API 22）更老的版本没有做过真机测试；如果设备 shell 特殊或缺少 `sh`/`ls`/哈希工具，校验能力可能只剩有限部分。

## 环境要求

- Python 3.8+（Windows 上用 `python` 或 `py`，不要用 WindowsApps 的 `python3` 别名）
- Android `adb`（platform-tools）
- 可选：Android build-tools 中的 `aapt`/`aapt2`、`apksigner`（用于 APK 信息解析与签名校验）

查找顺序：

- `adb`：`--adb` → `ADBKIT_ADB` → `ADB` → `ANDROID_HOME`/`ANDROID_SDK_ROOT` 下 `platform-tools` → `PATH` → 常见 SDK 安装路径
- `aapt`/`apksigner`：`--aapt`/`--apksigner` → `ADBKIT_AAPT`/`ADBKIT_APKSIGNER` → SDK `build-tools` 各版本 → `PATH`

## 快速开始

```powershell
# 查看设备（等价 adb devices -l，毫秒级，不扫网段）
python adbkit.py devices --json

# 快速发现：已连接设备 + adb mdns services + 本机 ARP/邻居缓存（不扫描端口）
python adbkit.py discover --json

# 设备概览 / 某个包的信息
python adbkit.py --serial 192.168.1.50:5555 status --json
python adbkit.py --serial 192.168.1.50:5555 status --package com.example.app --json

# 网络设备连接 / 断开（单次操作）
python adbkit.py connect 192.168.1.50:5555 --json
python adbkit.py disconnect 192.168.1.50:5555 --json

# Android 11+ 无线调试：先用配对码配对，再 connect 到无线调试页显示的调试端口
python adbkit.py pair 192.168.1.50:37123 --code 123456 --json
python adbkit.py connect 192.168.1.50:5555 --json

# 执行设备 shell（命令含空格/操作符时请整体加引号）
python adbkit.py --serial 192.168.1.50:5555 shell "getprop ro.product.model" --json

# 健康指标
python adbkit.py --serial 192.168.1.50:5555 metrics --json

# 截图（PNG；自动尝试 remote-png，再尝试 exec-out）
python adbkit.py --serial 192.168.1.50:5555 screenshot .\shot.png --json

# logcat 快照或定时采样；--grep 是宿主机侧正则
python adbkit.py --serial 192.168.1.50:5555 logcat --grep "ActivityManager|AndroidRuntime" --max-lines 200 --out .\logcat.txt --json
python adbkit.py --serial 192.168.1.50:5555 logcat --duration 3 --grep "ActivityManager" --max-lines 20 --json

# 校验传输
python adbkit.py --serial 192.168.1.50:5555 push .\local.bin /data/local/tmp/local.bin --transfer-mode auto --json
python adbkit.py --serial 192.168.1.50:5555 pull /data/local/tmp/local.bin .\pulled.bin --verify-hash --json
python adbkit.py --serial 192.168.1.50:5555 write /data/local/tmp/cfg.ini --content "key=value" --json
python adbkit.py --serial 192.168.1.50:5555 write /data/local/tmp/cfg.bin --file .\local.bin --json

# 安装（先 dry-run 检查）
python adbkit.py --serial 192.168.1.50:5555 install .\app.apk --package com.example.app --require-model ExampleTV --dry-run --json
python adbkit.py --serial 192.168.1.50:5555 install .\app.apk --package com.example.app --require-signer <SHA256> --require-model ExampleTV --forbid-debug --json
```

在 Linux/macOS 上把 `python` 换成 `python3` 即可。

## 命令说明

### 会话与设备选择

每个命令只服务一个目标。目标来源优先级：

1. `--serial`（USB serial、`host:port` 或模拟器 serial）
2. `--ip` + `--port`（port 默认 5555）
3. `--profile NAME`（或环境变量 `ADBKIT_DEFAULT_PROFILE`）
4. 未指定时，仅当 `adb devices` 恰好有一个设备才自动选中；多个设备会报 `multiple_devices`

设备发现：

- `devices`：只执行 `adb devices -l`，读取 adb server 已维护的连接列表，毫秒级返回，不做网络扫描。
- `discover`：快速本地发现，结果包含 `connected`（已连接设备）、`mdns` / `mdns_status`（`adb mdns services`）、`lan_neighbors` / `lan_status`（操作系统 ARP/邻居缓存，例如 Windows `arp -a`、Linux `ip neigh`、macOS `arp -an`，只读本机缓存，不向局域网发包扫描）、`next_steps`（没有发现时的下一步提示）。`--no-mdns` / `--no-lan` 可跳过对应部分。
- `pair TARGET --code CODE`：调用 `adb pair` 配对 Android 11+ 无线调试（需 adb >= 30）。配对端口和之后 `connect` 的调试端口通常不同，且重启或切换 Wi-Fi 后可能变化。
- 找不到设备、或设备没开 ADB / ADB 被隐藏时，按 [DEVICE-SETUP.zh-CN.md](DEVICE-SETUP.zh-CN.md) 的排查顺序处理；不要扫描网段猜 IP。

长会话机制：

- 默认启动持久心跳 shell：`while true; do touch /data/local/tmp/adbkit_hb ...; sleep 15; done`。该路径可通过 `--heartbeat-path` 或 profile 的 `heartbeat_path` 修改（例如某些设备上的看门狗脚本监视固定路径时）；在普通设备上它只是 `/data/local/tmp` 下的临时文件，无副作用。
- 心跳只保持当前 ADB 传输活跃，不会产生额外连接。
- 命令执行中只有检测到真实传输错误（offline / closed / reset / protocol fault 等）才重连一次；普通业务错误不会重连。
- 仅当本次运行自己建立了网络连接，且未传 `--keep` 时，结束时才 `adb disconnect`；已有连接不会被动断开。
- `--no-heartbeat` 可关闭心跳；`--keep` 保留本次建立或重连的网络连接。
- 需要在同一个 Python 进程里连续做多步操作时，建议直接使用 `adbkit_lib` API（见 `AGENTS.md`），只开一个 `AdbClient` 和一个心跳。

### profiles

不要把设备信息写进要提交的文件。支持以下位置（按加载顺序，后者覆盖前者）：

1. 用户配置：Windows `%APPDATA%\adbkit\profiles.json`；Linux/macOS `$XDG_CONFIG_HOME/adbkit/profiles.json` 或 `~/.config/adbkit/profiles.json`
2. 工具包目录 `profiles.json`
3. 工具包目录 `profiles.local.json`（已 `.gitignore`）
4. 环境变量 `ADBKIT_PROFILES` 指定的一个或多个 JSON 文件（按 `os.pathsep` 分隔）

格式示例见 `profiles.example.json`：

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

可用的 profile 字段包括：`serial`、`ip`、`port`、`adb`、`heartbeat_interval`、`heartbeat_path`、`connect_timeout`、`chunk_size`、`hash`、`transfer_mode`、`keep_connection`、`no_heartbeat`、`timeout`、`require_model`、`require_signer`、`forbid_debug`、`max_bytes`、`apksigner`、`aapt`。

如果 profile 文件里定义了名为 `default` 的 profile，它在未指定 `--profile` 时直接使用；指定其他 profile 时会先合并 `default`，再用该 profile 覆盖。因此可以把本机 `adb`/`apksigner`/`aapt` 路径和默认心跳参数放在本地 `profiles.local.json` 的 `default` 中，把设备地址放在各个设备 profile 中。

### 设备未出现 / ADB 未开启

完整排查与操作步骤见 [DEVICE-SETUP.zh-CN.md](DEVICE-SETUP.zh-CN.md)，要点：

1. **USB**：开启开发者选项和 USB 调试，并在设备上允许 RSA 授权弹窗。
2. **老式网络 ADB**：设备与电脑同一局域网、路由器未开 AP 隔离；设备端开启网络 ADB 后 `connect <IP>:5555`。被拒绝说明设备端 5555 没监听，不是 IP 问题。
3. **Android 11+ 无线调试**：开启无线调试 → 用配对码 `pair <IP>:<配对端口> --code <码>` → 再 `connect <IP>:<调试端口>`。
4. **ADB 被隐藏 / 没有 USB 数据口**：可用 U 盘安装可信的 ADB 开启器 APK（如 `code-ant/z7x-adb`，通过设置 `service.adb.tcp.port`/`persist.adb.tcp.port` 并 `ctl.start adbd` 拉起网络 ADB）。老设备常需 `minSdk <= 设备 API`、v1 签名、非空资源表；是否成功取决于 ROM 是否允许安装第三方 APK、写系统属性以及 SELinux 策略。ADBHelper、android-tv-developer-enabler 只是打开开发者选项的快捷入口，本身不开启网络 ADB；SimpleSSHD 是通用 SSH 兜底，不是 ADB。细节、风险和给 AI 的引导规则都在 [DEVICE-SETUP.zh-CN.md](DEVICE-SETUP.zh-CN.md)。

### 兼容性：老设备优先，新设备也可用

- **老设备 / 老 ROM 是主要目标**（在 Android 5.1 / API 22 投影仪上验证；也适用于老电视盒子）：验证过 `push` 大文件失败自动回退分块 `exec-in` 并校验大小/哈希；哈希优先 `md5sum`/`md5`，没有 `sha256sum` 也能工作；`install` 通过 `codePath/base.apk` MD5、`lastUpdateTime` 和 `pm install` 输出验证。旧 ROM 建议显式 `--transfer-mode chunked`。
- **新设备（Android 11+ 等）**：`status` / `shell` / `logcat` / `screenshot` / `metrics` / `push` / `pull` / `write` / `install` 等核心命令均使用标准 ADB 接口，可正常使用；`push`/`pull` 会优先原生方式。主要差异是网络连接改为无线调试，需要 `pair` + 随机端口 `connect`（见上）。非 root 新设备上安装后的 `/data/app/.../base.apk` 可能无法被 shell 读取哈希，此时 `install` 会给出警告并回退到 `Success` + `dumpsys package` + `lastUpdateTime` 验证（查看 `verified_by` / `warnings`）。本项目尚未在真实现代设备上实测，厂商 ROM 行为可能有差异。
- 详细对照见 [DEVICE-SETUP.zh-CN.md](DEVICE-SETUP.zh-CN.md) 第 7 节。

### 传输命令

- `push LOCAL REMOTE`：默认 `--transfer-mode auto`，先尝试原生 `adb push`，失败或校验不通过则回退分块写入；`chunked` 只走分块写入，`native` 只走原生 `adb push`。
- 分块写入默认 `--chunk-size 122880`（120 KiB，旧 ROM 上验证安全的值），每块通过 `adb exec-in sh -c "cat >> ..."` 追加，先预创建或截断远端文件。
- 校验：`ls -l` 读取远端大小 + 设备端 `md5sum`/`md5`（或 `sha256sum`/`sha256`，由 `--hash` 选择）比对。若设备没有可用哈希工具，会给出警告并只保留大小校验（`hash_available=false`、`hash_verified=false`、`verified=true`）。
- `pull REMOTE LOCAL`：优先原生 `adb pull`，失败回退 `exec-out cat`；校验远端大小，`--verify-hash` 额外校验 `--hash` 算法。
- `write REMOTE --content TEXT | --file PATH`：用 `cat >>` 分块原地写入并截断原文件，保留已有文件的属主和权限；这是为替换配置或文件但保留 owner/mode 设计的。它不是原子替换，重要文件建议先 `pull` 备份；路径不存在时会创建新文件。
- 所有传输结果都在 `result` 中包含 `mode_used`、`bytes`、`chunks`、`verified`、`size_verified`、`hash_verified`、`hash_available`、`remote_hash`、`local_hash`、`warnings`。

### 安装命令

`install APK [--package PKG]` 流程：

1. 本地解析 APK（`md5`、`sha256`、aapt/aapt2 的包名/版本/minSdk/targetSdk）
2. 读取 `apksigner` 证书；若给了 `--require-signer`，不匹配立即失败，不会碰设备；`--forbid-debug` 拒绝 `CN=Android Debug`
3. 设备预检（型号、SDK、ABI、root、`/data` 空间）；`--require-model` 不匹配立即失败
4. 读取安装前 `dumpsys package` 信息（若已安装）
5. 上传到 `/data/local/tmp/adbkit-install-<runid>.apk`（使用与 push 相同的校验传输）
6. 执行 `pm install -r <remote>`（保留数据，不清除、不强行停止应用）
7. 轮询 `dumpsys package`：优先比对 `codePath/base.apk` 的 MD5（失败时用 `pm path` 回退）；若设备无 MD5 工具，则结合 `Success` 输出、`codePath` 和变化的 `lastUpdateTime` 判定；最后尝试 `lastUpdateTime` 变化
8. 无论成功失败，`finally` 中清理 `/data/local/tmp/adbkit-install-<runid>.apk`

`--dry-run` 只做 1–4 步，严格只读，适合先检查包名、版本、签名、机型和空间。

注意：`--require-signer` 要求能找到 `apksigner`；如果没装 build-tools 或找不到，会报 `signer_required`，而不是跳过校验。没有传 `--require-signer` 时，找不到 `apksigner` 只会在 `warnings` 中提示。

### 其他命令

- `status [--package PKG]`：设备型号/厂商/SDK/版本/ABI/显示 ID/时区/uptime/root，可附带包信息。
- `metrics [--package PKG]`：uptime、loadavg、内存、`/data` 容量、电池、温度；可附带 `dumpsys meminfo` 摘录。
- `shell COMMAND`：执行设备 shell 命令；`returncode` 保留在 `result` 中，传输或超时错误才使命令失败。
- `logcat`：默认 `logcat -d -v time` 快照；`--duration N` 用设备端后台 `logcat` + `sleep N` + `kill` 定时采样；`--grep` 宿主端正则过滤，`--max-lines` 只截取返回文本（`lines_total` 反映过滤后总数），`--out` 保存全部过滤后文本。
- `screenshot PATH`：优先设备端 `screencap -p` 到临时文件再 `pull`，失败回退 `exec-out screencap -p`；用 PNG 签名和 IHDR 校验并返回宽高；结束时清理设备临时 PNG。

## JSON 契约与退出码

所有命令在 `--json` 下输出一个 JSON 信封：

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

失败时：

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

退出码：

- `0`：成功
- `1`：运行期错误（设备、传输、安装、校验、超时等）
- `2`：用法错误（参数或子命令错误、未知 profile、缺少必要参数）

`device.heartbeat` 表示本次会话是否成功启动过持久心跳 shell。`device.serial` 为 `null`（顶层为 `null`）时代表没有建立会话（如 `devices`/`connect` 命令）。

## 常见错误与排查

| 错误 type | 含义 / 处理 |
| --- | --- |
| `adb_not_found` | 找不到 adb：传 `--adb PATH` 或设置 `ADBKIT_ADB` / `ANDROID_HOME` |
| `multiple_devices` | 同时连接多个设备：用 `--serial` 或 profile 指定 |
| `device_not_found` / `device_not_ready` | 目标不在线；先跑 `discover --json`，检查网络 ADB 或 USB 授权；按 [DEVICE-SETUP.zh-CN.md](DEVICE-SETUP.zh-CN.md) 排查 |
| `device_unauthorized` | 需要在设备上确认 USB 调试授权 |
| `connect_failed` | `adb connect` 后设备未就绪；检查 IP 或端口、设备端网络 ADB 是否真的在监听 |
| `pair_failed` / `pair_timeout` | 无线调试配对失败：核对配对码和配对端口、保持配对弹窗打开、确认 adb >= 30 |
| `signer_required` / `signer_mismatch` | 找不到 `apksigner` 或签名与 `--require-signer` 不一致；先 `--dry-run` 查看 `signers` |
| `debug_signer` | `--forbid-debug` 拒绝了 Android Debug 证书 |
| `model_mismatch` | `--require-model` 与设备 `ro.product.model` 不一致 |
| `verify_failed` | 传输或安装校验失败；看 `result` 中的 `remote_bytes`/`remote_hash`/`local_hash`/`package_after` |
| `transfer_failed` | 分块或原生传输失败；旧 ROM 建议 `--transfer-mode chunked` |

## 安全与边界

- 不要提交 `profiles.local.json`、`profiles.json` 或包含密钥和内网信息的配置；`.gitignore` 已忽略它们。
- `shell` 和 `write` 可以修改设备；修改系统文件或配置前先用 `pull` 备份，并确认目标路径。
- `install` 默认保留数据（`pm install -r`），不会执行 `pm clear` 或强制停止应用。
- `push`/`pull` 使用 `sh_quote` 处理 POSIX 单引号，避免路径中的空格或引号注入；设备端命令仍应只接受可信输入。
- 本工具包不包含任何私有仓库代码或签名私钥。

## 单元测试

```powershell
python -m unittest discover -s tests -v
```

测试覆盖：shell 引号、adb devices / md5 / sha256 / package / PNG / metrics / mDNS / ARP 邻居解析、分块传输与校验、原生回退、损坏检测、安装门禁与校验、设备发现、无线配对参数、profile 合并、CLI JSON/退出码。CI 配置见 `.github/workflows/tests.yml`。

## 许可证

MIT License，见 [LICENSE](LICENSE)。本项目与 Google/Android 官方无关；`adb` 属于 Android platform-tools。

## 目录结构

```
adbkit.py                  命令行入口
adbkit_lib/
  adb.py                   adb 进程封装、单传输、重连、心跳
  transfer.py              分块 push/pull/write 与校验
  install.py               APK 检查、签名门禁、安装与验证
  cli.py                   参数解析、命令分发、JSON 信封
  util.py                  解析/哈希/引号工具
  errors.py                结构化错误
tests/test_adbkit.py       标准库 unittest
profiles.example.json      配置示例（不含真实设备信息）
AGENTS.md                  给后续 AI 的使用说明书
SKILL.md                   简洁技能卡片
README.md                  英文 README（默认首页）
README.zh-CN.md            简体中文 README
DEVICE-SETUP.md            设备发现、ADB 开启（含老设备/隐藏 ADB）与兼容性指南（英文）
DEVICE-SETUP.zh-CN.md      简体中文设备指南
LICENSE                    MIT 许可证
CHANGELOG.md               版本变更记录
.github/workflows/tests.yml  CI 测试
```
