<div align="center">

<img src="docs/images/icon.png" alt="Ghost Downloader Multi-WAN" width="112" height="112" />

# Ghost Downloader Multi-WAN Pack

适用于 [Ghost Downloader 3](https://github.com/XiaoYouChR/Ghost-Downloader-3) 的 **多网卡与路由器多拨带宽叠加** 功能包（`multi_wan_pack`）

<p>
<a href="https://github.com/SaKuraSamui/Ghost-Downloader-MultiWAN/stargazers"><img src="https://m3-markdown-badges.vercel.app/stars/1/2/SaKuraSamui/Ghost-Downloader-MultiWAN" alt="GitHub Stars" height="30" /></a>
<a href="https://github.com/SaKuraSamui/Ghost-Downloader-MultiWAN/issues"><img src="https://m3-markdown-badges.vercel.app/issues/1/2/SaKuraSamui/Ghost-Downloader-MultiWAN" alt="GitHub Issues" height="30" /></a>
<a href="LICENSE"><img src="https://ziadoua.github.io/m3-Markdown-Badges/badges/LicenceGPLv3/licencegplv32.svg" alt="GPLv3 License" height="30" /></a>
<img src="https://ziadoua.github.io/m3-Markdown-Badges/badges/Python/python2.svg" alt="Python" height="30" />
</p>

[下载发布版](https://github.com/SaKuraSamui/Ghost-Downloader-MultiWAN/releases) | [反馈问题](https://github.com/SaKuraSamui/Ghost-Downloader-MultiWAN/issues) | [上游项目](https://github.com/XiaoYouChR/Ghost-Downloader-3)

<br />

<img src="docs/images/multi-wan-draft.png" alt="Ghost Downloader Multi-WAN Pack 新建任务标题栏线路切换" width="100%" />

</div>

## 核心特性

* **本地单网卡与多网卡叠加**：支持 **默认（系统路由）**、**智能自动叠加**（检测到多张可用网卡时自动聚合，单网卡自动回退系统路由）、**单网卡指定下载** 与 **本地多网卡叠加**（按网卡链路速率加权聚合），并可按需显示 Hyper-V、WSL、Tailscale、WireGuard 等虚拟网卡。
* **路由器多拨叠加与配置生成器**：支持 **路由器源端口分流（`src_port`）** 与 **代理出口（SOCKS5 / HTTP，如 OpenWrt `sing-box` / `mihomo` / `microsocks`）** 两类线路通道；内置一键 2 拨 / 3 拨 / 4 拨预设、权重调节与并发连通性测速，并自动识别本机局域网 IP，一键生成 **OpenWrt `mwan3`**、**OpenWrt `sing-box`**、**iKuai 端口分流**、**MikroTik RouterOS v7** 与 **OPNsense / pfSense** 分流配置模板。
* **智能动态调度与容错保护**：
  * **动态线程分配**：结合线路权重、当前并发连接数与实时速率滑动测速，动态为每个下载分片分配最优出口。
  * **并发线程自动提升**：选择多网卡叠加、智能叠加或路由器多拨时，若任务并发数偏低将自动提升（按通道数自动调整，最高 16 线程），避免多线路无法跑满。
  * **异常熔断与防盗链自动回退**：单条线路连续失败 3 次自动熔断冷却 30 秒，优先切往健康线路；遇到绑定 IP 的防盗链资源（副线路返回 HTTP `401` / `403`）时，自动回退并锁定主线路继续下载。
* **非侵入标题栏切换与 PC / NAS 自动联动**：在新建任务窗口标题栏无侵入嵌入紧凑的 "线路" 下拉选择器，并支持在单任务编辑界面独立修改线路与记住上次线路；与桌面端 NAS 互联功能包配合使用时，切换到 NAS 目标自动隐藏本机线路按钮，切回本机自动恢复。
* **原生风格插件检查更新**：对齐 Ghost Downloader 3 原生 `UpdateService` 体验，在设置页直接查看当前版本、异步检查更新、浏览更新日志、下载校验（SHA-256）并暂存至待安装目录，重启软件后自动完成升级；同时支持自定义 GitHub 仓库（`owner/repo`）、Releases API 或 `versions.json` 更新源。

## 界面预览

<table>
  <tr>
    <td width="50%" align="center">
      <img src="docs/images/multi-wan-settings.png" alt="多网卡与多拨叠加设置页" />
      <br /><sub><b>设置页：默认线路模式、路由器模板与原生插件检查更新</b></sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/images/multi-wan-channels.png" alt="路由器多拨线路池与连通性测试" />
      <br /><sub><b>路由器多拨线路池：一键多拨预设、端口段/代理配置与连通性测速</b></sub>
    </td>
  </tr>
</table>

## 安装方式

**环境要求**：Ghost Downloader 3 `v4.6.0+`（依赖内置 `http_pack`，当前版本 `v0.1.1`）。

### 方式一：下载 Release 压缩包手动安装（推荐）

1. 前往 [Releases](https://github.com/SaKuraSamui/Ghost-Downloader-MultiWAN/releases) 下载最新版 `multi_wan_pack-0.1.1.zip`（或对应最新版本的 `multi_wan_pack-<version>.zip`）。
2. 解压至 Ghost Downloader 3 的功能包目录：
   * **Windows**：`%LOCALAPPDATA%\GhostDownloader\features\multi_wan_pack`
   * **macOS**：`~/Library/Application Support/GhostDownloader/features/multi_wan_pack`
   * **Linux**：`~/.local/share/GhostDownloader/features/multi_wan_pack`
3. 确保目录内直接包含 `manifest.toml` 与 `pack.py`（避免多余嵌套目录），重启 Ghost Downloader 3 即可生效。

### 方式二：PowerShell 一键安装（Windows）

```powershell
irm https://raw.githubusercontent.com/SaKuraSamui/Ghost-Downloader-MultiWAN/main/scripts/install_multi_wan_pack.ps1 | iex
```

如需指定本地 zip 包或卸载，可下载脚本后运行：

```powershell
.\scripts\install_multi_wan_pack.ps1 -ZipPath .\multi_wan_pack-0.1.1.zip
.\scripts\install_multi_wan_pack.ps1 -Uninstall
```

### 方式三：Shell 一键安装（macOS / Linux）

```bash
curl -fsSL https://raw.githubusercontent.com/SaKuraSamui/Ghost-Downloader-MultiWAN/main/scripts/install_multi_wan_pack.sh | bash
```

> 安装完成后重启 Ghost Downloader 3 即可在 **设置 -> 多网卡与多拨叠加** 以及新建任务窗口标题栏看到功能入口。

## 配置与使用指南

### 1. 本地单网卡 / 多网卡叠加

1. 打开新建任务窗口，点击标题栏右侧的 **"线路"** 下拉按钮。
2. 根据需求选择：
   * **智能自动叠加**：本机接入多张网卡（如双网口、有线 + Wi-Fi / 5G USB 共享）时自动叠加，单网卡时回退默认路由。
   * **本地多网卡叠加**：强制聚合当前所有可用网关网卡。
   * **单网卡下载**：从子菜单指定某张网卡独立跑下载。
3. 如需在列表中显示 Hyper-V、WSL、Tailscale、WireGuard 等虚拟网卡，可在 **设置 -> 多网卡与多拨叠加** 中开启 **"显示虚拟网卡"**。

### 2. 路由器多拨叠加（OpenWrt / iKuai / RouterOS / OPNsense）

1. 打开 **设置 -> 多网卡与多拨叠加 -> 路由器多拨线路池**（或直接从新建任务 "线路" 菜单进入）。
2. 点击 **"一键 2 拨 / 3 拨 / 4 拨"** 快速生成源端口分流线路（默认端口段 `41000-41999`、`42000-42999` ...），或将出口类型切换为 **代理出口（SOCKS5 / HTTP）** 指向路由器的 `sing-box` / `mihomo` / `microsocks` 端口。
3. 打开 **"路由器分流配置生成器"**，确认本机局域网 IP 后选择对应的路由器系统，点击 **"复制配置"** 并应用到路由器：
   * **OpenWrt `mwan3`**：直接通过 SSH 粘贴执行 UCI 规则并重启 `mwan3`。
   * **OpenWrt `sing-box`**：生成按端口绑定不同 `pppoe-vwan` 出口的 `socks` 入站配置。
   * **iKuai（爱快）**：按指引在 `流控分流 -> 分流设置 -> 端口分流` 添加对应源端口段规则。
   * **MikroTik RouterOS v7**：生成独立路由表与 `mangle` 源端口标记规则（注意在 FastTrack 中排除已标记流量）。
   * **OPNsense / pfSense**：按指引在 `Firewall -> Rules -> LAN` 为各源端口段指定对应 WAN 网关（注意在顶部保留内网放行规则）。
4. 返回线路池点击 **"连通性测试"** 验证每条线路连通与延迟，保存后在新建任务时选择 **"路由器多拨叠加"** 即可。

### 3. 插件检查更新

在 **设置 -> 多网卡与多拨叠加 -> 插件更新** 中点击 **"检查更新"** 即可自动检测 `SaKuraSamui/Ghost-Downloader-MultiWAN` 的新版本；如需指定自定义仓库或镜像源，可在 **"插件更新源"** 填入 `owner/repo` 或自定义 `versions.json` 地址。

## 开源协议与致谢

基于 [GNU GPL v3.0](LICENSE) 开源。功能包架构与下载引擎来自上游 [XiaoYouChR/Ghost-Downloader-3](https://github.com/XiaoYouChR/Ghost-Downloader-3)。
