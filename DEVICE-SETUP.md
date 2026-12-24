# 设备发现与 ADB 开启指南（含老设备 / 隐藏 ADB）

这份文档给人和 AI agent 共用：当 `devices` / `discover` 找不到设备，或设备没有开启 ADB 时，按顺序排查，不要猜 IP，也不要扫描整个网段。

## 1. 先做快速发现（不扫端口）

```powershell
python adbkit.py devices --json    # 等价于 adb devices -l，毫秒级，只看已连接设备
python adbkit.py discover --json   # 已连接设备 + adb mdns services + 本机 ARP/邻居缓存
```

`discover` 只读取本机已有的邻居缓存和 mDNS 服务列表，**不会对子网或端口做扫描**，通常在 1 秒内返回。结果字段：

- `connected`：已连接设备（同 `adb devices -l`）
- `mdns` / `mdns_status`：`adb mdns services` 发现的 `_adb._tcp` / `_adb-tls-connect._tcp` 服务
- `lan_neighbors` / `lan_status`：本机 ARP/邻居缓存里的 IP、MAC、接口、状态（可能是路由器、手机、电脑、投影仪等，不等于都是 Android 设备）
- `next_steps`：没有任何发现时给出的下一步提示

如果目标设备已知在某个 IP，也可以跳过发现，直接：

```powershell
python adbkit.py connect 192.168.1.50:5555 --json
```

## 2. 设备是全新的或能连 USB 数据线

1. 打开开发者选项：`设置 → 关于设备/关于手机 → 连续点按“版本号”7 次`（不同厂商路径略有差异；部分电视/盒子在“关于 → 版本号”或“系统信息”里）。
2. 打开 `USB 调试` / `USB Debugging`，用**能传数据的 USB 线**连电脑。
3. 设备弹出“允许 USB 调试吗？”时勾选并允许（`unauthorized` 表示还没点允许）。
4. 再运行：

```powershell
python adbkit.py devices --json
```

`offline` 通常重新插拔或重启 adb server 后再试；`unauthorized` 在设备上确认授权弹窗。

## 3. 老式“网络 ADB”（固定端口，常见 5555）

适用于没有可用 USB 数据口、但系统设置里能打开网络 ADB 的设备：

1. 确认设备与电脑在**同一个局域网**，路由器没有开启 AP 隔离/访客网络隔离。
2. 在设备设置里打开“网络调试 / ADB over network / 远程调试”（不同 ROM 名称不同）。有些老设备只开了“USB 调试”并不会监听 5555。
3. 获取设备 IP：路由器后台的 DHCP 客户端列表（按 MAC/名称找）、`discover --json` 的 `lan_neighbors`、或设备 `设置 → 关于 → 状态`。
4. 连接：

```powershell
python adbkit.py connect 192.168.1.50:5555 --json
python adbkit.py --serial 192.168.1.50:5555 status --json
```

如果 `connect` 被拒绝（connection refused），说明设备端 5555 没有监听，不是 IP 错；继续看第 4 或第 5 节。

## 4. 新设备（Android 11+ 无线调试）

Android 11 起，网络 ADB 改为“无线调试 + 配对码”，端口是随机的，而且重启/切换 Wi-Fi 后可能变化：

1. 手机/设备：`设置 → 系统 → 开发者选项 → 无线调试`（TV/盒子的入口位置可能不同）。
2. 打开“无线调试”，点“使用配对码配对设备”，记下屏幕上的 **配对地址:端口** 和 6 位配对码；配对弹窗要保持打开。
3. 在电脑上配对（需要 platform-tools / adb 30 或更新）：

```powershell
python adbkit.py pair 192.168.1.50:37123 --code 123456 --json
```

4. 回到“无线调试”主页面，查看“IP 地址和端口”（调试端口，通常不是配对端口）：

```powershell
python adbkit.py connect 192.168.1.50:5555 --json
```

说明：

- 配对端口和调试端口不是同一个端口；配对成功后 `connect` 用的是主页面显示的 IP:端口。
- 需要 adb >= 30；旧 adb 会报 `unknown command pair`，更新 platform-tools 即可。
- 无线调试在设备重启或切换网络后经常需要重新打开/重新配对。
- `discover --json` 的 `mdns` 里可能会直接出现 Android 11+ 的 `_adb-tls-connect._tcp.` 服务。

## 5. ADB 被藏起来、没有 USB 数据口，或设置页里没有网络 ADB

这种情况常见于老国产电视盒子/投影仪：机身只有 USB-A（只能插 U 盘/外设，不能当从设备连电脑），系统设置里没有网络 ADB 开关，或者只有被藏起来的开发者选项。

### 5.1 思路

通过 **U 盘安装一个“开启网络 ADB”的 APK**，在设备本地运行它来设置属性并启动/重启 `adbd`，然后电脑通过 Wi-Fi 用 `adb connect IP:5555` 接管。这是一条通用方法，但**是否成功取决于 ROM 是否允许安装第三方 APK、是否允许写入系统属性以及 SELinux 策略**，不是所有设备都保证有效。

### 5.2 操作步骤

1. 在电脑上下载可信来源的 APK（优先开源项目官方 Release），记录并核对 SHA-256。
2. 准备 **FAT32** U 盘，把 APK 拷到根目录，安全弹出。
3. U 盘插到设备上，用设备自带的文件管理器/安装器安装 APK；如果提示“未知来源”，需先在设置里允许该来源安装。
4. 打开该 App，按界面提示操作；有些设备需要重启一次才会监听 5555。
5. 查看设备的 Wi-Fi IP（路由器 DHCP 列表，或电脑上 `discover --json` 看邻居表），然后：

```powershell
python adbkit.py connect <设备IP>:5555 --json
```

6. 验证成功后再进行后续操作；不需要远程调试时可关闭/卸载相关 App。

### 5.3 常见 App 的真实作用与限制

| 类型 / 例子 | 作用 | 限制 / 注意 |
| --- | --- | --- |
| 开发者选项快捷入口：ADBHelper（`com.adbhelper.app`）、android-tv-developer-enabler（BuddhaYi） | 只是用系统设置 Intent 打开隐藏的“开发者选项/应用开发设置”页面 | **本身不会开启网络 ADB**。如果设备只是缺开发者选项入口有用；如果 USB 调试开了但 5555 仍拒绝，它们解决不了问题 |
| 网络 ADB 开启器：`code-ant/z7x-adb`（开源） | 通过设备端 `setprop` 设置 `service.adb.tcp.port`、`persist.adb.tcp.port`、`persist.sys.usb.config`、`sys.usb.config`，并执行 `ctl.start adbd`；带开机广播重试 | 需要 ROM 允许安装 APK、允许写这些属性并允许 `ctl.start adbd`（很多设备需 SELinux Permissive 或厂商放行，普通 Enforcing 零售机可能无效）。运行后 `adbd` 旧进程可能不立刻监听 5555，通常需要重启设备（`persist.adb.tcp.port` 会持久化）。端口 5555 会持续对局域网开放，存在安全风险，用完应关闭 |
| SSH 兜底：SimpleSSHD（开源，通用） | 在设备上起一个标准 SSH 服务（默认 2222），可用来执行命令/传文件 | **不是 ADB**，不能替代 adb 协议；需要 SSH 客户端和认证（一次性密码或 authorized_keys）；它是前台服务，必须在其界面点 STOP 才会停止监听 |

老设备额外坑（以 Android 5.1 / API 22 为例）：

- **minSdk 太高装不上**：如果 APK 的 `minSdk` 是 26，老系统安装器会报“解析包时出现问题/解析失败”；需要能从源码重新编译成 `minSdk 21`（或 ≤ 设备 API）的版本。
- **签名方案**：Android 7.0（API 24）之前只认 v1（JAR）签名；只带 v2/v3 的 APK 可能安装失败，需要补 v1 签名。
- **安装器挑剔**：部分国产老 ROM 会拒绝资源表为空或缺少 icon/label 资源的 APK；重新编译时补上 `app_name` 和图标资源即可。
- **属性写入失败**：如果 `setprop` 或 `ctl.start adbd` 被 SELinux/厂商拒绝，App 可能显示“属性已设置”但 5555 仍不监听；先用重启验证，仍不行就说明 ROM 限制，不要反复硬试。
- **重启生效**：`persist.adb.tcp.port=5555` 写入后通常要重启设备，`adbd` 启动时才会绑定 5555。
- **安全**：网络 ADB 一旦开启，同一局域网内任何能连上 5555 的主机都可以尝试 ADB 调试（仍需确认 RSA 授权）；只在自己可信网络使用，调试完关闭/清理。

### 5.4 安全与边界

- 只在**自己的设备**上使用；不要安装来源不明的 APK；下载后核对官方 SHA-256 并尽量检查权限/行为。
- U 盘安装第三方 APK 需要用户明确同意；不要为了绕过系统限制去尝试提权、漏洞利用或刷机。
- 不要凭记忆猜厂商工程菜单/工厂模式密码；不同型号不同，猜错可能改坏设置。让用户提供型号和设置页截图，再按官方资料处理。
- 无法安装第三方 APK、无法写入属性、且没有 USB 数据口的设备，可能只能走厂商工具/售后或拆机 UART，不要承诺一定能远程开启。

## 6. 给 AI agent 的引导规则

当用户说“连接我的设备/调试某台设备”，而 `devices` 没有列出设备时：

1. 先运行 `python adbkit.py discover --json`，读取 `connected`、`mdns`、`lan_neighbors`、`next_steps`。
2. **不要扫描网段或 5555 端口**，不要乱猜设备 IP，不要把邻居表里的所有主机都当成手机/电视。
3. 向用户确认最少信息：设备类型/型号、Android 版本、是否能插 USB 数据线、设置里有没有开发者选项/无线调试、是否同一 Wi-Fi。
4. 按顺序引导：USB 调试授权 → 网络 ADB（老设备）→ 无线调试配对（Android 11+）→ U 盘安装开启器（仅在用户同意并理解风险时）→ SSH/厂商工具兜底。
5. 解释每一步的风险：允许未知来源安装、网络 ADB 暴露端口、持久化属性；完成调试后建议关闭。
6. 不能用“肯定可以”承诺隐藏 ADB 一定能在某台设备上拉起；把实测结果和失败原因说清楚。

## 7. 兼容性速查

| 能力 | 老设备（如 Android 5.1 / API 22） | 新设备（Android 11+ 等） |
| --- | --- | --- |
| `devices` / `discover` | `adb devices -l` 可用；mDNS 可能为空；邻居表可用 | 可用；无线调试可能出现在 mDNS |
| USB 调试 | 可用（需能连 USB 数据线） | 可用 |
| 网络 ADB | 支持固定端口 5555（需设备端开启） | 改为无线调试：`pair` + `connect` 随机端口，通常需要重新配对 |
| `shell` / `screenshot` / `logcat` / `metrics` | 可用；个别命令依赖旧版 busybox/toolbox | 可用；`logcat -v time` 等输出可能略有差异 |
| `push` / `pull` / `write` | `adb push` 大文件可能 EOF，工具自动回退分块 `exec-in` 并校验；优先 `--transfer-mode chunked` | 原生 `adb push`/`pull` 一般稳定，自动优先原生；系统 `/data/app` 可能无权限读哈希，但传 `/data/local/tmp`、`/sdcard` 没问题 |
| 哈希校验 | 可能只有 `md5` 或 `md5sum`，没有 `sha256sum`；都没有则退化为大小校验并警告 | 通常有 `md5sum`/`sha256sum`；非 root 安装后 `/data/app/.../base.apk` 可能不可读，回退用 `Success` + `dumpsys package` + `lastUpdateTime` 验证 |
| `install` | 已验证可用；注意 APK 的 minSdk、v1 签名、系统安装器限制 | 可用；注意 APK 需适配新系统 targetSdk/权限；安装校验可能只用 dumpsys 回退 |

结论：项目的重点仍然是**老设备/老 ROM 的可靠调试**（这也是大多数通用 ADB 工具照顾不到的场景）；同时通过 `pair`、mDNS 发现和安装校验回退，新设备也能正常使用。
