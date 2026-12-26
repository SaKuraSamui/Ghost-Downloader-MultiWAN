from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import TYPE_CHECKING

from PySide6.QtCore import QCoreApplication, Qt, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QFont
from PySide6.QtWidgets import (
    QApplication,
    QGridLayout,
    QHBoxLayout,
    QListWidgetItem,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CheckBox,
    ComboBox,
    ComboBoxSettingCard,
    FluentIcon,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    ListWidget,
    MessageBox,
    MessageBoxBase,
    PlainTextEdit,
    PrimaryPushButton,
    PushButton,
    PushSettingCard,
    SettingCard,
    SpinBox,
    SubtitleLabel,
    SwitchSettingCard,
)

from app.services.update_service import UpdateState
from app.view.components.setting_card_group import CollapsibleSettingCardGroup
from app.view.components.setting_cards import LineEditSettingCard

from .models import (
    ChannelSpec,
    buildDefaultRouterChannels,
    buildRouterChannelsPreset,
)
from .nic_windows import detectPrimaryLanIp
from .router_templates import (
    buildIkuaiPortRouteTemplate,
    buildOpenWrtMwan3Template,
    buildOpenWrtSingBoxTemplate,
    buildOpnsenseTemplate,
    buildRouterOsTemplate,
)
from .scheduler import probeChannel
from .updater import MultiWanUpdateService, PackUpdateInfo

if TYPE_CHECKING:
    from .config import MultiWanConfig


ROUTER_TEMPLATE_OPTIONS = (
    ("OpenWrt mwan3", "openwrt_mwan3"),
    ("OpenWrt sing-box", "openwrt_singbox"),
    ("iKuai 端口分流", "ikuai"),
    ("MikroTik RouterOS v7", "routeros"),
    ("OPNsense / pfSense", "opnsense"),
)

CHANNEL_KIND_OPTIONS = (
    ("路由器源端口分流 (src_port)", "src_port"),
    ("代理出口 (SOCKS5 / HTTP)", "proxy"),
)


def formatChannelSummary(channel: ChannelSpec, probeStatus: str = "") -> str:
    stateText = "已启用" if channel.enabled else "已禁用"
    if channel.kind == "proxy":
        endpointText = f"代理 {channel.proxyUrl or '未填写'}"
    else:
        endpointText = f"端口分流 {channel.portStart}-{channel.portEnd}"
    base = f"[{stateText}] {channel.name} | {endpointText} | 权重 {channel.weight}"
    if probeStatus:
        return f"{base} | {probeStatus}"
    return base


def createNextChannelSpec(existing: list[ChannelSpec]) -> ChannelSpec:
    existingIds = {ch.id for ch in existing}
    index = len(existing) + 1
    while f"wan{index}" in existingIds:
        index += 1
    portStart = min(64000, 40000 + index * 1000)
    portEnd = min(65535, portStart + 999)
    return ChannelSpec(
        id=f"wan{index}",
        name=f"宽带线路 {index} (WAN{index})",
        kind="src_port",
        weight=1,
        enabled=True,
        portStart=portStart,
        portEnd=portEnd,
    )


class _ChannelProbeWorker(QThread):
    """Background thread probing enabled router channels concurrently."""

    channelProbed = Signal(str, bool, float, str)
    allFinished = Signal(int, int)

    def __init__(self, channels: list[ChannelSpec], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._channels = [replace(ch) for ch in channels]

    def run(self) -> None:
        okCount, totalCount = asyncio.run(self._probeAll())
        self.allFinished.emit(okCount, totalCount)

    async def _probeAll(self) -> tuple[int, int]:
        if not self._channels:
            return 0, 0

        async def probeOne(channel: ChannelSpec) -> bool:
            try:
                ok, latencyMs, message = await probeChannel(channel)
            except Exception as exc:
                ok, latencyMs, message = False, 0.0, str(exc) or "测试异常"
            self.channelProbed.emit(channel.id, ok, latencyMs, message)
            return ok

        results = await asyncio.gather(*(probeOne(ch) for ch in self._channels))
        return sum(1 for ok in results if ok), len(self._channels)


class RouterChannelDialog(MessageBoxBase):
    """Dialog for managing multi-WAN router channels (src_port PBR or proxy URL)."""

    def __init__(self, config: MultiWanConfig, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._config = config
        self._channels: list[ChannelSpec] = [
            replace(ch) for ch in config.loadRouterChannels()
        ]
        self._probeResults: dict[str, str] = {}
        self._probeWorker: _ChannelProbeWorker | None = None
        self._isSyncingForm = False

        self.titleLabel = SubtitleLabel("路由器多拨线路池", self)
        self.descLabel = CaptionLabel(
            "配置多条宽带出口线路，支持路由器源端口分流 (src_port) 或代理出口 (如 OpenWrt sing-box / mihomo / microsocks)",
            self,
        )
        self.addButton = PushButton(FluentIcon.ADD, "新增线路", self)
        self.deleteButton = PushButton(FluentIcon.DELETE, "删除线路", self)
        self.testButton = PushButton(FluentIcon.SPEED_HIGH, "连通性测试", self)
        self.resetButton = PushButton(FluentIcon.SYNC, "恢复默认", self)
        self.toolbarLayout = QHBoxLayout()

        self.presetLabel = CaptionLabel("快捷预设:", self)
        self.preset2Button = PushButton("一键 2 拨", self)
        self.preset3Button = PushButton("一键 3 拨", self)
        self.preset4Button = PushButton("一键 4 拨", self)
        self.presetLayout = QHBoxLayout()

        self.channelList = ListWidget(self)

        self.nameLabel = BodyLabel("线路名称", self)
        self.nameEdit = LineEdit(self)
        self.enabledCheckBox = CheckBox("启用该线路", self)

        self.kindLabel = BodyLabel("出口类型", self)
        self.kindCombo = ComboBox(self)
        self.weightLabel = BodyLabel("权重", self)
        self.weightSpin = SpinBox(self)

        self.portLabel = BodyLabel("源端口范围", self)
        self.portStartSpin = SpinBox(self)
        self.portArrowLabel = BodyLabel("->", self)
        self.portEndSpin = SpinBox(self)
        self.portRowWidget = QWidget(self)
        self.portRowLayout = QHBoxLayout(self.portRowWidget)

        self.proxyLabel = BodyLabel("代理地址", self)
        self.proxyEdit = LineEdit(self)

        self.formLayout = QGridLayout()

        self._initWidget()
        self._initLayout()
        self._bind()
        self._reloadList(selectRow=0 if self._channels else -1)

    def _initWidget(self) -> None:
        self.widget.setFixedWidth(680)
        self.yesButton.setText("保存")
        self.cancelButton.setText("取消")

        self.descLabel.setWordWrap(True)
        self.channelList.setFixedHeight(165)

        for label, kind in CHANNEL_KIND_OPTIONS:
            self.kindCombo.addItem(label, userData=kind)

        self.weightSpin.setRange(1, 100)
        self.portStartSpin.setRange(1024, 65534)
        self.portEndSpin.setRange(1025, 65535)

        self.nameEdit.setPlaceholderText("例如 宽带线路 1 (WAN1)")
        self.proxyEdit.setPlaceholderText(
            "例如 socks5://192.168.1.1:10801 或 http://192.168.1.1:7890"
        )

    def _initLayout(self) -> None:
        self.toolbarLayout.setContentsMargins(0, 0, 0, 0)
        self.toolbarLayout.setSpacing(8)
        self.toolbarLayout.addWidget(self.addButton)
        self.toolbarLayout.addWidget(self.deleteButton)
        self.toolbarLayout.addStretch(1)
        self.toolbarLayout.addWidget(self.testButton)
        self.toolbarLayout.addWidget(self.resetButton)

        self.presetLayout.setContentsMargins(0, 0, 0, 0)
        self.presetLayout.setSpacing(8)
        self.presetLayout.addWidget(self.presetLabel)
        self.presetLayout.addWidget(self.preset2Button)
        self.presetLayout.addWidget(self.preset3Button)
        self.presetLayout.addWidget(self.preset4Button)
        self.presetLayout.addStretch(1)

        self.portRowLayout.setContentsMargins(0, 0, 0, 0)
        self.portRowLayout.setSpacing(8)
        self.portRowLayout.addWidget(self.portStartSpin, 1)
        self.portRowLayout.addWidget(self.portArrowLabel)
        self.portRowLayout.addWidget(self.portEndSpin, 1)

        self.formLayout.setContentsMargins(0, 4, 0, 0)
        self.formLayout.setHorizontalSpacing(12)
        self.formLayout.setVerticalSpacing(10)

        self.formLayout.addWidget(self.nameLabel, 0, 0)
        self.formLayout.addWidget(self.nameEdit, 0, 1)
        self.formLayout.addWidget(self.enabledCheckBox, 0, 2, 1, 2)

        self.formLayout.addWidget(self.kindLabel, 1, 0)
        self.formLayout.addWidget(self.kindCombo, 1, 1)
        self.formLayout.addWidget(self.weightLabel, 1, 2)
        self.formLayout.addWidget(self.weightSpin, 1, 3)

        self.formLayout.addWidget(self.portLabel, 2, 0)
        self.formLayout.addWidget(self.portRowWidget, 2, 1, 1, 3)

        self.formLayout.addWidget(self.proxyLabel, 3, 0)
        self.formLayout.addWidget(self.proxyEdit, 3, 1, 1, 3)

        self.formLayout.setColumnStretch(1, 2)
        self.formLayout.setColumnStretch(3, 1)

        self.viewLayout.addWidget(self.titleLabel)
        self.viewLayout.addWidget(self.descLabel)
        self.viewLayout.addLayout(self.toolbarLayout)
        self.viewLayout.addLayout(self.presetLayout)
        self.viewLayout.addWidget(self.channelList)
        self.viewLayout.addLayout(self.formLayout)

    def _bind(self) -> None:
        self.addButton.clicked.connect(self._onAddChannel)
        self.deleteButton.clicked.connect(self._onDeleteChannel)
        self.testButton.clicked.connect(self._onTestConnectivity)
        self.resetButton.clicked.connect(self._onResetChannels)
        self.preset2Button.clicked.connect(lambda _=False: self._applyPreset(2))
        self.preset3Button.clicked.connect(lambda _=False: self._applyPreset(3))
        self.preset4Button.clicked.connect(lambda _=False: self._applyPreset(4))
        self.channelList.currentRowChanged.connect(self._onSelectionChanged)

        self.nameEdit.textChanged.connect(self._onFormEdited)
        self.enabledCheckBox.stateChanged.connect(self._onFormEdited)
        self.kindCombo.currentIndexChanged.connect(self._onFormEdited)
        self.weightSpin.valueChanged.connect(self._onFormEdited)
        self.portStartSpin.valueChanged.connect(self._onFormEdited)
        self.portEndSpin.valueChanged.connect(self._onFormEdited)
        self.proxyEdit.textChanged.connect(self._onFormEdited)

    def done(self, code: int) -> None:
        self._detachProbeWorker()
        super().done(code)

    def validate(self) -> bool:
        for index, channel in enumerate(self._channels, start=1):
            if not channel.name.strip():
                self._showWarning(f"第 {index} 条线路的名称不能为空")
                self.channelList.setCurrentRow(index - 1)
                return False
            if channel.kind == "proxy":
                url = channel.proxyUrl.strip()
                if not url or "://" not in url:
                    self._showWarning(
                        f'线路 "{channel.name}" 的代理地址格式不正确，请填写如 socks5://192.168.1.1:10801'
                    )
                    self.channelList.setCurrentRow(index - 1)
                    return False
            else:
                if channel.portStart < 1024 or channel.portEnd > 65535 or channel.portStart >= channel.portEnd:
                    self._showWarning(
                        f'线路 "{channel.name}" 的源端口范围无效，请确保起始端口小于结束端口'
                    )
                    self.channelList.setCurrentRow(index - 1)
                    return False

        self._config.saveRouterChannels(self._channels)
        return True

    def _showWarning(self, message: str) -> None:
        InfoBar.warning(
            title="配置校验未通过",
            content=message,
            orient=Qt.Orientation.Horizontal,
            isClosable=True,
            duration=3000,
            position=InfoBarPosition.TOP,
            parent=self,
        )

    def _reloadList(self, selectRow: int = -1) -> None:
        self.channelList.blockSignals(True)
        self.channelList.clear()
        for channel in self._channels:
            status = self._probeResults.get(channel.id, "")
            self.channelList.addItem(
                QListWidgetItem(formatChannelSummary(channel, status))
            )
        self.channelList.blockSignals(False)

        if 0 <= selectRow < len(self._channels):
            self.channelList.setCurrentRow(selectRow)
            self._loadFormFromChannel(self._channels[selectRow])
        elif self._channels:
            self.channelList.setCurrentRow(0)
            self._loadFormFromChannel(self._channels[0])
        else:
            self._loadFormFromChannel(None)

    def _refreshChannelRow(self, channelId: str) -> None:
        for idx, channel in enumerate(self._channels):
            if channel.id == channelId:
                item = self.channelList.item(idx)
                if item is not None:
                    status = self._probeResults.get(channelId, "")
                    item.setText(formatChannelSummary(channel, status))
                break

    def _setFormEnabled(self, isEnabled: bool) -> None:
        for widget in (
            self.nameEdit,
            self.enabledCheckBox,
            self.kindCombo,
            self.weightSpin,
            self.portStartSpin,
            self.portEndSpin,
            self.proxyEdit,
        ):
            widget.setEnabled(isEnabled)
        self.deleteButton.setEnabled(isEnabled)

    def _updateKindVisibility(self, kind: str) -> None:
        isProxy = kind == "proxy"
        self.portLabel.setVisible(not isProxy)
        self.portRowWidget.setVisible(not isProxy)
        self.proxyLabel.setVisible(isProxy)
        self.proxyEdit.setVisible(isProxy)

    def _loadFormFromChannel(self, channel: ChannelSpec | None) -> None:
        self._isSyncingForm = True
        try:
            if channel is None:
                self._setFormEnabled(False)
                self.nameEdit.setText("")
                self.enabledCheckBox.setChecked(False)
                self.kindCombo.setCurrentIndex(0)
                self.weightSpin.setValue(1)
                self.portStartSpin.setValue(41000)
                self.portEndSpin.setValue(41999)
                self.proxyEdit.setText("")
                self._updateKindVisibility("src_port")
                return

            self._setFormEnabled(True)
            self.nameEdit.setText(channel.name)
            self.enabledCheckBox.setChecked(channel.enabled)
            kindIndex = 1 if channel.kind == "proxy" else 0
            self.kindCombo.setCurrentIndex(kindIndex)
            self.weightSpin.setValue(max(1, int(channel.weight)))
            self.portStartSpin.setValue(max(1024, int(channel.portStart or 41000)))
            self.portEndSpin.setValue(max(1025, int(channel.portEnd or 41999)))
            self.proxyEdit.setText(channel.proxyUrl)
            self._updateKindVisibility(channel.kind)
        finally:
            self._isSyncingForm = False

    def _onSelectionChanged(self, row: int) -> None:
        if 0 <= row < len(self._channels):
            self._loadFormFromChannel(self._channels[row])
        else:
            self._loadFormFromChannel(None)

    def _onFormEdited(self, *_args) -> None:
        if self._isSyncingForm:
            return
        row = self.channelList.currentRow()
        if not (0 <= row < len(self._channels)):
            return

        kind = "proxy" if self.kindCombo.currentIndex() == 1 else "src_port"
        self._updateKindVisibility(kind)

        channel = self._channels[row]
        channel.name = self.nameEdit.text().strip()
        channel.enabled = self.enabledCheckBox.isChecked()
        channel.kind = kind
        channel.weight = self.weightSpin.value()
        channel.portStart = self.portStartSpin.value()
        channel.portEnd = self.portEndSpin.value()
        channel.proxyUrl = self.proxyEdit.text().strip()
        self._probeResults.pop(channel.id, None)

        item = self.channelList.item(row)
        if item is not None:
            item.setText(formatChannelSummary(channel))

    def _onAddChannel(self) -> None:
        newChannel = createNextChannelSpec(self._channels)
        self._channels.append(newChannel)
        self._reloadList(selectRow=len(self._channels) - 1)

    def _onDeleteChannel(self) -> None:
        row = self.channelList.currentRow()
        if not (0 <= row < len(self._channels)):
            return
        removed = self._channels.pop(row)
        self._probeResults.pop(removed.id, None)
        nextRow = min(row, len(self._channels) - 1)
        self._reloadList(selectRow=nextRow)

    def _onResetChannels(self) -> None:
        self._channels = buildDefaultRouterChannels()
        self._probeResults.clear()
        self._reloadList(selectRow=0 if self._channels else -1)

    def _applyPreset(self, count: int) -> None:
        self._channels = buildRouterChannelsPreset(count)
        self._probeResults.clear()
        self._reloadList(selectRow=0 if self._channels else -1)
        InfoBar.success(
            title=f"已应用 {count} 拨预设",
            content=f"已生成 {count} 条路由器源端口分流线路，点击保存生效",
            orient=Qt.Orientation.Horizontal,
            isClosable=True,
            duration=2500,
            position=InfoBarPosition.TOP,
            parent=self,
        )

    def _onTestConnectivity(self) -> None:
        if self._probeWorker is not None and self._probeWorker.isRunning():
            return
        enabledChannels = [ch for ch in self._channels if ch.enabled]
        if not enabledChannels:
            InfoBar.warning(
                title="无可测试线路",
                content="请至少启用一条路由器线路后再执行连通性测试",
                orient=Qt.Orientation.Horizontal,
                isClosable=True,
                duration=2500,
                position=InfoBarPosition.TOP,
                parent=self,
            )
            return

        for ch in enabledChannels:
            self._probeResults[ch.id] = "测试中..."
            self._refreshChannelRow(ch.id)

        self.testButton.setEnabled(False)
        self.testButton.setText("测试中...")

        worker = _ChannelProbeWorker(enabledChannels, self)
        worker.channelProbed.connect(self._onChannelProbed)
        worker.allFinished.connect(self._onProbeFinished)
        worker.finished.connect(worker.deleteLater)
        self._probeWorker = worker
        worker.start()

    def _onChannelProbed(self, channelId: str, ok: bool, latencyMs: float, message: str) -> None:
        if ok:
            statusText = f"连通 {latencyMs:.0f}ms"
        else:
            shortMsg = message.strip() or "连接失败"
            if len(shortMsg) > 24:
                shortMsg = shortMsg[:23] + "..."
            statusText = f"失败: {shortMsg}"
        self._probeResults[channelId] = statusText
        self._refreshChannelRow(channelId)

    def _onProbeFinished(self, okCount: int, totalCount: int) -> None:
        self._probeWorker = None
        self.testButton.setEnabled(True)
        self.testButton.setText("连通性测试")
        if okCount == totalCount and totalCount > 0:
            InfoBar.success(
                title="连通性测试完成",
                content=f"全部 {okCount}/{totalCount} 条已启用线路连通正常",
                orient=Qt.Orientation.Horizontal,
                isClosable=True,
                duration=3000,
                position=InfoBarPosition.TOP,
                parent=self,
            )
        else:
            InfoBar.warning(
                title="连通性测试完成",
                content=f"{okCount}/{totalCount} 条已启用线路连通，请检查失败线路配置",
                orient=Qt.Orientation.Horizontal,
                isClosable=True,
                duration=3500,
                position=InfoBarPosition.TOP,
                parent=self,
            )

    def _detachProbeWorker(self) -> None:
        worker = self._probeWorker
        self._probeWorker = None
        if worker is None:
            return
        try:
            worker.channelProbed.disconnect(self._onChannelProbed)
        except (RuntimeError, TypeError):
            pass
        try:
            worker.allFinished.disconnect(self._onProbeFinished)
        except (RuntimeError, TypeError):
            pass


class RouterTemplateDialog(MessageBoxBase):
    """Dialog for generating copyable router PBR / proxy configs for multi-WAN aggregation."""

    def __init__(self, config: MultiWanConfig, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._config = config

        self.titleLabel = SubtitleLabel("路由器分流配置生成器", self)
        self.lanIpLabel = BodyLabel("本机局域网 IP", self)
        self.lanIpEdit = LineEdit(self)
        self.routerTypeLabel = BodyLabel("路由器类型", self)
        self.routerTypeCombo = ComboBox(self)
        self.controlsLayout = QHBoxLayout()
        self.previewEdit = PlainTextEdit(self)

        self._initWidget()
        self._initLayout()
        self._bind()
        self._refreshTemplate()

    def _initWidget(self) -> None:
        self.widget.setFixedWidth(700)
        self.yesButton.setText("复制配置")
        self.cancelButton.setText("关闭")

        try:
            detectedIp = detectPrimaryLanIp()
        except Exception:
            detectedIp = "192.168.1.100"
        self.lanIpEdit.setText(detectedIp)
        self.lanIpEdit.setPlaceholderText("例如 192.168.1.100")

        for label, key in ROUTER_TEMPLATE_OPTIONS:
            self.routerTypeCombo.addItem(label, userData=key)

        self.previewEdit.setReadOnly(True)
        self.previewEdit.setMinimumHeight(340)
        monoFont = QFont("Consolas", 9)
        monoFont.setStyleHint(QFont.StyleHint.Monospace)
        self.previewEdit.setFont(monoFont)

    def _initLayout(self) -> None:
        self.controlsLayout.setContentsMargins(0, 0, 0, 0)
        self.controlsLayout.setSpacing(10)
        self.controlsLayout.addWidget(self.lanIpLabel)
        self.controlsLayout.addWidget(self.lanIpEdit, 1)
        self.controlsLayout.addSpacing(8)
        self.controlsLayout.addWidget(self.routerTypeLabel)
        self.controlsLayout.addWidget(self.routerTypeCombo, 1)

        self.viewLayout.addWidget(self.titleLabel)
        self.viewLayout.addLayout(self.controlsLayout)
        self.viewLayout.addWidget(self.previewEdit)

    def _bind(self) -> None:
        self.lanIpEdit.textChanged.connect(lambda _text: self._refreshTemplate())
        self.routerTypeCombo.currentIndexChanged.connect(lambda _idx: self._refreshTemplate())

    def validate(self) -> bool:
        text = self.previewEdit.toPlainText()
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(text)
        InfoBar.success(
            title="已复制配置",
            content="路由器分流配置已复制到剪贴板",
            orient=Qt.Orientation.Horizontal,
            isClosable=True,
            duration=2500,
            position=InfoBarPosition.TOP,
            parent=self,
        )
        return False

    def _refreshTemplate(self) -> None:
        lanIp = self.lanIpEdit.text().strip() or "192.168.1.100"
        channels = self._config.loadRouterChannels()
        routerKey = self.routerTypeCombo.currentData()

        if routerKey == "openwrt_mwan3":
            content = buildOpenWrtMwan3Template(lanIp, channels)
        elif routerKey == "openwrt_singbox":
            content = buildOpenWrtSingBoxTemplate(channels)
        elif routerKey == "ikuai":
            content = buildIkuaiPortRouteTemplate(lanIp, channels)
        elif routerKey == "routeros":
            content = buildRouterOsTemplate(lanIp, channels)
        else:
            content = buildOpnsenseTemplate(lanIp, channels)

        self.previewEdit.setPlainText(content)


class UpdateDetailDialog(MessageBoxBase):
    """Dialog showing plugin version diff, changelog, and update confirmation."""

    def __init__(
        self,
        info: PackUpdateInfo,
        *,
        canDownload: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._info = info
        self._canDownload = canDownload

        self.titleLabel = SubtitleLabel("多网卡与多拨插件更新", self)
        self.versionLabel = BodyLabel("", self)
        self.releaseLinkButton = PushButton(FluentIcon.GLOBE, "打开发布页", self)
        self.headerLayout = QHBoxLayout()
        self.changelogEdit = PlainTextEdit(self)

        self._initWidget()
        self._initLayout()
        self._bind()

    def _initWidget(self) -> None:
        self.widget.setFixedWidth(540)
        curVer = self._info.currentVersion or "0.0.0"
        latestVer = self._info.latestVersion or curVer
        if latestVer and latestVer != curVer:
            self.versionLabel.setText(f"版本变更: v{curVer} -> v{latestVer}")
        else:
            self.versionLabel.setText(f"当前版本: v{curVer}")

        self.releaseLinkButton.setVisible(bool(self._info.releaseUrl))

        self.changelogEdit.setReadOnly(True)
        self.changelogEdit.setMinimumHeight(200)
        changelog = self._info.changelog.strip()
        self.changelogEdit.setPlainText(changelog if changelog else "当前版本未附带更新说明。")

        if self._canDownload:
            self.yesButton.setText("立即下载并暂存")
            self.cancelButton.setText("稍后再说")
        else:
            self.yesButton.setText("关闭")
            self.cancelButton.hide()

    def _initLayout(self) -> None:
        self.headerLayout.setContentsMargins(0, 0, 0, 0)
        self.headerLayout.setSpacing(8)
        self.headerLayout.addWidget(self.versionLabel, 1)
        self.headerLayout.addWidget(self.releaseLinkButton)

        self.viewLayout.addWidget(self.titleLabel)
        self.viewLayout.addLayout(self.headerLayout)
        self.viewLayout.addWidget(self.changelogEdit)

    def _bind(self) -> None:
        self.releaseLinkButton.clicked.connect(self._onOpenReleaseUrl)

    def _onOpenReleaseUrl(self) -> None:
        if self._info.releaseUrl:
            QDesktopServices.openUrl(QUrl(self._info.releaseUrl))


class PluginUpdateCard(SettingCard):
    """SettingCard displaying multi_wan_pack version and async update controls."""

    _stateReceived = Signal(object)

    def __init__(
        self,
        updater: MultiWanUpdateService,
        parent: QWidget | None = None,
    ) -> None:
        self._updater = updater
        self._isManualCheck = False
        self._wasDownloading = False
        super().__init__(
            FluentIcon.UPDATE,
            "插件更新",
            f"当前版本: v{updater.currentVersion}",
            parent,
        )
        self._initWidget()
        self._initLayout()
        self._bind()
        self._renderInfo(updater.info)

    def _initWidget(self) -> None:
        self.actionsWidget = QWidget(self)
        self.actionsLayout = QHBoxLayout(self.actionsWidget)
        self.detailButton = PushButton("更新详情", self.actionsWidget)
        self.detailButton.hide()
        self.actionButton = PrimaryPushButton("检查更新", self.actionsWidget)

    def _initLayout(self) -> None:
        self.actionsLayout.setContentsMargins(0, 0, 0, 0)
        self.actionsLayout.setSpacing(8)
        self.actionsLayout.addWidget(self.detailButton, 0, Qt.AlignmentFlag.AlignVCenter)
        self.actionsLayout.addWidget(self.actionButton, 0, Qt.AlignmentFlag.AlignVCenter)
        self.hBoxLayout.addWidget(self.actionsWidget, 0, Qt.AlignmentFlag.AlignRight)
        self.hBoxLayout.addSpacing(16)

    def _bind(self) -> None:
        self._stateReceived.connect(self._onUpdateInfo)
        self.detailButton.clicked.connect(self._onDetailClicked)
        self.actionButton.clicked.connect(self._onActionClicked)
        self._updater.changed.connect(self._forwardUpdateInfo)
        self.destroyed.connect(self._onDestroyed)

    def _forwardUpdateInfo(self, info: PackUpdateInfo) -> None:
        try:
            self._stateReceived.emit(info)
        except RuntimeError:
            pass

    def _onDestroyed(self, *_args) -> None:
        try:
            self._updater.changed.disconnect(self._forwardUpdateInfo)
        except (RuntimeError, TypeError):
            pass

    def _renderInfo(self, info: PackUpdateInfo) -> None:
        curVer = info.currentVersion or self._updater.currentVersion
        latestVer = info.latestVersion or curVer
        hasDetail = bool(info.changelog or info.releaseUrl or info.state in (UpdateState.AVAILABLE, UpdateState.READY))
        self.detailButton.setVisible(hasDetail)

        if info.state == UpdateState.CHECKING:
            self.setContent(f"当前版本: v{curVer} | 正在检查更新...")
            self.actionButton.setText("检查中...")
            self.actionButton.setEnabled(False)
        elif info.state == UpdateState.AVAILABLE:
            self.setContent(f"发现新版本: v{curVer} -> v{latestVer}")
            self.actionButton.setText("立即更新")
            self.actionButton.setEnabled(True)
        elif info.state == UpdateState.DOWNLOADING:
            self.setContent(f"正在下载更新 v{latestVer} ({int(info.progress)}%)")
            self.actionButton.setText("下载中...")
            self.actionButton.setEnabled(False)
        elif info.state == UpdateState.READY:
            self.setContent(f"更新 v{latestVer} 已就绪，重启软件后生效")
            self.actionButton.setText("重启生效")
            self.actionButton.setEnabled(True)
        elif info.state == UpdateState.FAILED:
            errText = info.error.strip() or "检查或下载更新失败"
            self.setContent(f"更新失败: {errText}")
            self.actionButton.setText("重试")
            self.actionButton.setEnabled(True)
        else:
            self.setContent(f"当前版本: v{curVer}")
            self.actionButton.setText("检查更新")
            self.actionButton.setEnabled(True)

    def _onUpdateInfo(self, info: PackUpdateInfo) -> None:
        self._renderInfo(info)
        host = self.window() if self.window() is not None else self

        if info.state == UpdateState.DOWNLOADING:
            self._wasDownloading = True
            return

        if self._wasDownloading and info.state == UpdateState.READY:
            self._wasDownloading = False
            InfoBar.success(
                title="插件更新已暂存",
                content=f"v{info.latestVersion} 将在重启 Ghost Downloader 后自动生效",
                duration=4500,
                position=InfoBarPosition.BOTTOM_RIGHT,
                parent=host,
            )
            return

        if self._wasDownloading and info.state == UpdateState.FAILED:
            self._wasDownloading = False
            InfoBar.error(
                title="下载更新失败",
                content=info.error or "无法下载或校验更新包",
                duration=4000,
                position=InfoBarPosition.BOTTOM_RIGHT,
                parent=host,
            )
            return

        if not self._isManualCheck or info.state == UpdateState.CHECKING:
            return

        self._isManualCheck = False
        if info.state == UpdateState.IDLE:
            InfoBar.success(
                title="当前已是最新版本",
                content=f"当前版本: v{info.currentVersion or self._updater.currentVersion}",
                duration=3000,
                position=InfoBarPosition.BOTTOM_RIGHT,
                parent=host,
            )
        elif info.state == UpdateState.AVAILABLE:
            InfoBar.info(
                title="发现插件新版本",
                content=f"v{info.currentVersion} -> v{info.latestVersion}",
                duration=3500,
                position=InfoBarPosition.BOTTOM_RIGHT,
                parent=host,
            )
        elif info.state == UpdateState.READY:
            InfoBar.success(
                title="插件更新已就绪",
                content=f"v{info.latestVersion} 已暂存，重启软件后生效",
                duration=4000,
                position=InfoBarPosition.BOTTOM_RIGHT,
                parent=host,
            )
        elif info.state == UpdateState.FAILED:
            InfoBar.error(
                title="检查更新失败",
                content=info.error or "无法获取最新版本信息",
                duration=4000,
                position=InfoBarPosition.BOTTOM_RIGHT,
                parent=host,
            )

    def _onDetailClicked(self) -> None:
        info = self._updater.info
        canDownload = info.state == UpdateState.AVAILABLE
        dialogParent = self.window() if self.window() is not None else self
        dialog = UpdateDetailDialog(info, canDownload=canDownload, parent=dialogParent)
        confirmed = dialog.exec()
        dialog.deleteLater()
        if confirmed and canDownload:
            self._updater.download()

    def _onActionClicked(self) -> None:
        info = self._updater.info
        if info.state == UpdateState.AVAILABLE:
            self._onDetailClicked()
            return
        if info.state == UpdateState.READY:
            dialogParent = self.window() if self.window() is not None else self
            dialog = MessageBox(
                "重启生效",
                "新版本已暂存到待安装目录，重启 Ghost Downloader 后自动生效。是否立即退出软件？",
                dialogParent,
            )
            confirmed = dialog.exec()
            dialog.deleteLater()
            if confirmed:
                QCoreApplication.quit()
            return
        if info.state == UpdateState.FAILED and (info.downloadUrl or info.sourceKind in ("raw", "release")):
            self._updater.download()
            return

        self._isManualCheck = True
        host = self.window() if self.window() is not None else self
        InfoBar.info(
            title="检查更新",
            content="正在检查多网卡与多拨插件更新...",
            duration=1500,
            position=InfoBarPosition.BOTTOM_RIGHT,
            parent=host,
        )
        self._updater.check()


def buildMultiWanSettingGroups(
    config: MultiWanConfig,
    parent: QWidget | None = None,
) -> list[CollapsibleSettingCardGroup]:
    group = CollapsibleSettingCardGroup("多网卡与多拨叠加", "multi_wan", parent)

    enableCard = SwitchSettingCard(
        FluentIcon.GLOBE,
        "启用多网卡与多拨叠加",
        "开启后可在新建任务时选择单网卡、本地多网卡叠加或路由器多拨叠加",
        config.enabled,
        group,
    )

    defaultModeCard = ComboBoxSettingCard(
        config.defaultMode,
        FluentIcon.SPEED_HIGH,
        "新建任务默认线路模式",
        "新建任务窗口打开时默认选中的网络线路模式",
        texts=["默认 (系统路由)", "智能自动叠加", "本地多网卡叠加", "路由器多拨叠加"],
        parent=group,
    )

    rememberLastPlanCard = SwitchSettingCard(
        FluentIcon.HISTORY,
        "记住上次选择的网络线路",
        "新建任务时自动沿用上次使用的网络线路，否则使用默认线路模式",
        config.rememberLastPlan,
        group,
    )

    virtualNicCard = SwitchSettingCard(
        FluentIcon.DEVELOPER_TOOLS,
        "显示虚拟网卡",
        "在网卡列表中包含 Hyper-V、WSL、Tailscale、WireGuard 等虚拟网卡",
        config.includeVirtualNics,
        group,
    )

    routerChannelCard = PushSettingCard(
        "管理线路",
        FluentIcon.CONNECT,
        "路由器多拨线路池",
        "管理用于多拨叠加的路由器源端口分流或代理出口线路",
        group,
    )

    routerTemplateCard = PushSettingCard(
        "查看模板",
        FluentIcon.COMMAND_PROMPT,
        "路由器分流配置生成器",
        "生成 OpenWrt、iKuai、RouterOS、OPNsense 的多拨分流配置模板",
        group,
    )

    updateSourceCard = LineEditSettingCard(
        FluentIcon.LINK,
        "插件更新源",
        "留空默认检查 SaKuraSamui/Ghost-Downloader-MultiWAN，也可填写自定义 owner/repo 或 versions.json 地址",
        configItem=config.updateSource,
        parent=group,
        placeholder="留空默认 SaKuraSamui/Ghost-Downloader-MultiWAN",
    )

    updater = config.updater or MultiWanUpdateService(config=config)
    pluginUpdateCard = PluginUpdateCard(updater, group)

    def onManageChannelsClicked() -> None:
        dialogParent = group.window() if group.window() is not None else parent
        dialog = RouterChannelDialog(config, dialogParent)
        dialog.exec()
        dialog.deleteLater()

    def onViewTemplatesClicked() -> None:
        dialogParent = group.window() if group.window() is not None else parent
        dialog = RouterTemplateDialog(config, dialogParent)
        dialog.exec()
        dialog.deleteLater()

    routerChannelCard.clicked.connect(onManageChannelsClicked)
    routerTemplateCard.clicked.connect(onViewTemplatesClicked)

    group.addSettingCards([
        enableCard,
        defaultModeCard,
        rememberLastPlanCard,
        virtualNicCard,
        routerChannelCard,
        routerTemplateCard,
        updateSourceCard,
        pluginUpdateCard,
    ])
    return [group]
