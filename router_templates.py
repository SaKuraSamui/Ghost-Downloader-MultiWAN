from __future__ import annotations

import json

from .models import ChannelSpec, buildDefaultRouterChannels


def selectTemplateChannels(
    channels: list[ChannelSpec],
    onlySrcPort: bool = True,
) -> list[ChannelSpec]:
    filtered = [
        ch
        for ch in channels
        if ch.enabled and (not onlySrcPort or (ch.kind == "src_port" and ch.portStart > 0 and ch.portEnd >= ch.portStart))
    ]
    if filtered:
        return filtered
    return buildDefaultRouterChannels()


def buildOpenWrtMwan3Template(
    lanIp: str,
    channels: list[ChannelSpec],
    wanPrefix: str = "vwan",
) -> str:
    targetIp = lanIp.strip() or "192.168.1.100"
    prefix = wanPrefix.strip() or "vwan"
    activeChannels = selectTemplateChannels(channels, onlySrcPort=True)

    lines: list[str] = [
        "# OpenWrt mwan3 源端口分流配置 (SSH 直接粘贴执行)",
        f"# 本机局域网 IP: {targetIp}",
        f"# 接口前缀: {prefix} (如使用单线多拨 syncdial 通常为 vwan1/vwan2, 手动多线可改为 wan)",
        "",
    ]

    ruleNames: list[str] = []
    for index, ch in enumerate(activeChannels, start=1):
        wanName = f"{prefix}{index}"
        memberName = f"{wanName}_m1_w1"
        policyName = f"{wanName}_only"
        ruleName = f"gd3_{wanName}"
        ruleNames.append(ruleName)

        lines.extend(
            [
                f"# {ch.name} ({ch.portStart}-{ch.portEnd} -> {wanName})",
                f"uci set mwan3.{memberName}=member",
                f"uci set mwan3.{memberName}.interface='{wanName}'",
                f"uci set mwan3.{memberName}.metric='1'",
                f"uci set mwan3.{memberName}.weight='1'",
                f"uci set mwan3.{policyName}=policy",
                f"uci delete mwan3.{policyName}.use_member 2>/dev/null || true",
                f"uci add_list mwan3.{policyName}.use_member='{memberName}'",
                f"uci set mwan3.{policyName}.last_resort='default'",
                f"uci set mwan3.{ruleName}=rule",
                f"uci set mwan3.{ruleName}.proto='tcp'",
                f"uci set mwan3.{ruleName}.src_ip='{targetIp}/32'",
                f"uci set mwan3.{ruleName}.src_port='{ch.portStart}-{ch.portEnd}'",
                f"uci set mwan3.{ruleName}.use_policy='{policyName}'",
                "",
            ]
        )

    lines.append("# 将分流规则置顶, 确保优先于默认负载均衡规则")
    for position, ruleName in enumerate(ruleNames):
        lines.append(f"uci reorder mwan3.{ruleName}={position}")

    lines.extend(
        [
            "",
            "uci commit mwan3",
            "/etc/init.d/mwan3 restart",
        ]
    )
    return "\n".join(lines)


def buildOpenWrtSingBoxTemplate(
    channels: list[ChannelSpec],
    wanPrefix: str = "pppoe-vwan",
) -> str:
    prefix = wanPrefix.strip() or "pppoe-vwan"
    activeChannels = selectTemplateChannels(channels, onlySrcPort=False)

    inbounds: list[dict] = []
    outbounds: list[dict] = []
    rules: list[dict] = []

    for index, _ in enumerate(activeChannels, start=1):
        inboundTag = f"socks-wan{index}"
        outboundTag = f"direct-wan{index}"
        listenPort = 10800 + index
        netdev = f"{prefix}{index}"

        inbounds.append(
            {
                "type": "socks",
                "tag": inboundTag,
                "listen": "0.0.0.0",
                "listen_port": listenPort,
            }
        )
        outbounds.append(
            {
                "type": "direct",
                "tag": outboundTag,
                "bind_interface": netdev,
            }
        )
        rules.append(
            {
                "inbound": [inboundTag],
                "outbound": outboundTag,
            }
        )

    config = {
        "inbounds": inbounds,
        "outbounds": outbounds,
        "route": {
            "rules": rules,
        },
    }
    return json.dumps(config, indent=2, ensure_ascii=False)


def buildIkuaiPortRouteTemplate(
    lanIp: str,
    channels: list[ChannelSpec],
) -> str:
    targetIp = lanIp.strip() or "192.168.1.100"
    activeChannels = selectTemplateChannels(channels, onlySrcPort=True)

    lines: list[str] = [
        "iKuai (爱快) 端口分流配置步骤:",
        "路径: 流控分流 -> 分流设置 -> 端口分流 -> 添加",
        "说明: 端口分流优先级高于 \"多线负载\", 可直接将对应端口段精准指定到对应外网线路。",
        "",
    ]

    for index, ch in enumerate(activeChannels, start=1):
        lines.extend(
            [
                f"规则 {index}: {ch.name}",
                "  分流方式: 外网线路",
                f"  线路: wan{index} (请按实际多拨线路名选择)",
                "  协议: TCP",
                f"  源地址: {targetIp}",
                f"  源端口: {ch.portStart}-{ch.portEnd}",
                f"  备注: GD3-{ch.id}",
                "",
            ]
        )

    return "\n".join(lines).rstrip()


def buildRouterOsTemplate(
    lanIp: str,
    channels: list[ChannelSpec],
) -> str:
    targetIp = lanIp.strip() or "192.168.1.100"
    activeChannels = selectTemplateChannels(channels, onlySrcPort=True)

    lines: list[str] = [
        "# MikroTik RouterOS v7 源端口策略路由模板",
        f"# 本机局域网 IP: {targetIp}",
        "# 注意: 请确保 FastTrack 规则排除已打 routing-mark 的流量 (或仅对 routing-mark=main 启用 FastTrack)",
        "",
    ]

    for index, ch in enumerate(activeChannels, start=1):
        tableName = f"to-wan{index}"
        gatewayName = f"pppoe-out{index}"
        lines.extend(
            [
                f"# {ch.name} ({ch.portStart}-{ch.portEnd} -> {gatewayName})",
                f'/routing table add name="{tableName}" fib',
                f'/ip route add dst-address=0.0.0.0/0 gateway="{gatewayName}" routing-table="{tableName}"',
                (
                    f"/ip firewall mangle add chain=prerouting protocol=tcp "
                    f"src-address={targetIp} src-port={ch.portStart}-{ch.portEnd} "
                    f'action=mark-routing new-routing-mark="{tableName}" passthrough=no '
                    f'comment="GD3-{ch.id}"'
                ),
                "",
            ]
        )

    return "\n".join(lines).rstrip()


def buildOpnsenseTemplate(
    lanIp: str,
    channels: list[ChannelSpec],
) -> str:
    targetIp = lanIp.strip() or "192.168.1.100"
    activeChannels = selectTemplateChannels(channels, onlySrcPort=True)

    lines: list[str] = [
        "OPNsense / pfSense 策略路由配置步骤:",
        "路径: Firewall -> Rules -> LAN -> Add",
        "重要提示:",
        "1. 请在所有分流规则上方保留一条 RFC1918 内网放行规则 (目标为局域网/NAS 网段, Gateway 选 default), 避免内网访问被强行转发到外网。",
        "2. 将以下规则放在 \"Default allow LAN to any\" 规则上方。",
        "",
    ]

    for index, ch in enumerate(activeChannels, start=1):
        lines.extend(
            [
                f"规则 {index}: {ch.name}",
                "  Action: Pass",
                "  Interface: LAN",
                "  Protocol: TCP",
                f"  Source: {targetIp}/32",
                f"  Source Port Range: {ch.portStart} - {ch.portEnd}",
                "  Destination: any",
                f"  Gateway: WAN{index}_GW (请按实际网关名选择)",
                f"  Description: GD3-{ch.id}",
                "",
            ]
        )

    return "\n".join(lines).rstrip()
