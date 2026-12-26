from __future__ import annotations

import asyncio
import importlib
import sys
import time
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any
from weakref import finalize

import certifi
from loguru import logger
from wreq import Client, Emulation, Proxy
from wreq.dns import DnsOptions
from wreq.redirect import Policy

import app.client as appClientModule
from app.client import toEmulation
from app.config.cfg import cfg

from .models import OPTION_KEY, TaskRoutePlan
from .scheduler import ChannelScheduler

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import ModuleType
    from .config import MultiWanConfig
    from .socks5_bridge import LocalSocks5Bridge

_activeProxyUrl: ContextVar[str | None] = ContextVar("multi_wan_active_proxy_url", default=None)
_activeScheduler: ContextVar[ChannelScheduler | None] = ContextVar("multi_wan_active_scheduler", default=None)

_stepPlans: dict[int, TaskRoutePlan] = {}
_stepSchedulers: dict[int, ChannelScheduler] = {}
_planFinalizers: dict[int, finalize] = {}
_schedulerFinalizers: dict[int, finalize] = {}


def bindStepEntry[T](
    table: dict[int, T],
    finalizers: dict[int, finalize],
    step: Any,
    value: T,
) -> None:
    key = id(step)
    table[key] = value
    if key not in finalizers:
        def cleanup(k: int = key) -> None:
            table.pop(k, None)
            finalizers.pop(k, None)

        finalizers[key] = finalize(step, cleanup)


def popStepEntry[T](
    table: dict[int, T],
    finalizers: dict[int, finalize],
    step: Any,
) -> None:
    key = id(step)
    table.pop(key, None)
    fin = finalizers.pop(key, None)
    if fin is not None:
        fin.detach()


@dataclass
class HookState:
    config: MultiWanConfig
    bridge: LocalSocks5Bridge
    httpTaskModule: ModuleType
    httpTaskStepClass: type[Any]
    origSetOptions: Callable[..., Any]
    origRun: Callable[..., Any]
    origRunSubworker: Callable[..., Any]
    origAppBuildClient: Callable[..., Any]
    origHttpBuildClient: Callable[..., Any]


_hookState: HookState | None = None


def resolveHttpTaskModule() -> ModuleType:
    for name in ("http_pack.task", "features.http_pack.task"):
        module = sys.modules.get(name)
        if module is not None:
            return module
    try:
        return importlib.import_module("http_pack.task")
    except ImportError:
        return importlib.import_module("features.http_pack.task")


def getStepPlan(step: Any) -> TaskRoutePlan | None:
    return _stepPlans.get(id(step))


def buildProxiedClient(
    *,
    emulation: Emulation | None = ...,
    headers: dict | None = None,
    userAgent: str | None = None,
    sourceUserAgent: str = "",
    timeout: int | None = None,
    readTimeout: int | None = None,
    shouldVerifySsl: bool | None = None,
    proxyUrl: str,
) -> Client:
    resolved = toEmulation("") if emulation is ... else emulation
    if shouldVerifySsl is None:
        shouldVerifySsl = cfg.shouldVerifySsl.value
    config: dict[str, Any] = {
        "tls_verify": Path(certifi.where()) if shouldVerifySsl else False,
        "redirect": Policy.limited(10),
        "proxies": [Proxy.all(proxyUrl)],
    }
    if cfg.shouldUseSystemDns.value:
        config["dns_options"] = DnsOptions(system_dns=True)

    if resolved is not None:
        config["emulation"] = resolved

    if headers:
        if resolved is not None:
            if sourceUserAgent and not userAgent:
                config["headers"] = dict(headers)
            else:
                filtered = {
                    k: v for k, v in headers.items()
                    if k.lower() != "user-agent" and not k.lower().startswith("sec-ch-ua")
                }
                if userAgent:
                    filtered["user-agent"] = userAgent
                config["headers"] = filtered
        else:
            if userAgent:
                headers = {**headers, "user-agent": userAgent}
            config["headers"] = headers
    elif userAgent:
        config["headers"] = {"user-agent": userAgent}

    if timeout is not None:
        config["timeout"] = timedelta(seconds=timeout)
    if readTimeout is not None:
        config["read_timeout"] = timedelta(seconds=readTimeout)
    return Client(**config)


def resolveStepPlan(step: Any, config: MultiWanConfig) -> TaskRoutePlan:
    if not config.enabled.value:
        return TaskRoutePlan(mode="default")
    attached = _stepPlans.get(id(step))
    if attached is not None:
        return attached
    stepId = getattr(step, "stepId", "")
    saved = config.getTaskPlan(stepId) if stepId else None
    if saved is not None:
        bindStepEntry(_stepPlans, _planFinalizers, step, saved)
        return saved
    defaultMode = str(config.defaultMode.value or "default")
    return TaskRoutePlan(mode=defaultMode)


def extractHttpStatus(exc: Exception) -> int | None:
    status = getattr(exc, "status", None)
    return status if isinstance(status, int) else None


def installHttpHook(config: MultiWanConfig, bridge: LocalSocks5Bridge) -> None:
    global _hookState
    if _hookState is not None:
        _hookState.config = config
        _hookState.bridge = bridge
        return

    httpTaskModule = resolveHttpTaskModule()
    HttpTaskStep = httpTaskModule.HttpTaskStep

    origSetOptions = HttpTaskStep.setOptions
    origRun = HttpTaskStep.run
    origRunSubworker = HttpTaskStep._runSubworker
    origAppBuildClient = appClientModule.buildClient
    origHttpBuildClient = httpTaskModule.buildClient

    def wrappedBuildClient(
        *,
        emulation: Emulation | None = ...,
        headers: dict | None = None,
        userAgent: str | None = None,
        sourceUserAgent: str = "",
        timeout: int | None = None,
        readTimeout: int | None = None,
        shouldVerifySsl: bool | None = None,
    ) -> Client:
        proxyUrl = _activeProxyUrl.get()
        if proxyUrl:
            return buildProxiedClient(
                emulation=emulation,
                headers=headers,
                userAgent=userAgent,
                sourceUserAgent=sourceUserAgent,
                timeout=timeout,
                readTimeout=readTimeout,
                shouldVerifySsl=shouldVerifySsl,
                proxyUrl=proxyUrl,
            )
        return origAppBuildClient(
            emulation=emulation,
            headers=headers,
            userAgent=userAgent,
            sourceUserAgent=sourceUserAgent,
            timeout=timeout,
            readTimeout=readTimeout,
            shouldVerifySsl=shouldVerifySsl,
        )

    def wrappedSetOptions(self: Any, options: dict[str, Any]) -> None:
        state = _hookState
        if OPTION_KEY in options:
            rawPlan = options.get(OPTION_KEY)
            plan: TaskRoutePlan | None = None
            if isinstance(rawPlan, TaskRoutePlan):
                plan = rawPlan
            elif isinstance(rawPlan, dict):
                plan = TaskRoutePlan.fromDict(rawPlan)
            if plan is not None:
                bindStepEntry(_stepPlans, _planFinalizers, self, plan)
                stepId = getattr(self, "stepId", "")
                if state is not None:
                    if stepId:
                        state.config.saveTaskPlan(stepId, plan)
                    if state.config.rememberLastPlan.value:
                        state.config.saveLastPlan(plan)
            cleaned = {k: v for k, v in options.items() if k != OPTION_KEY}
        else:
            cleaned = options
        origSetOptions(self, cleaned)

    async def wrappedRun(self: Any, reportSpeed: Any, waitForSpeedLimit: Any) -> None:
        state = _hookState
        if state is None:
            return await origRun(self, reportSpeed, waitForSpeedLimit)

        plan = resolveStepPlan(self, state.config)
        scheduler = ChannelScheduler(plan, state.config, state.bridge)
        bindStepEntry(_stepSchedulers, _schedulerFinalizers, self, scheduler)
        schedToken = _activeScheduler.set(scheduler)
        try:
            return await origRun(self, reportSpeed, waitForSpeedLimit)
        finally:
            _activeScheduler.reset(schedToken)
            popStepEntry(_stepSchedulers, _schedulerFinalizers, self)

    async def wrappedRunSubworker(self: Any, subworker: Any, *args: Any, **kwargs: Any) -> None:
        scheduler = _stepSchedulers.get(id(self)) or _activeScheduler.get()
        if scheduler is None or not scheduler.isActive:
            return await origRunSubworker(self, subworker, *args, **kwargs)

        while True:
            acquired = scheduler.acquireChannel(getattr(subworker, "index", 0))
            if acquired is None:
                return await origRunSubworker(self, subworker, *args, **kwargs)

            channelSpec, proxyUrl = acquired
            wasPinned = scheduler.isPinned
            startBytes = getattr(subworker, "receivedBytes", 0)
            startTime = time.monotonic()
            caughtError: Exception | None = None
            httpStatus: int | None = None
            proxyToken = _activeProxyUrl.set(proxyUrl)
            try:
                return await origRunSubworker(self, subworker, *args, **kwargs)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                caughtError = exc
                httpStatus = extractHttpStatus(exc)
                _activeProxyUrl.reset(proxyToken)
                proxyToken = None
                elapsed = max(0.001, time.monotonic() - startTime)
                received = max(0, getattr(subworker, "receivedBytes", 0) - startBytes)
                scheduler.releaseChannel(
                    channelSpec.id,
                    received,
                    elapsed,
                    error=caughtError,
                    httpStatus=httpStatus,
                )
                # Secondary channel hit 401/403 on an IP-bound CDN; retry once on pinned primary
                if not wasPinned and scheduler.isPinned:
                    continue
                raise
            finally:
                if proxyToken is not None:
                    _activeProxyUrl.reset(proxyToken)
                    elapsed = max(0.001, time.monotonic() - startTime)
                    received = max(0, getattr(subworker, "receivedBytes", 0) - startBytes)
                    scheduler.releaseChannel(
                        channelSpec.id,
                        received,
                        elapsed,
                        error=caughtError,
                        httpStatus=httpStatus,
                    )

    HttpTaskStep.setOptions = wrappedSetOptions
    HttpTaskStep.run = wrappedRun
    HttpTaskStep._runSubworker = wrappedRunSubworker
    appClientModule.buildClient = wrappedBuildClient
    httpTaskModule.buildClient = wrappedBuildClient

    _hookState = HookState(
        config=config,
        bridge=bridge,
        httpTaskModule=httpTaskModule,
        httpTaskStepClass=HttpTaskStep,
        origSetOptions=origSetOptions,
        origRun=origRun,
        origRunSubworker=origRunSubworker,
        origAppBuildClient=origAppBuildClient,
        origHttpBuildClient=origHttpBuildClient,
    )
    logger.info("MultiWan HTTP 运行时钩子已安装")


def uninstallHttpHook() -> None:
    global _hookState
    state = _hookState
    if state is None:
        return

    state.httpTaskStepClass.setOptions = state.origSetOptions
    state.httpTaskStepClass.run = state.origRun
    state.httpTaskStepClass._runSubworker = state.origRunSubworker
    appClientModule.buildClient = state.origAppBuildClient
    state.httpTaskModule.buildClient = state.origHttpBuildClient
    _stepSchedulers.clear()
    for fin in list(_schedulerFinalizers.values()):
        fin.detach()
    _schedulerFinalizers.clear()
    _hookState = None
    logger.info("MultiWan HTTP 运行时钩子已卸载")
