### New Features 🎉

* Added local single-NIC binding, automatic multi-NIC aggregation, and manual multi-NIC bandwidth aggregation with optional virtual adapter visibility for Hyper-V, WSL, Tailscale, and WireGuard By @SaKuraSamui
* Added router multi-WAN aggregation supporting both source-port policy routing and SOCKS5/HTTP proxy outlets, complete with one-click 2/3/4-WAN presets, custom weights, and concurrent connectivity latency tests By @SaKuraSamui
* Added a built-in router configuration generator with automatic LAN IP detection and one-click copy templates for OpenWrt mwan3, OpenWrt sing-box, iKuai port routing, MikroTik RouterOS v7, and OPNsense/pfSense By @SaKuraSamui
* Added adaptive download scheduling that distributes chunks across active links by weight and live throughput, automatically raises low thread counts for multi-link tasks, cools down failing links after consecutive errors, and automatically falls back to the primary link when secondary links hit HTTP 401/403 anti-hotlink checks By @SaKuraSamui
* Added a compact route selector in the New Task dialog header bar and per-task edit dialog with last-used route memory, automatically hiding the local route selector when switching to a NAS target By @SaKuraSamui
* Added built-in plugin update checking in Settings with version comparison, release notes preview, download progress, SHA-256 verification, restart-to-apply staging, and custom update source support By @SaKuraSamui

---

### 新功能 🎉

* 新增本地单网卡指定下载、智能自动叠加与多网卡带宽叠加，支持按需显示 Hyper-V、WSL、Tailscale、WireGuard 等虚拟网卡 By @SaKuraSamui
* 新增路由器多拨叠加，同时支持源端口分流与 SOCKS5/HTTP 代理出口，内置一键 2 拨、3 拨、4 拨预设、权重调节与并发连通性测速 By @SaKuraSamui
* 内置路由器分流配置生成器，自动识别本机局域网 IP 并支持一键复制 OpenWrt mwan3、OpenWrt sing-box、iKuai 端口分流、MikroTik RouterOS v7 与 OPNsense/pfSense 配置模板 By @SaKuraSamui
* 新增动态线路调度与容错保护，按线路权重与实时速率分配分片，选择多线路模式时自动提升偏低的并发线程数，连续失败自动熔断冷却，遇到 HTTP 401/403 防盗链限制时自动回退并锁定主线路继续下载 By @SaKuraSamui
* 在新建任务窗口标题栏与单任务编辑界面加入紧凑的 "线路" 切换入口，支持记住上次线路，并在切换至 NAS 下载目标时自动隐藏本机线路选择器 By @SaKuraSamui
* 在设置页内置插件检查更新功能，支持版本对比、更新日志查看、下载进度显示、SHA-256 校验、重启自动生效以及自定义更新源 By @SaKuraSamui

---

### Downloads

| Platform | Format | Link |
|---|---|---|
| 🧩 Ghost Downloader 3 Feature Pack (`v4.6.0+`) | .zip | [Download](https://github.com/SaKuraSamui/Ghost-Downloader-MultiWAN/releases/download/v0.1.0/multi_wan_pack-0.1.0.zip) |

> [!TIP]
> **Quick Install (Windows PowerShell)** (restart Ghost Downloader 3 after installation):
> ```powershell
> irm https://raw.githubusercontent.com/SaKuraSamui/Ghost-Downloader-MultiWAN/main/scripts/install_multi_wan_pack.ps1 | iex
> ```
>
> **Quick Install (macOS / Linux)**:
> ```bash
> curl -fsSL https://raw.githubusercontent.com/SaKuraSamui/Ghost-Downloader-MultiWAN/main/scripts/install_multi_wan_pack.sh | bash
> ```

---

**Full Changelog**: https://github.com/SaKuraSamui/Ghost-Downloader-MultiWAN/commits/v0.1.0
