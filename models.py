from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

OPTION_KEY = "multiWanPlan"

RouteMode = Literal["default", "auto", "single_nic", "multi_nic", "router_multi_wan"]
VALID_ROUTE_MODES: tuple[RouteMode, ...] = (
    "default",
    "auto",
    "single_nic",
    "multi_nic",
    "router_multi_wan",
)


@dataclass
class NicInfo:
    ifIndex: int
    ipv6IfIndex: int
    name: str
    description: str
    ipv4: str = ""
    ipv6: str = ""
    hasGateway: bool = False
    linkSpeedMbps: int = 0
    isVirtual: bool = False


@dataclass
class ChannelSpec:
    id: str
    name: str
    kind: str
    weight: int = 1
    enabled: bool = True
    nicIfIndex: int = 0
    nicIpv6IfIndex: int = 0
    localIp: str = ""
    portStart: int = 0
    portEnd: int = 0
    proxyUrl: str = ""

    def toDict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "kind": self.kind,
            "weight": self.weight,
            "enabled": self.enabled,
            "nicIfIndex": self.nicIfIndex,
            "nicIpv6IfIndex": self.nicIpv6IfIndex,
            "localIp": self.localIp,
            "portStart": self.portStart,
            "portEnd": self.portEnd,
            "proxyUrl": self.proxyUrl,
        }

    @classmethod
    def fromDict(cls, data: dict[str, Any]) -> ChannelSpec:
        rawWeight = data.get("weight", 1)
        try:
            weight = max(1, int(rawWeight))
        except (TypeError, ValueError):
            weight = 1

        def parseInt(key: str, default: int = 0) -> int:
            try:
                return int(data.get(key, default) or default)
            except (TypeError, ValueError):
                return default

        return cls(
            id=str(data.get("id", "")),
            name=str(data.get("name", "")),
            kind=str(data.get("kind", "src_port")),
            weight=weight,
            enabled=bool(data.get("enabled", True)),
            nicIfIndex=parseInt("nicIfIndex", 0),
            nicIpv6IfIndex=parseInt("nicIpv6IfIndex", 0),
            localIp=str(data.get("localIp", "") or ""),
            portStart=parseInt("portStart", 0),
            portEnd=parseInt("portEnd", 0),
            proxyUrl=str(data.get("proxyUrl", "") or ""),
        )


@dataclass
class TaskRoutePlan:
    mode: RouteMode = "default"
    singleNicIp: str = ""
    singleNicIfIndex: int = 0
    singleNicIpv6IfIndex: int = 0
    singleNicName: str = ""
    selectedNicIps: list[str] = field(default_factory=list)
    channelIds: list[str] = field(default_factory=list)

    def toDict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "singleNicIp": self.singleNicIp,
            "singleNicIfIndex": self.singleNicIfIndex,
            "singleNicIpv6IfIndex": self.singleNicIpv6IfIndex,
            "singleNicName": self.singleNicName,
            "selectedNicIps": list(self.selectedNicIps),
            "channelIds": list(self.channelIds),
        }

    @classmethod
    def fromDict(cls, data: dict[str, Any]) -> TaskRoutePlan:
        def parseInt(key: str, default: int = 0) -> int:
            try:
                return int(data.get(key, default) or default)
            except (TypeError, ValueError):
                return default

        selectedNicIps = data.get("selectedNicIps")
        channelIds = data.get("channelIds")
        rawMode = str(data.get("mode", "default") or "default")
        mode: RouteMode = rawMode if rawMode in VALID_ROUTE_MODES else "default"

        return cls(
            mode=mode,
            singleNicIp=str(data.get("singleNicIp", "") or ""),
            singleNicIfIndex=parseInt("singleNicIfIndex", 0),
            singleNicIpv6IfIndex=parseInt("singleNicIpv6IfIndex", 0),
            singleNicName=str(data.get("singleNicName", "") or ""),
            selectedNicIps=[str(ip) for ip in selectedNicIps] if isinstance(selectedNicIps, list) else [],
            channelIds=[str(cid) for cid in channelIds] if isinstance(channelIds, list) else [],
        )


def buildRouterChannelsPreset(count: int) -> list[ChannelSpec]:
    clamped = max(2, min(8, int(count)))
    return [
        ChannelSpec(
            id=f"wan{i}",
            name=f"宽带线路 {i} (WAN{i})",
            kind="src_port",
            weight=1,
            enabled=True,
            portStart=40000 + i * 1000,
            portEnd=40999 + i * 1000,
        )
        for i in range(1, clamped + 1)
    ]


def buildDefaultRouterChannels() -> list[ChannelSpec]:
    return buildRouterChannelsPreset(2)
