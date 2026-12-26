from __future__ import annotations

import asyncio
import contextlib
import socket
import time
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING

from loguru import logger

from .models import ChannelSpec, NicInfo, TaskRoutePlan
from .nic_windows import createBoundSocket, listLocalNics

if TYPE_CHECKING:
    from .config import MultiWanConfig
    from .socks5_bridge import LocalSocks5Bridge

ERROR_THRESHOLD = 3
COOLDOWN_SECONDS = 30.0
EWMA_ALPHA = 0.3
IP_BOUND_STATUS_CODES = frozenset({401, 403})


@dataclass
class ChannelState:
    spec: ChannelSpec
    proxyUrl: str
    activeCount: int = 0
    ewmaSpeed: float = 0.0
    successCount: int = 0
    consecutiveErrors: int = 0
    cooldownUntil: float = 0.0
    assignedCount: int = 0


def buildNicChannelId(ifIndex: int, localIp: str) -> str:
    safeIp = (localIp or "auto").replace(".", "_").replace(":", "_")
    return f"nic_{ifIndex}_{safeIp}"


def buildNicChannelSpec(nic: NicInfo, *, weight: int = 1) -> ChannelSpec:
    localIp = nic.ipv4 or nic.ipv6
    return ChannelSpec(
        id=buildNicChannelId(nic.ifIndex or nic.ipv6IfIndex, localIp),
        name=nic.name or localIp or f"NIC {nic.ifIndex}",
        kind="local_nic",
        weight=max(1, weight),
        enabled=True,
        nicIfIndex=nic.ifIndex,
        nicIpv6IfIndex=nic.ipv6IfIndex,
        localIp=localIp,
    )


def _buildSingleNicSpecs(plan: TaskRoutePlan, config: MultiWanConfig) -> list[ChannelSpec]:
    nics = listLocalNics(includeVirtual=config.includeVirtualNics.value)
    matched: NicInfo | None = None
    for nic in nics:
        if plan.singleNicIp and plan.singleNicIp in {nic.ipv4, nic.ipv6}:
            matched = nic
            break
        if plan.singleNicIfIndex > 0 and nic.ifIndex == plan.singleNicIfIndex:
            matched = nic
            break
        if plan.singleNicName and nic.name == plan.singleNicName:
            matched = nic
            break

    if matched is not None:
        return [buildNicChannelSpec(matched, weight=1)]

    if plan.singleNicIp or plan.singleNicIfIndex > 0 or plan.singleNicIpv6IfIndex > 0:
        return [
            ChannelSpec(
                id=buildNicChannelId(
                    plan.singleNicIfIndex or plan.singleNicIpv6IfIndex,
                    plan.singleNicIp,
                ),
                name=plan.singleNicName or plan.singleNicIp or f"NIC {plan.singleNicIfIndex}",
                kind="local_nic",
                weight=1,
                enabled=True,
                nicIfIndex=plan.singleNicIfIndex,
                nicIpv6IfIndex=plan.singleNicIpv6IfIndex,
                localIp=plan.singleNicIp,
            )
        ]
    return []


def _buildMultiNicSpecs(
    plan: TaskRoutePlan,
    config: MultiWanConfig,
    *,
    minRequired: int = 1,
) -> list[ChannelSpec]:
    nics = listLocalNics(includeVirtual=config.includeVirtualNics.value)
    usable = [nic for nic in nics if nic.ipv4 or nic.ipv6]
    if plan.selectedNicIps:
        selected = set(plan.selectedNicIps)
        usable = [nic for nic in usable if nic.ipv4 in selected or nic.ipv6 in selected]
    else:
        withGateway = [nic for nic in usable if nic.hasGateway]
        if withGateway:
            usable = withGateway

    if len(usable) < minRequired:
        return []

    specs: list[ChannelSpec] = []
    for nic in usable:
        weight = max(1, nic.linkSpeedMbps // 100) if nic.linkSpeedMbps > 0 else 1
        specs.append(buildNicChannelSpec(nic, weight=weight))
    return specs


def resolvePlanChannels(plan: TaskRoutePlan, config: MultiWanConfig) -> list[ChannelSpec]:
    mode = plan.mode
    if mode == "default":
        return []

    if mode == "auto":
        return _buildMultiNicSpecs(TaskRoutePlan(mode="multi_nic"), config, minRequired=2)

    if mode == "single_nic":
        return _buildSingleNicSpecs(plan, config)

    if mode == "multi_nic":
        return _buildMultiNicSpecs(plan, config)

    if mode == "router_multi_wan":
        channels = [ch for ch in config.loadRouterChannels() if ch.enabled]
        if plan.channelIds:
            allowed = set(plan.channelIds)
            channels = [ch for ch in channels if ch.id in allowed]
        return channels

    return []


async def probeChannel(
    channel: ChannelSpec,
    bridge: LocalSocks5Bridge | None = None,
    targetHost: str = "www.baidu.com",
    targetPort: int = 443,
    timeout: float = 4.0,
) -> tuple[bool, float, str]:
    start = time.perf_counter()

    if channel.kind == "proxy":
        proxyUrl = channel.proxyUrl.strip()
        if not proxyUrl:
            return False, 0.0, "代理地址为空"
        scheme = "http" if targetPort == 80 else "https"
        defaultPort = 80 if scheme == "http" else 443
        url = (
            f"{scheme}://{targetHost}"
            if targetPort == defaultPort
            else f"{scheme}://{targetHost}:{targetPort}"
        )
        try:
            from wreq import Client, Proxy

            client = Client(
                proxies=[Proxy.all(proxyUrl)],
                timeout=timedelta(seconds=timeout),
                tls_verify=False,
            )
            response = await asyncio.wait_for(client.head(url), timeout=timeout)
            latencyMs = round((time.perf_counter() - start) * 1000.0, 1)
            status = getattr(response, "status", None)
            if status is not None:
                return True, latencyMs, f"连接正常 (HTTP {status}, {latencyMs:.0f} ms)"
            return True, latencyMs, f"连接正常 ({latencyMs:.0f} ms)"
        except asyncio.TimeoutError:
            latencyMs = round((time.perf_counter() - start) * 1000.0, 1)
            return False, latencyMs, f"代理连接超时 ({timeout:.0f} s)"
        except Exception as exc:
            latencyMs = round((time.perf_counter() - start) * 1000.0, 1)
            return False, latencyMs, f"代理连接失败: {exc}"

    if channel.kind not in {"local_nic", "src_port"}:
        return False, 0.0, f"不支持的通道类型: {channel.kind}"

    loop = asyncio.get_running_loop()
    try:
        infos = await asyncio.wait_for(
            loop.getaddrinfo(targetHost, targetPort, type=socket.SOCK_STREAM),
            timeout=timeout,
        )
    except asyncio.TimeoutError:
        latencyMs = round((time.perf_counter() - start) * 1000.0, 1)
        return False, latencyMs, "DNS 解析超时"
    except OSError as exc:
        latencyMs = round((time.perf_counter() - start) * 1000.0, 1)
        return False, latencyMs, f"DNS 解析失败: {exc}"

    ipv4Items: list[tuple[int, tuple]] = []
    ipv6Items: list[tuple[int, tuple]] = []
    for family, _, _, _, sockaddr in infos:
        if family == socket.AF_INET:
            ipv4Items.append((family, sockaddr))
        elif family == socket.AF_INET6:
            ipv6Items.append((family, sockaddr))

    if channel.kind == "local_nic":
        hasV4 = channel.nicIfIndex > 0 or (bool(channel.localIp) and ":" not in channel.localIp)
        hasV6 = channel.nicIpv6IfIndex > 0 or (bool(channel.localIp) and ":" in channel.localIp)
        if hasV4 and not hasV6:
            candidates = ipv4Items or ipv6Items
        elif hasV6 and not hasV4:
            candidates = ipv6Items or ipv4Items
        else:
            candidates = ipv4Items + ipv6Items
    else:
        candidates = ipv4Items + ipv6Items

    if not candidates:
        latencyMs = round((time.perf_counter() - start) * 1000.0, 1)
        return False, latencyMs, "未解析到可用目标地址"

    leasedPorts: set[int] | None = getattr(bridge, "_leasedPorts", None) if bridge is not None else None
    lastError = "连接失败"

    for family, sockaddr in candidates:
        remaining = timeout - (time.perf_counter() - start)
        if remaining <= 0.05:
            lastError = f"连接超时 ({timeout:.0f} s)"
            break

        ifIndex = (
            channel.nicIfIndex
            if family == socket.AF_INET
            else channel.nicIpv6IfIndex
        )
        portRange: tuple[int, int] | None = None
        if channel.kind == "src_port" and channel.portStart > 0 and channel.portEnd >= channel.portStart:
            portRange = (channel.portStart, channel.portEnd)

        sock: socket.socket | None = None
        leasedPort = 0
        try:
            sock, leasedPort = createBoundSocket(
                family=family,
                localIp=channel.localIp,
                ifIndex=ifIndex,
                portRange=portRange,
                leasedPorts=leasedPorts,
            )
            await asyncio.wait_for(
                loop.sock_connect(sock, sockaddr),
                timeout=remaining,
            )
            latencyMs = round((time.perf_counter() - start) * 1000.0, 1)
            return True, latencyMs, f"连接正常 ({latencyMs:.0f} ms)"
        except asyncio.TimeoutError:
            lastError = f"连接超时 ({timeout:.0f} s)"
        except (OSError, ValueError) as exc:
            lastError = str(exc) or exc.__class__.__name__
        finally:
            if sock is not None:
                with contextlib.suppress(OSError):
                    sock.close()
            if leasedPort > 0 and leasedPorts is not None:
                leasedPorts.discard(leasedPort)

    latencyMs = round((time.perf_counter() - start) * 1000.0, 1)
    return False, latencyMs, f"连接失败: {lastError}"


class ChannelScheduler:
    def __init__(
        self,
        plan: TaskRoutePlan,
        config: MultiWanConfig,
        bridge: LocalSocks5Bridge,
    ) -> None:
        self._channels: list[ChannelState] = []
        self._byId: dict[str, ChannelState] = {}
        self._pinnedChannelId: str | None = None
        self._primaryChannelId: str | None = None

        specs = self._buildChannelSpecs(plan, config)
        for spec in specs:
            if not spec.enabled:
                continue
            proxyUrl = self._resolveProxyUrl(spec, bridge)
            if not proxyUrl:
                continue
            state = ChannelState(spec=spec, proxyUrl=proxyUrl)
            self._channels.append(state)
            self._byId[spec.id] = state

        if self._channels:
            self._primaryChannelId = self._channels[0].spec.id

    @property
    def isActive(self) -> bool:
        return bool(self._channels)

    @property
    def isPinned(self) -> bool:
        return self._pinnedChannelId is not None

    @property
    def channels(self) -> list[ChannelSpec]:
        return [state.spec for state in self._channels]

    def _buildChannelSpecs(self, plan: TaskRoutePlan, config: MultiWanConfig) -> list[ChannelSpec]:
        return resolvePlanChannels(plan, config)

    def _resolveProxyUrl(self, spec: ChannelSpec, bridge: LocalSocks5Bridge) -> str:
        if spec.kind in {"local_nic", "src_port"}:
            if bridge.port <= 0:
                return ""
            return bridge.registerChannel(spec)
        if spec.kind == "proxy":
            return spec.proxyUrl.strip()
        return ""

    def acquireChannel(self, subworkerId: int) -> tuple[ChannelSpec, str] | None:
        if not self._channels:
            return None

        if self._pinnedChannelId is not None:
            pinned = self._byId.get(self._pinnedChannelId)
            if pinned is not None:
                pinned.activeCount += 1
                pinned.assignedCount += 1
                return pinned.spec, pinned.proxyUrl

        now = time.monotonic()
        healthy = [ch for ch in self._channels if ch.cooldownUntil <= now]
        if not healthy:
            chosen = min(self._channels, key=lambda ch: ch.cooldownUntil)
        else:
            chosen = min(
                healthy,
                key=lambda ch: (
                    ch.activeCount / max(1, ch.spec.weight),
                    -ch.ewmaSpeed,
                    ch.assignedCount / max(1, ch.spec.weight),
                ),
            )

        chosen.activeCount += 1
        chosen.assignedCount += 1
        return chosen.spec, chosen.proxyUrl

    def releaseChannel(
        self,
        channelId: str,
        receivedBytes: int,
        elapsedSec: float,
        error: Exception | None = None,
        httpStatus: int | None = None,
    ) -> None:
        state = self._byId.get(channelId)
        if state is None:
            return

        state.activeCount = max(0, state.activeCount - 1)

        if receivedBytes > 0 and elapsedSec > 0:
            sampleSpeed = receivedBytes / elapsedSec
            if state.ewmaSpeed <= 0:
                state.ewmaSpeed = sampleSpeed
            else:
                state.ewmaSpeed = (
                    EWMA_ALPHA * sampleSpeed + (1.0 - EWMA_ALPHA) * state.ewmaSpeed
                )

        if (
            httpStatus in IP_BOUND_STATUS_CODES
            and self._primaryChannelId is not None
            and channelId != self._primaryChannelId
        ):
            primary = self._byId.get(self._primaryChannelId)
            if primary is not None and primary.successCount > 0:
                self._pinnedChannelId = self._primaryChannelId
                logger.warning(
                    "检测到 IP 绑定链接，通道 {} 返回 HTTP {}，已回退并锁定至主通道 {}",
                    state.spec.name,
                    httpStatus,
                    primary.spec.name,
                )

        hasFailure = error is not None or (httpStatus is not None and httpStatus >= 400)
        if not hasFailure:
            state.consecutiveErrors = 0
            state.cooldownUntil = 0.0
            if receivedBytes > 0 or (httpStatus is not None and 200 <= httpStatus < 300):
                state.successCount += 1
            return

        state.consecutiveErrors += 1
        if state.consecutiveErrors >= ERROR_THRESHOLD:
            state.cooldownUntil = time.monotonic() + COOLDOWN_SECONDS
            state.consecutiveErrors = 0
            logger.warning(
                "通道 {} 连续失败 {} 次，进入 {} 秒冷却",
                state.spec.name,
                ERROR_THRESHOLD,
                int(COOLDOWN_SECONDS),
            )
