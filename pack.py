from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from loguru import logger

from app.models.pack import FeaturePack, PackServices

from .config import MultiWanConfig
from .http_hook import getStepPlan, installHttpHook, resolveHttpTaskModule, uninstallHttpHook
from .socks5_bridge import LocalSocks5Bridge
from .updater import MultiWanUpdateService

if TYPE_CHECKING:
    from PySide6.QtWidgets import QWidget
    from app.models.task import Task
    from app.view.components.option_cards import OptionCard


class MultiWanPack(FeaturePack):
    packId = "multi_wan"
    config = MultiWanConfig()
    parsers = []

    def __init__(self, services: PackServices | None = None) -> None:
        super().__init__(services)
        self._bridge = LocalSocks5Bridge()
        self._windowHook: Any = None
        self.updater = MultiWanUpdateService(self)
        self.config.bindUpdater(self.updater)

    def _installWindowHook(self) -> None:
        if self._windowHook is None:
            try:
                from .window_hook import DraftWindowHook
                self._windowHook = DraftWindowHook(self.config)
                self._windowHook.install()
            except Exception as exc:
                logger.opt(exception=exc).warning("安装 MultiWan DraftWindowHook 失败")

    def _uninstallWindowHook(self) -> None:
        hook = self._windowHook
        self._windowHook = None
        if hook is not None:
            try:
                hook.uninstall()
            except Exception as exc:
                logger.opt(exception=exc).warning("卸载 MultiWan DraftWindowHook 失败")

    async def activate(self) -> None:
        await self._bridge.start()
        self._bridge.syncChannels(self.config.loadRouterChannels())
        installHttpHook(self.config, self._bridge)

        runner = self._services.coroutineRunner if self._services is not None else None
        if runner is not None:
            loop = asyncio.get_running_loop()
            ready = asyncio.Event()

            def onMainThread() -> None:
                try:
                    self._installWindowHook()
                finally:
                    loop.call_soon_threadsafe(ready.set)

            runner.post(onMainThread)
            await ready.wait()
        else:
            self._installWindowHook()

    async def deactivate(self) -> None:
        self.updater.cancel()
        runner = self._services.coroutineRunner if self._services is not None else None
        if runner is not None:
            runner.post(self._uninstallWindowHook)
        else:
            self._uninstallWindowHook()

        uninstallHttpHook()
        await self._bridge.stop()

    def optionCards(self, task: Task, parent: QWidget | None = None) -> list[OptionCard]:
        HttpTaskStep = resolveHttpTaskModule().HttpTaskStep
        httpStep = next((step for step in task.steps if isinstance(step, HttpTaskStep)), None)
        if httpStep is None:
            return []
        initialPlan = getStepPlan(httpStep) or self.config.getTaskPlan(getattr(httpStep, "stepId", ""))
        from .option_card import MultiWanOptionCard
        return [MultiWanOptionCard(self.config, parent=parent, initialPlan=initialPlan)]

    def editCards(self, task: Task, parent: QWidget | None = None) -> list[OptionCard]:
        return self.optionCards(task, parent)
