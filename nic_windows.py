from __future__ import annotations

import ctypes
import errno
import ipaddress
import random
import socket
import struct
import sys

from .models import NicInfo

AF_UNSPEC = 0
GAA_FLAG_INCLUDE_PREFIX = 0x0010
GAA_FLAG_INCLUDE_GATEWAYS = 0x0080

ERROR_SUCCESS = 0
ERROR_BUFFER_OVERFLOW = 111

IF_OPER_STATUS_UP = 1
VIRTUAL_IF_TYPES = {24, 131}  # Loopback, Tunnel

IP_UNICAST_IF = 31
IPV6_UNICAST_IF = 31

VIRTUAL_KEYWORDS = (
    "hyper-v",
    "vmware",
    "virtualbox",
    "wsl",
    "tailscale",
    "wireguard",
    "clash",
    "wintun",
    "tap",
    "zerotier",
    "bluetooth",
    "loopback",
    "virtual",
)


class SockAddr(ctypes.Structure):
    _fields_ = [
        ("sa_family", ctypes.c_ushort),
        ("sa_data", ctypes.c_ubyte * 14),
    ]


class SockAddrIn(ctypes.Structure):
    _fields_ = [
        ("sin_family", ctypes.c_ushort),
        ("sin_port", ctypes.c_ushort),
        ("sin_addr", ctypes.c_ubyte * 4),
        ("sin_zero", ctypes.c_ubyte * 8),
    ]


class SockAddrIn6(ctypes.Structure):
    _fields_ = [
        ("sin6_family", ctypes.c_ushort),
        ("sin6_port", ctypes.c_ushort),
        ("sin6_flowinfo", ctypes.c_uint32),
        ("sin6_addr", ctypes.c_ubyte * 16),
        ("sin6_scope_id", ctypes.c_uint32),
    ]


class SocketAddress(ctypes.Structure):
    _fields_ = [
        ("lpSockaddr", ctypes.POINTER(SockAddr)),
        ("iSockaddrLength", ctypes.c_int),
    ]


class IpAdapterUnicastAddress(ctypes.Structure):
    pass


IpAdapterUnicastAddress._fields_ = [
    ("Length", ctypes.c_ulong),
    ("Flags", ctypes.c_ulong),
    ("Next", ctypes.POINTER(IpAdapterUnicastAddress)),
    ("Address", SocketAddress),
]


class IpAdapterGatewayAddress(ctypes.Structure):
    pass


IpAdapterGatewayAddress._fields_ = [
    ("Length", ctypes.c_ulong),
    ("Flags", ctypes.c_ulong),
    ("Next", ctypes.POINTER(IpAdapterGatewayAddress)),
    ("Address", SocketAddress),
]


class IpAdapterAddresses(ctypes.Structure):
    pass


IpAdapterAddresses._fields_ = [
    ("Length", ctypes.c_ulong),
    ("IfIndex", ctypes.c_ulong),
    ("Next", ctypes.POINTER(IpAdapterAddresses)),
    ("AdapterName", ctypes.c_char_p),
    ("FirstUnicastAddress", ctypes.POINTER(IpAdapterUnicastAddress)),
    ("FirstAnycastAddress", ctypes.c_void_p),
    ("FirstMulticastAddress", ctypes.c_void_p),
    ("FirstDnsServerAddress", ctypes.c_void_p),
    ("DnsSuffix", ctypes.c_wchar_p),
    ("Description", ctypes.c_wchar_p),
    ("FriendlyName", ctypes.c_wchar_p),
    ("PhysicalAddress", ctypes.c_ubyte * 8),
    ("PhysicalAddressLength", ctypes.c_ulong),
    ("Flags", ctypes.c_ulong),
    ("Mtu", ctypes.c_ulong),
    ("IfType", ctypes.c_ulong),
    ("OperStatus", ctypes.c_int),
    ("Ipv6IfIndex", ctypes.c_ulong),
    ("ZoneIndices", ctypes.c_ulong * 16),
    ("FirstPrefix", ctypes.c_void_p),
    ("TransmitLinkSpeed", ctypes.c_uint64),
    ("ReceiveLinkSpeed", ctypes.c_uint64),
    ("FirstWinsServerAddress", ctypes.c_void_p),
    ("FirstGatewayAddress", ctypes.POINTER(IpAdapterGatewayAddress)),
]


def isVirtualAdapter(ifType: int, name: str, description: str) -> bool:
    if ifType in VIRTUAL_IF_TYPES:
        return True
    combined = f"{name} {description}".lower()
    return any(keyword in combined for keyword in VIRTUAL_KEYWORDS)


def extractUnicastIps(
    firstUnicast: ctypes.POINTER(IpAdapterUnicastAddress),
) -> tuple[str, str]:
    ipv4 = ""
    ipv6 = ""
    cursor = firstUnicast
    while cursor:
        item = cursor.contents
        sockAddrPtr = item.Address.lpSockaddr
        if sockAddrPtr:
            family = sockAddrPtr.contents.sa_family
            if family == socket.AF_INET and not ipv4:
                addrIn = ctypes.cast(sockAddrPtr, ctypes.POINTER(SockAddrIn)).contents
                ipStr = socket.inet_ntop(socket.AF_INET, bytes(addrIn.sin_addr))
                if not ipStr.startswith("169.254.") and not ipStr.startswith("127."):
                    ipv4 = ipStr
            elif family == socket.AF_INET6 and not ipv6:
                addrIn6 = ctypes.cast(sockAddrPtr, ctypes.POINTER(SockAddrIn6)).contents
                ipStr = socket.inet_ntop(socket.AF_INET6, bytes(addrIn6.sin6_addr))
                lowerIp = ipStr.lower()
                if not lowerIp.startswith("fe80:") and lowerIp != "::1":
                    ipv6 = ipStr
        cursor = item.Next
    return ipv4, ipv6


def listLocalNics(includeVirtual: bool = False) -> list[NicInfo]:
    if sys.platform != "win32":
        return []

    try:
        iphlpapi = ctypes.WinDLL("iphlpapi", use_last_error=True)
    except OSError:
        return []

    getAdaptersAddresses = iphlpapi.GetAdaptersAddresses
    getAdaptersAddresses.argtypes = [
        ctypes.c_ulong,
        ctypes.c_ulong,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_ulong),
    ]
    getAdaptersAddresses.restype = ctypes.c_ulong

    flags = GAA_FLAG_INCLUDE_GATEWAYS | GAA_FLAG_INCLUDE_PREFIX
    bufSize = ctypes.c_ulong(16384)
    buffer = ctypes.create_string_buffer(bufSize.value)

    for _ in range(3):
        ret = getAdaptersAddresses(
            AF_UNSPEC,
            flags,
            None,
            ctypes.byref(buffer),
            ctypes.byref(bufSize),
        )
        if ret == ERROR_SUCCESS:
            break
        if ret == ERROR_BUFFER_OVERFLOW:
            buffer = ctypes.create_string_buffer(bufSize.value)
            continue
        return []
    else:
        return []

    nics: list[NicInfo] = []
    cursor = ctypes.cast(buffer, ctypes.POINTER(IpAdapterAddresses))

    while cursor:
        adapter = cursor.contents
        if adapter.OperStatus == IF_OPER_STATUS_UP:
            ifType = int(adapter.IfType)
            name = adapter.FriendlyName or ""
            description = adapter.Description or ""
            virtual = isVirtualAdapter(ifType, name, description)

            if includeVirtual or (ifType not in VIRTUAL_IF_TYPES and not virtual):
                ipv4, ipv6 = extractUnicastIps(adapter.FirstUnicastAddress)
                if ipv4 or ipv6:
                    hasGateway = bool(adapter.FirstGatewayAddress)
                    rawSpeed = int(adapter.TransmitLinkSpeed)
                    linkSpeedMbps = 0 if rawSpeed >= (1 << 63) else rawSpeed // 1_000_000
                    nics.append(
                        NicInfo(
                            ifIndex=int(adapter.IfIndex),
                            ipv6IfIndex=int(adapter.Ipv6IfIndex),
                            name=name,
                            description=description,
                            ipv4=ipv4,
                            ipv6=ipv6,
                            hasGateway=hasGateway,
                            linkSpeedMbps=linkSpeedMbps,
                            isVirtual=virtual,
                        )
                    )
        cursor = adapter.Next

    nics.sort(
        key=lambda nic: (
            not nic.hasGateway,
            nic.isVirtual,
            -nic.linkSpeedMbps,
            nic.ifIndex,
        )
    )
    return nics


def detectPrimaryLanIp() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            ip = sock.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        pass
    return "192.168.1.100"


def resolveBindIp(family: int, localIp: str) -> str:
    if not localIp:
        return ""
    try:
        addr = ipaddress.ip_address(localIp)
    except ValueError:
        return ""
    if family == socket.AF_INET and addr.version == 4:
        return localIp
    if family == socket.AF_INET6 and addr.version == 6:
        return localIp
    return ""


def createBoundSocket(
    family: int,
    localIp: str = "",
    ifIndex: int = 0,
    portRange: tuple[int, int] | None = None,
    leasedPorts: set[int] | None = None,
) -> tuple[socket.socket, int]:
    sock = socket.socket(family, socket.SOCK_STREAM)
    try:
        sock.setblocking(False)

        if ifIndex > 0 and sys.platform == "win32":
            if family == socket.AF_INET:
                sock.setsockopt(
                    socket.IPPROTO_IP,
                    IP_UNICAST_IF,
                    struct.pack("!I", ifIndex),
                )
            elif family == socket.AF_INET6:
                sock.setsockopt(
                    socket.IPPROTO_IPV6,
                    IPV6_UNICAST_IF,
                    struct.pack("I", ifIndex),
                )

        bindIp = resolveBindIp(family, localIp)

        if portRange is not None:
            startPort, endPort = portRange
            if startPort <= 0 or endPort < startPort:
                raise ValueError(f"Invalid port range: {portRange}")

            span = endPort - startPort + 1
            offset = random.randrange(span)
            lastError: OSError | None = None

            for step in range(span):
                candidatePort = startPort + ((offset + step) % span)
                if leasedPorts is not None and candidatePort in leasedPorts:
                    continue
                try:
                    sock.bind((bindIp, candidatePort))
                except OSError as exc:
                    lastError = exc
                    continue
                if leasedPorts is not None:
                    leasedPorts.add(candidatePort)
                return sock, candidatePort

            if lastError is not None:
                raise lastError
            raise OSError(
                errno.EADDRINUSE,
                f"No available port in range {startPort}-{endPort}",
            )

        if bindIp or ifIndex > 0:
            sock.bind((bindIp, 0))
        return sock, 0
    except Exception:
        sock.close()
        raise
