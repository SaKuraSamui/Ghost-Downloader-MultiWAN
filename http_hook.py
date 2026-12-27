from __future__ import annotations

import asyncio
import contextlib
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
from wreq.emulation import Platform, Profile
from wreq.redirect import Policy

import app.client as appClientModule
import app.config.cfg as cfgModule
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
_inBuildClientProxy: ContextVar[str | None] = ContextVar("multi_wan_in_build_client_proxy", default=None)
_proxyApplied: ContextVar[bool] = ContextVar("multi_wan_proxy_applied", default=False)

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
    origAppProxy: Callable[..., Any] | None = None
    origCfgProxy: Callable[..., Any] | None = None
    origAppClient: Any = None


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


def normalizeEmulation(value: Any) -> tuple[Any, Any]:
    """Normalize GD3 emulation values (Emulation, Profile, tuple, None) for wreq.Client.

    Returns (emulation_or_profile, http2_options_or_none).
    """
    if value is None or isinstance(value, (Emulation, Profile)):
        return value, None

    if isinstance(value, tuple):
        if not value or value[0] is None:
            return None, None
        first = value[0]
        second = value[1] if len(value) >= 2 else None
        if isinstance(first, Emulation):
            http2Opts = second if second is not None and not isinstance(second, (Platform, bool)) else None
            return first, http2Opts
        if isinstance(first, Profile):
            kwargs: dict[str, Any] = {"profile": first}
            if len(value) >= 2 and isinstance(value[1], Platform):
                kwargs["platform"] = value[1]
            if len(value) >= 3 and isinstance(value[2], bool):
                kwargs["http2"] = value[2]
            if len(value) >= 4 and isinstance(value[3], bool):
                kwargs["headers"] = value[3]
            return (Emulation(**kwargs) if len(kwargs) > 1 else first), None
        for item in value:
            if isinstance(item, (Emulation, Profile)):
                return item, None
        return None, None

    return value, None


def buildProxiedClient(
    *,
    emulation: Any = ...,
    headers: dict | None = None,
    userAgent: str | None = None,
    sourceUserAgent: str = "",
    timeout: int | None = None,
    readTimeout: int | None = None,
    shouldVerifySsl: bool | None = None,
    proxyUrl: str,
    **_extraKwargs: Any,
) -> Client:
    rawResolved = toEmulation("") if emulation is ... else emulation
    resolved, http2Options = normalizeEmulation(rawResolved)
    if shouldVerifySsl is None:
        shouldVerifySsl = cfg.shouldVerifySsl.value
    if shouldVerifySsl:
        certStoreFn = getattr(appClientModule, "certStore", None)
        tlsVerify: Any = certStoreFn() if callable(certStoreFn) else Path(certifi.where())
    else:
        tlsVerify = False
    config: dict[str, Any] = {
        "tls_verify": tlsVerify,
        "redirect": Policy.limited(10),
        "proxies": [Proxy.all(proxyUrl)],
    }
    if cfg.shouldUseSystemDns.value:
        config["dns_options"] = DnsOptions(system_dns=True)

    if resolved is not None:
        config["emulation"] = resolved
        if http2Options is not None:
            config["http2_options"] = http2Options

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
    origAppProxy = getattr(appClientModule, "proxy", None)
    origCfgProxy = getattr(cfgModule, "proxy", None)
    origAppClient = getattr(appClientModule, "Client", None)

    def wrappedAppProxy(*args: Any, **kwargs: Any) -> Any:
        proxyUrl = _inBuildClientProxy.get()
        if proxyUrl:
            _proxyApplied.set(True)
            return proxyUrl
        assert origAppProxy is not None
        return origAppProxy(*args, **kwargs)

    def wrappedCfgProxy(*args: Any, **kwargs: Any) -> Any:
        proxyUrl = _inBuildClientProxy.get()
        if proxyUrl:
            _proxyApplied.set(True)
            return proxyUrl
        assert origCfgProxy is not None
        return origCfgProxy(*args, **kwargs)

    def wrappedAppClient(*args: Any, **kwargs: Any) -> Any:
        proxyUrl = _inBuildClientProxy.get()
        if proxyUrl:
            kwargs.pop("no_proxy", None)
            kwargs["proxies"] = [Proxy.all(proxyUrl)]
            _proxyApplied.set(True)
        assert origAppClient is not None
        return origAppClient(*args, **kwargs)

    def wrappedBuildClient(*args: Any, **kwargs: Any) -> Client:
        proxyUrl = _activeProxyUrl.get()
        if not proxyUrl:
            return origAppBuildClient(*args, **kwargs)

        inBuildToken = _inBuildClientProxy.set(proxyUrl)
        appliedToken = _proxyApplied.set(False)
        try:
            client = origAppBuildClient(*args, **kwargs)
            applied = _proxyApplied.get()
        finally:
            _proxyApplied.reset(appliedToken)
            _inBuildClientProxy.reset(inBuildToken)

        if applied:
            return client

        with contextlib.suppress(Exception):
            client.close()
        logger.debug("MultiWan origAppBuildClient 未触发代理钩子，回退 buildProxiedClient: {}", proxyUrl)
        return buildProxiedClient(*args, **kwargs, proxyUrl=proxyUrl)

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
        stepId = getattr(self, "stepId", "") or id(self)
        if scheduler.isActive:
            chSummary = ", ".join(
                f"{ch.id}({ch.kind}:{ch.portStart}-{ch.portEnd})"
                if ch.kind == "src_port"
                else f"{ch.id}({ch.kind}:{ch.localIp or ch.proxyUrl})"
                for ch in scheduler.channels
            )
            logger.info(
                "MultiWan 任务路由已激活: step={} mode={} channels=[{}]",
                stepId,
                plan.mode,
                chSummary,
            )
        elif plan.mode != "default":
            logger.warning(
                "MultiWan 任务路由未激活 (无可用通道): step={} mode={} bridgePort={}",
                stepId,
                plan.mode,
                state.bridge.port,
            )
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
            logger.info(
                "MultiWan 分片分配通道: step={} subworker={} -> {} ({})",
                getattr(self, "stepId", "") or id(self),
                getattr(subworker, "index", 0),
                channelSpec.id,
                channelSpec.kind,
            )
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
    if origAppProxy is not None:
        appClientModule.proxy = wrappedAppProxy
    if origCfgProxy is not None:
        cfgModule.proxy = wrappedCfgProxy
    if origAppClient is not None:
        appClientModule.Client = wrappedAppClient
    appClientModule.buildClient = wrappedBuildClient
    httpTaskModule.buildClient = wrappedBuildClient
    bridge.setFallbackProxyGetter(origCfgProxy)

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
        origAppProxy=origAppProxy,
        origCfgProxy=origCfgProxy,
        origAppClient=origAppClient,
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
    if state.origAppProxy is not None:
        appClientModule.proxy = state.origAppProxy
    if state.origCfgProxy is not None:
        cfgModule.proxy = state.origCfgProxy
    if state.origAppClient is not None:
        appClientModule.Client = state.origAppClient
    appClientModule.buildClient = state.origAppBuildClient
    state.httpTaskModule.buildClient = state.origHttpBuildClient
    state.bridge.setFallbackProxyGetter(None)
    _stepSchedulers.clear()
    for fin in list(_schedulerFinalizers.values()):
        fin.detach()
    _schedulerFinalizers.clear()
    _hookState = None
    logger.info("MultiWan HTTP 运行时钩子已卸载")
