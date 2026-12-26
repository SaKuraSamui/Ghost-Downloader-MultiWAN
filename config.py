from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from app.config.cfg import (
    BoolValidator,
    ConfigItem,
    OptionsConfigItem,
    OptionsValidator,
    cfg,
)
from app.models.pack import PackConfig

from .models import (
    VALID_ROUTE_MODES,
    ChannelSpec,
    TaskRoutePlan,
    buildDefaultRouterChannels,
)

if TYPE_CHECKING:
    from PySide6.QtWidgets import QWidget
    from app.view.components.setting_card_group import CollapsibleSettingCardGroup
    from .updater import MultiWanUpdateService

MAX_SAVED_TASK_PLANS = 500


class MultiWanConfig(PackConfig):
    enabled = ConfigItem("MultiWan", "Enabled", True, BoolValidator())
    defaultMode = OptionsConfigItem(
        "MultiWan",
        "DefaultMode",
        "default",
        OptionsValidator(["default", "auto", "multi_nic", "router_multi_wan"]),
    )
    rememberLastPlan = ConfigItem("MultiWan", "RememberLastPlan", True, BoolValidator())
    lastPlanJson = ConfigItem("MultiWan", "LastPlanJson", "")
    includeVirtualNics = ConfigItem("MultiWan", "IncludeVirtualNics", False, BoolValidator())
    channelsJson = ConfigItem("MultiWan", "ChannelsJson", "")
    taskPlansJson = ConfigItem("MultiWan", "TaskPlansJson", "{}")
    updateSource = ConfigItem("MultiWan", "UpdateSource", "")

    def __init__(self) -> None:
        super().__init__()
        self._updater: MultiWanUpdateService | None = None

    @property
    def updater(self) -> MultiWanUpdateService | None:
        return self._updater

    def bindUpdater(self, updater: MultiWanUpdateService | None) -> None:
        self._updater = updater

    def loadLastPlan(self) -> TaskRoutePlan | None:
        rawText = str(self.lastPlanJson.value or "").strip()
        if not rawText:
            return None
        try:
            data = json.loads(rawText)
        except Exception:
            return None
        if not isinstance(data, dict):
            return None
        rawMode = str(data.get("mode", "") or "")
        if rawMode not in VALID_ROUTE_MODES:
            return None
        return TaskRoutePlan.fromDict(data)

    def saveLastPlan(self, plan: TaskRoutePlan) -> None:
        payload = json.dumps(plan.toDict(), ensure_ascii=False)
        cfg.set(self.lastPlanJson, payload, save=True)

    def buildInitialPlan(self) -> TaskRoutePlan:
        if not self.enabled.value:
            return TaskRoutePlan(mode="default")
        if self.rememberLastPlan.value:
            lastPlan = self.loadLastPlan()
            if lastPlan is not None:
                return lastPlan
        defaultMode = str(self.defaultMode.value or "default")
        if defaultMode not in VALID_ROUTE_MODES:
            defaultMode = "default"
        return TaskRoutePlan(mode=defaultMode)

    def loadRouterChannels(self) -> list[ChannelSpec]:
        rawText = str(self.channelsJson.value or "").strip()
        if not rawText:
            return buildDefaultRouterChannels()
        try:
            data = json.loads(rawText)
        except Exception:
            return buildDefaultRouterChannels()
        if not isinstance(data, list):
            return buildDefaultRouterChannels()
        channels = [ChannelSpec.fromDict(item) for item in data if isinstance(item, dict)]
        return channels if channels else buildDefaultRouterChannels()

    def saveRouterChannels(self, channels: list[ChannelSpec]) -> None:
        payload = json.dumps([ch.toDict() for ch in channels], ensure_ascii=False)
        cfg.set(self.channelsJson, payload, save=True)

    def loadTaskPlans(self) -> dict[str, dict[str, Any]]:
        rawText = str(self.taskPlansJson.value or "").strip()
        if not rawText:
            return {}
        try:
            data = json.loads(rawText)
        except Exception:
            return {}
        if not isinstance(data, dict):
            return {}
        return {str(k): v for k, v in data.items() if isinstance(v, dict)}

    def saveTaskPlan(self, stepId: str, plan: TaskRoutePlan) -> None:
        if not stepId:
            return
        plans = self.loadTaskPlans()
        plans.pop(stepId, None)
        plans[stepId] = plan.toDict()
        if len(plans) > MAX_SAVED_TASK_PLANS:
            overflow = len(plans) - MAX_SAVED_TASK_PLANS
            for oldKey in list(plans.keys())[:overflow]:
                plans.pop(oldKey, None)
        cfg.set(self.taskPlansJson, json.dumps(plans, ensure_ascii=False), save=True)

    def getTaskPlan(self, stepId: str) -> TaskRoutePlan | None:
        if not stepId:
            return None
        raw = self.loadTaskPlans().get(stepId)
        if not isinstance(raw, dict):
            return None
        return TaskRoutePlan.fromDict(raw)

    def settingGroups(self, parent: QWidget | None = None) -> list[CollapsibleSettingCardGroup]:
        from .settings_ui import buildMultiWanSettingGroups
        return buildMultiWanSettingGroups(self, parent)
