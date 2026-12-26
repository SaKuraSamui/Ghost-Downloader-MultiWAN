from __future__ import annotations

from typing import TYPE_CHECKING, Any

from PySide6.QtWidgets import QHBoxLayout, QWidget
from qfluentwidgets import (
    Action,
    BodyLabel,
    DropDownPushButton,
    FluentIcon,
    IconWidget,
    RoundMenu,
)

from app.view.components.option_cards import OptionCard

from .models import OPTION_KEY, NicInfo, TaskRoutePlan
from .nic_windows import listLocalNics

if TYPE_CHECKING:
    from .config import MultiWanConfig

_VALID_MODES = frozenset({"default", "auto", "single_nic", "multi_nic", "router_multi_wan"})


def formatNicMenuText(nic: NicInfo) -> str:
    ipText = nic.ipv4 or nic.ipv6 or "无 IP"
    if nic.linkSpeedMbps > 0:
        return f"{nic.name} ({ipText}, {nic.linkSpeedMbps} Mbps)"
    return f"{nic.name} ({ipText})"


def _buildInitialPlan(config: MultiWanConfig) -> TaskRoutePlan:
    builder = getattr(config, "buildInitialPlan", None)
    if callable(builder):
        try:
            return builder()
        except Exception:
            pass
    if not bool(getattr(config.enabled, "value", True)):
        return TaskRoutePlan(mode="default")
    mode = str(getattr(config.defaultMode, "value", "default") or "default")
    if mode not in _VALID_MODES:
        mode = "default"
    return TaskRoutePlan(mode=mode)


def _enabledRouterChannelCount(config: MultiWanConfig) -> int:
    try:
        channels = config.loadRouterChannels()
    except Exception:
        return 0
    return sum(1 for ch in channels if ch.enabled)


def _truncateLabel(text: str, maxLen: int = 12) -> str:
    if len(text) <= maxLen:
        return text
    return text[: maxLen - 1] + "..."


class MultiWanHeaderButton(DropDownPushButton):
    """Compact Fluent header bar route selector for TaskDraftDialog."""

    def __init__(
        self,
        config: MultiWanConfig,
        dialog: QWidget | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent if parent is not None else dialog)
        self._config = config
        self._dialog = dialog
        self._nics: list[NicInfo] = []
        self._plan: TaskRoutePlan = _buildInitialPlan(config)
        self._menu: RoundMenu | None = None

        self._initWidget()
        self._bind()

    def _initWidget(self) -> None:
        self.setIcon(FluentIcon.GLOBE)
        self.refreshNics(rebuildMenu=True)

    def _bind(self) -> None:
        for itemName in ("enabled", "defaultMode", "rememberLastPlan", "includeVirtualNics", "channelsJson"):
            cfgItem = getattr(self._config, itemName, None)
            signal = getattr(cfgItem, "valueChanged", None)
            if signal is not None:
                signal.connect(self._onConfigChanged)

    def routePlan(self) -> TaskRoutePlan:
        return self._plan

    def reset(self) -> None:
        self._plan = _buildInitialPlan(self._config)
        self.refreshNics(rebuildMenu=True)
        self._maybeBumpSubworkerCount()

    def refreshNics(self, *, rebuildMenu: bool = True) -> None:
        includeVirtual = bool(getattr(self._config.includeVirtualNics, "value", False))
        try:
            self._nics = listLocalNics(includeVirtual=includeVirtual)
        except Exception:
            self._nics = []
        self._updateButtonText()
        if rebuildMenu:
            self._rebuildMenu()

    def _showMenu(self) -> None:
        self.refreshNics(rebuildMenu=True)
        super()._showMenu()

    def _updateButtonText(self) -> None:
        mode = self._plan.mode
        if mode == "auto":
            self.setText("线路: 智能叠加")
            if len(self._nics) >= 2:
                self.setToolTip(f"智能自动叠加 (当前检测到 {len(self._nics)} 张可用网卡，自动多网卡聚合)")
            else:
                self.setToolTip("智能自动叠加 (当前单网卡，将使用系统默认路由)")
        elif mode == "single_nic":
            fullLabel = self._plan.singleNicName or self._plan.singleNicIp or "未选择"
            self.setText(f"线路: {_truncateLabel(fullLabel)}")
            self.setToolTip(f"单网卡下载: {fullLabel}")
        elif mode == "multi_nic":
            nicCount = (
                len(self._plan.selectedNicIps)
                if self._plan.selectedNicIps
                else len(self._nics)
            )
            self.setText(f"线路: 多网卡({nicCount})")
            self.setToolTip(f"本地多网卡叠加 (当前 {nicCount} 张网卡)")
        elif mode == "router_multi_wan":
            chCount = (
                len(self._plan.channelIds)
                if self._plan.channelIds
                else _enabledRouterChannelCount(self._config)
            )
            self.setText(f"线路: 多拨({chCount})")
            self.setToolTip(f"路由器多拨叠加 ({chCount} 条已启用线路)")
        else:
            self.setText("线路: 默认")
            self.setToolTip("默认 (系统路由)")

    def _rebuildMenu(self) -> None:
        menu = RoundMenu(parent=self)

        defaultAction = Action(FluentIcon.GLOBE, "默认 (系统路由)", self)
        defaultAction.triggered.connect(lambda _=False: self._pickDefault())
        menu.addAction(defaultAction)

        autoAction = Action(FluentIcon.ROBOT, "智能自动叠加 (多网卡自动聚合)", self)
        autoAction.triggered.connect(lambda _=False: self._pickAuto())
        menu.addAction(autoAction)

        nicCount = len(self._nics)
        if nicCount >= 2:
            multiNicText = f"本地多网卡叠加 (当前 {nicCount} 张网卡)"
        else:
            multiNicText = f"本地多网卡叠加 (当前 {nicCount} 张网卡，需至少 2 张)"
        multiNicAction = Action(FluentIcon.SPEED_HIGH, multiNicText, self)
        multiNicAction.setEnabled(nicCount >= 2)
        multiNicAction.triggered.connect(lambda _=False: self._pickMultiNic())
        menu.addAction(multiNicAction)

        routerCount = _enabledRouterChannelCount(self._config)
        if routerCount > 0:
            routerText = f"路由器多拨叠加 (OpenWrt / iKuai, {routerCount} 条)"
        else:
            routerText = "路由器多拨叠加 (暂无已启用线路)"
        routerAction = Action(FluentIcon.CONNECT, routerText, self)
        routerAction.setEnabled(routerCount > 0)
        routerAction.triggered.connect(lambda _=False: self._pickRouterMultiWan())
        menu.addAction(routerAction)

        menu.addSeparator()

        singleNicMenu = RoundMenu("单网卡下载", self)
        singleNicMenu.setIcon(FluentIcon.WIFI)
        if self._nics:
            for nic in self._nics:
                nicAction = Action(formatNicMenuText(nic), self)
                nicAction.triggered.connect(
                    lambda _=False, selected=nic: self._pickSingleNic(selected)
                )
                singleNicMenu.addAction(nicAction)
        else:
            emptyAction = Action("未检测到可用网卡", self)
            emptyAction.setEnabled(False)
            singleNicMenu.addAction(emptyAction)
        menu.addMenu(singleNicMenu)

        menu.addSeparator()

        configChannelsAction = Action(FluentIcon.SETTING, "配置路由器线路池...", self)
        configChannelsAction.triggered.connect(lambda _=False: self._openRouterChannelDialog())
        menu.addAction(configChannelsAction)

        routerTemplateAction = Action(FluentIcon.COMMAND_PROMPT, "路由器配置模板...", self)
        routerTemplateAction.triggered.connect(lambda _=False: self._openRouterTemplateDialog())
        menu.addAction(routerTemplateAction)

        refreshAction = Action(FluentIcon.SYNC, "刷新网卡列表", self)
        refreshAction.triggered.connect(lambda _=False: self.refreshNics(rebuildMenu=True))
        menu.addAction(refreshAction)

        oldMenu = self._menu
        self._menu = menu
        self.setMenu(menu)
        if oldMenu is not None:
            oldMenu.deleteLater()

    def _dialogParent(self) -> QWidget | None:
        if self._dialog is not None:
            win = self._dialog.window()
            if win is not None:
                return win
            return self._dialog
        return self.window()

    def _openRouterChannelDialog(self) -> None:
        from .settings_ui import RouterChannelDialog

        dialog = RouterChannelDialog(self._config, self._dialogParent())
        dialog.exec()
        dialog.deleteLater()
        self.refreshNics(rebuildMenu=True)

    def _openRouterTemplateDialog(self) -> None:
        from .settings_ui import RouterTemplateDialog

        dialog = RouterTemplateDialog(self._config, self._dialogParent())
        dialog.exec()
        dialog.deleteLater()

    def _activeMultiChannelCount(self) -> int:
        mode = self._plan.mode
        if mode == "multi_nic":
            return (
                len(self._plan.selectedNicIps)
                if self._plan.selectedNicIps
                else len(self._nics)
            )
        if mode == "router_multi_wan":
            return (
                len(self._plan.channelIds)
                if self._plan.channelIds
                else _enabledRouterChannelCount(self._config)
            )
        if mode == "auto":
            return len(self._nics)
        return 0

    def _maybeBumpSubworkerCount(self) -> None:
        channelCount = self._activeMultiChannelCount()
        if channelCount < 2 or self._dialog is None:
            return
        optionGroup = getattr(self._dialog, "optionGroup", None)
        if optionGroup is None:
            return
        cards = getattr(optionGroup, "_cards", None)
        if not isinstance(cards, list):
            return
        for card in cards:
            if card.__class__.__name__ == "SubworkerCountCard" and hasattr(card, "slider"):
                slider = card.slider
                if slider.value() < 2:
                    target = min(max(channelCount * 4, 4), 16)
                    target = max(slider.minimum(), min(slider.maximum(), target))
                    slider.setValue(target)
                break

    def _onConfigChanged(self, *_args: Any) -> None:
        try:
            self.refreshNics(rebuildMenu=True)
        except RuntimeError:
            pass

    def _pickDefault(self) -> None:
        self._plan = TaskRoutePlan(mode="default")
        self._updateButtonText()

    def _pickAuto(self) -> None:
        self._plan = TaskRoutePlan(mode="auto")
        self._updateButtonText()
        self._maybeBumpSubworkerCount()

    def _pickMultiNic(self) -> None:
        self._plan = TaskRoutePlan(mode="multi_nic")
        self._updateButtonText()
        self._maybeBumpSubworkerCount()

    def _pickRouterMultiWan(self) -> None:
        self._plan = TaskRoutePlan(mode="router_multi_wan")
        self._updateButtonText()
        self._maybeBumpSubworkerCount()

    def _pickSingleNic(self, nic: NicInfo) -> None:
        self._plan = TaskRoutePlan(
            mode="single_nic",
            singleNicIp=nic.ipv4 or nic.ipv6,
            singleNicIfIndex=nic.ifIndex,
            singleNicIpv6IfIndex=nic.ipv6IfIndex,
            singleNicName=nic.name,
        )
        self._updateButtonText()


class MultiWanOptionCard(OptionCard):
    """Non-intrusive single-row network route selector for per-task edit dialogs."""

    def __init__(
        self,
        config: MultiWanConfig,
        parent: QWidget | None = None,
        initialPlan: TaskRoutePlan | None = None,
    ) -> None:
        super().__init__(parent)
        self._config = config
        self._nics: list[NicInfo] = []
        self._plan: TaskRoutePlan = (
            initialPlan if initialPlan is not None else _buildInitialPlan(config)
        )
        self._menu: RoundMenu | None = None

        self.iconWidget = IconWidget(FluentIcon.GLOBE, self)
        self.titleLabel = BodyLabel(self.tr("网络线路"), self)
        self.routeButton = DropDownPushButton("", self)
        self.hBoxLayout = QHBoxLayout(self)

        self._initWidget()
        self._initLayout()
        self._bind()

    def _initWidget(self) -> None:
        self.setFixedHeight(50)
        self.iconWidget.setFixedSize(16, 16)
        self.routeButton.setMinimumWidth(220)
        self.refreshNics(rebuildMenu=True)

    def _initLayout(self) -> None:
        self.hBoxLayout.setContentsMargins(24, 5, 24, 5)
        self.hBoxLayout.setSpacing(15)
        self.hBoxLayout.addWidget(self.iconWidget)
        self.hBoxLayout.addWidget(self.titleLabel)
        self.hBoxLayout.addStretch(1)
        self.hBoxLayout.addWidget(self.routeButton)

    def _bind(self) -> None:
        for itemName in ("enabled", "includeVirtualNics", "channelsJson"):
            cfgItem = getattr(self._config, itemName, None)
            signal = getattr(cfgItem, "valueChanged", None)
            if signal is not None:
                signal.connect(self._onConfigChanged)

    def options(self) -> dict[str, Any]:
        return {OPTION_KEY: self._plan.toDict()}

    def reset(self) -> None:
        self._plan = _buildInitialPlan(self._config)
        self.refreshNics(rebuildMenu=True)

    def refreshNics(self, *, rebuildMenu: bool = True) -> None:
        includeVirtual = bool(getattr(self._config.includeVirtualNics, "value", False))
        try:
            self._nics = listLocalNics(includeVirtual=includeVirtual)
        except Exception:
            self._nics = []
        self._updateButtonText()
        if rebuildMenu:
            self._rebuildMenu()

    def _updateButtonText(self) -> None:
        mode = self._plan.mode
        if mode == "auto":
            self.routeButton.setText("智能自动叠加")
        elif mode == "single_nic":
            label = self._plan.singleNicName or self._plan.singleNicIp or "未选择"
            self.routeButton.setText(f"单网卡: {label}")
        elif mode == "multi_nic":
            nicCount = (
                len(self._plan.selectedNicIps)
                if self._plan.selectedNicIps
                else len(self._nics)
            )
            self.routeButton.setText(f"多网卡叠加 ({nicCount} 张)")
        elif mode == "router_multi_wan":
            chCount = (
                len(self._plan.channelIds)
                if self._plan.channelIds
                else _enabledRouterChannelCount(self._config)
            )
            self.routeButton.setText(f"路由器多拨 ({chCount} 条)")
        else:
            self.routeButton.setText("默认 (系统路由)")

    def _rebuildMenu(self) -> None:
        menu = RoundMenu(parent=self)

        defaultAction = Action(FluentIcon.GLOBE, "默认 (系统路由)", self)
        defaultAction.triggered.connect(lambda _=False: self._pickDefault())
        menu.addAction(defaultAction)

        autoAction = Action(FluentIcon.ROBOT, "智能自动叠加 (多网卡自动聚合)", self)
        autoAction.triggered.connect(lambda _=False: self._pickAuto())
        menu.addAction(autoAction)

        nicCount = len(self._nics)
        if nicCount >= 2:
            multiNicText = f"本地多网卡叠加 (自动聚合当前 {nicCount} 张网卡)"
        else:
            multiNicText = f"本地多网卡叠加 (需至少 2 张可用网卡，当前 {nicCount} 张)"
        multiNicAction = Action(FluentIcon.SPEED_HIGH, multiNicText, self)
        multiNicAction.setEnabled(nicCount >= 2)
        multiNicAction.triggered.connect(lambda _=False: self._pickMultiNic())
        menu.addAction(multiNicAction)

        routerCount = _enabledRouterChannelCount(self._config)
        if routerCount > 0:
            routerText = f"路由器多拨叠加 (OpenWrt / iKuai 线路池, {routerCount} 条)"
        else:
            routerText = "路由器多拨叠加 (暂无已启用线路，请在设置中配置)"
        routerAction = Action(FluentIcon.CONNECT, routerText, self)
        routerAction.setEnabled(routerCount > 0)
        routerAction.triggered.connect(lambda _=False: self._pickRouterMultiWan())
        menu.addAction(routerAction)

        menu.addSeparator()

        singleNicMenu = RoundMenu("单网卡下载", self)
        singleNicMenu.setIcon(FluentIcon.WIFI)
        if self._nics:
            for nic in self._nics:
                nicAction = Action(formatNicMenuText(nic), self)
                nicAction.triggered.connect(
                    lambda _=False, selected=nic: self._pickSingleNic(selected)
                )
                singleNicMenu.addAction(nicAction)
        else:
            emptyAction = Action("未检测到可用网卡", self)
            emptyAction.setEnabled(False)
            singleNicMenu.addAction(emptyAction)
        menu.addMenu(singleNicMenu)

        menu.addSeparator()

        refreshAction = Action(FluentIcon.SYNC, "刷新网卡列表", self)
        refreshAction.triggered.connect(lambda _=False: self.refreshNics(rebuildMenu=True))
        menu.addAction(refreshAction)

        oldMenu = self._menu
        self._menu = menu
        self.routeButton.setMenu(menu)
        if oldMenu is not None:
            oldMenu.deleteLater()

    def _onConfigChanged(self, *_args: Any) -> None:
        try:
            self.refreshNics(rebuildMenu=True)
        except RuntimeError:
            pass

    def _pickDefault(self) -> None:
        self._plan = TaskRoutePlan(mode="default")
        self._updateButtonText()

    def _pickAuto(self) -> None:
        self._plan = TaskRoutePlan(mode="auto")
        self._updateButtonText()

    def _pickMultiNic(self) -> None:
        self._plan = TaskRoutePlan(mode="multi_nic")
        self._updateButtonText()

    def _pickRouterMultiWan(self) -> None:
        self._plan = TaskRoutePlan(mode="router_multi_wan")
        self._updateButtonText()

    def _pickSingleNic(self, nic: NicInfo) -> None:
        self._plan = TaskRoutePlan(
            mode="single_nic",
            singleNicIp=nic.ipv4 or nic.ipv6,
            singleNicIfIndex=nic.ifIndex,
            singleNicIpv6IfIndex=nic.ipv6IfIndex,
            singleNicName=nic.name,
        )
        self._updateButtonText()
