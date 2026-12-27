### Improvements 🔧

* Improved reliability of applying the selected network route from the New Task dialog when switching or closing the dialog By @SaKuraSamui
* Added clearer runtime routing logs to make troubleshooting multi-WAN connections easier By @SaKuraSamui
* Improved clean shutdown when closing Ghost Downloader while active connections are open By @SaKuraSamui

### Bug Fixes 🐛

* Fixed compatibility with newer Ghost Downloader 3 (`v4.7.1+`) browser emulation profiles so downloads no longer fail on startup By @SaKuraSamui
* Fixed Bilibili video downloads failing to start when multi-WAN routing is enabled, supporting direct multi-WAN routing for Bilibili MCDN streams and automatic fallback to the system proxy when direct DNS resolution or connection fails By @SaKuraSamui

---

### 改进 🔧

* 提升在新建任务窗口中切换或关闭对话框时传递所选网络线路的可靠性 By @SaKuraSamui
* 优化多线连接运行时的路由日志输出，方便排查多线网络问题 By @SaKuraSamui
* 优化在仍有活跃连接时关闭 Ghost Downloader 的退出清理体验 By @SaKuraSamui

### 问题修复 🐛

* 修复与新版 Ghost Downloader 3 (`v4.7.1+`) 浏览器模拟配置的兼容性问题，解决下载任务启动即失败的问题 By @SaKuraSamui
* 修复开启多线分流时哔哩哔哩视频下载无法启动的问题，支持哔哩哔哩 MCDN 流的多线直连分流，并在直连域名解析或连接失败时自动回退到系统代理 By @SaKuraSamui

---

### Downloads

| Platform | Format | Link |
|---|---|---|
| 🧩 Ghost Downloader 3 Feature Pack (`v4.6.0+`) | .zip | [Download](https://github.com/SaKuraSamui/Ghost-Downloader-MultiWAN/releases/download/v0.1.1/multi_wan_pack-0.1.1.zip) |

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

**Full Changelog**: https://github.com/SaKuraSamui/Ghost-Downloader-MultiWAN/compare/v0.1.0...v0.1.1
