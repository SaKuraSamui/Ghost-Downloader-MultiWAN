from __future__ import annotations

import asyncio
import base64
import contextlib
import ipaddress
import re
import socket
import struct
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote, urlsplit

from loguru import logger

from .models import ChannelSpec
from .nic_windows import createBoundSocket

if TYPE_CHECKING:
    from collections.abc import Callable

_BILI_MCDN_IPV4_RE = re.compile(
    r"^xy(\d{1,3})x(\d{1,3})x(\d{1,3})x(\d{1,3})xy\.mcdn\.bilivideo\.(?:cn|com)$",
    re.IGNORECASE,
)


def decodeMcdnIpv4Fallback(host: str) -> str | None:
    """Decode Bilibili MCDN IP-encoded hostnames (xy<a>x<b>x<c>x<d>xy.mcdn.bilivideo.cn)
    when local DNS returns NXDOMAIN or sinkholes the domain.
    """
    match = _BILI_MCDN_IPV4_RE.match(host.strip().rstrip("."))
    if not match:
        return None
    candidate = ".".join(match.groups())
    try:
        addr = ipaddress.IPv4Address(candidate)
    except ValueError:
        return None
    if addr.is_private or addr.is_loopback or addr.is_multicast or addr.is_reserved or addr.is_unspecified:
        return None
    return str(addr)


def isSinkholeIp(ipStr: str) -> bool:
    try:
        addr = ipaddress.ip_address(ipStr)
    except ValueError:
        return False
    return addr.is_unspecified

SOCKS_VERSION = 0x05
AUTH_NONE = 0x00
AUTH_USERPASS = 0x02
AUTH_NO_ACCEPTABLE = 0xFF
AUTH_USERPASS_VERSION = 0x01

CMD_CONNECT = 0x01

ATYP_IPV4 = 0x01
ATYP_DOMAIN = 0x03
ATYP_IPV6 = 0x04

REP_SUCCEEDED = 0x00
REP_GENERAL_FAILURE = 0x01
REP_HOST_UNREACHABLE = 0x04
REP_CONNECTION_REFUSED = 0x05
REP_COMMAND_NOT_SUPPORTED = 0x07
REP_ATYP_NOT_SUPPORTED = 0x08

CONNECT_TIMEOUT_SECONDS = 15.0
HANDSHAKE_TIMEOUT_SECONDS = 10.0
RELAY_CHUNK_SIZE = 65536


def buildSocksReply(rep: int) -> bytes:
    return bytes([SOCKS_VERSION, rep, 0x00, ATYP_IPV4, 0, 0, 0, 0, 0, 0])


async def pipeStream(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
) -> None:
    try:
        while True:
            chunk = await reader.read(RELAY_CHUNK_SIZE)
            if not chunk:
                break
            writer.write(chunk)
            await writer.drain()
    except (OSError, asyncio.CancelledError):
        pass
    finally:
        with contextlib.suppress(OSError, RuntimeError):
            if writer.can_write_eof():
                writer.write_eof()


class LocalSocks5Bridge:
    def __init__(self) -> None:
        self._server: asyncio.AbstractServer | None = None
        self._port: int = 0
        self._channels: dict[str, ChannelSpec] = {}
        self._leasedPorts: set[int] = set()
        self._clientTasks: set[asyncio.Task[None]] = set()
        self._fallbackProxyGetter: Callable[[], str | None] | None = None

    def setFallbackProxyGetter(self, getter: Callable[[], str | None] | None) -> None:
        self._fallbackProxyGetter = getter

    @property
    def port(self) -> int:
        return self._port

    async def start(self) -> int:
        if self._server is not None and self._port > 0:
            return self._port

        self._server = await asyncio.start_server(
            self._onClientConnected,
            host="127.0.0.1",
            port=0,
        )
        sockets = self._server.sockets
        if not sockets:
            await self.stop()
            raise RuntimeError("Failed to bind local SOCKS5 bridge socket")
        self._port = int(sockets[0].getsockname()[1])
        logger.info("MultiWan 本地 SOCKS5 桥接已启动: 127.0.0.1:{}", self._port)
        return self._port

    async def stop(self) -> None:
        server = self._server
        self._server = None
        self._port = 0

        if server is not None:
            server.close()

        tasks = list(self._clientTasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

        if server is not None:
            with contextlib.suppress(OSError, asyncio.CancelledError, asyncio.TimeoutError):
                await asyncio.wait_for(server.wait_closed(), timeout=2.0)

        self._clientTasks.clear()
        self._leasedPorts.clear()

    def registerChannel(self, channel: ChannelSpec) -> str:
        self._channels[channel.id] = channel
        return f"socks5h://{channel.id}:x@127.0.0.1:{self._port}"

    def syncChannels(self, channels: list[ChannelSpec]) -> None:
        self._channels = {channel.id: channel for channel in channels}

    def _onClientConnected(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        task = asyncio.create_task(self._serveClient(reader, writer))
        self._clientTasks.add(task)
        task.add_done_callback(self._clientTasks.discard)

    async def _serveClient(
        self,
        clientReader: asyncio.StreamReader,
        clientWriter: asyncio.StreamWriter,
    ) -> None:
        remoteWriter: asyncio.StreamWriter | None = None
        leasedPort = 0

        try:
            channelId = await asyncio.wait_for(
                self._negotiateAuth(clientReader, clientWriter),
                timeout=HANDSHAKE_TIMEOUT_SECONDS,
            )
            if channelId is None:
                return

            target = await asyncio.wait_for(
                self._readConnectRequest(clientReader, clientWriter),
                timeout=HANDSHAKE_TIMEOUT_SECONDS,
            )
            if target is None:
                return

            host, port, atyp = target
            channel = self._channels.get(channelId) if channelId else None

            remoteReader, remoteWriter, leasedPort = await self._openTargetConnection(
                host,
                port,
                atyp,
                channel,
            )
            if remoteReader is None or remoteWriter is None:
                clientWriter.write(buildSocksReply(REP_CONNECTION_REFUSED))
                await clientWriter.drain()
                return

            clientWriter.write(buildSocksReply(REP_SUCCEEDED))
            await clientWriter.drain()

            await asyncio.gather(
                pipeStream(clientReader, remoteWriter),
                pipeStream(remoteReader, clientWriter),
                return_exceptions=True,
            )
        except (OSError, asyncio.IncompleteReadError, asyncio.TimeoutError, asyncio.CancelledError):
            pass
        finally:
            if remoteWriter is not None:
                with contextlib.suppress(OSError, RuntimeError):
                    remoteWriter.close()
                with contextlib.suppress(OSError, RuntimeError, asyncio.CancelledError):
                    await remoteWriter.wait_closed()

            with contextlib.suppress(OSError, RuntimeError):
                clientWriter.close()
            with contextlib.suppress(OSError, RuntimeError, asyncio.CancelledError):
                await clientWriter.wait_closed()

            if leasedPort > 0:
                self._leasedPorts.discard(leasedPort)

    async def _negotiateAuth(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> str | None:
        header = await reader.readexactly(2)
        version, methodCount = header[0], header[1]
        if version != SOCKS_VERSION or methodCount == 0:
            return None

        methods = await reader.readexactly(methodCount)

        if AUTH_USERPASS in methods:
            writer.write(bytes([SOCKS_VERSION, AUTH_USERPASS]))
            await writer.drain()

            authHeader = await reader.readexactly(2)
            authVer, userLen = authHeader[0], authHeader[1]
            if authVer != AUTH_USERPASS_VERSION:
                writer.write(bytes([AUTH_USERPASS_VERSION, 0x01]))
                await writer.drain()
                return None

            usernameBytes = await reader.readexactly(userLen) if userLen > 0 else b""
            passLenBytes = await reader.readexactly(1)
            passLen = passLenBytes[0]
            if passLen > 0:
                await reader.readexactly(passLen)

            writer.write(bytes([AUTH_USERPASS_VERSION, 0x00]))
            await writer.drain()
            return usernameBytes.decode("utf-8", errors="ignore")

        if AUTH_NONE in methods:
            writer.write(bytes([SOCKS_VERSION, AUTH_NONE]))
            await writer.drain()
            return ""

        writer.write(bytes([SOCKS_VERSION, AUTH_NO_ACCEPTABLE]))
        await writer.drain()
        return None

    async def _readConnectRequest(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> tuple[str, int, int] | None:
        header = await reader.readexactly(4)
        version, cmd, _, atyp = header[0], header[1], header[2], header[3]
        if version != SOCKS_VERSION:
            return None

        if cmd != CMD_CONNECT:
            writer.write(buildSocksReply(REP_COMMAND_NOT_SUPPORTED))
            await writer.drain()
            return None

        if atyp == ATYP_IPV4:
            rawAddr = await reader.readexactly(4)
            host = socket.inet_ntop(socket.AF_INET, rawAddr)
        elif atyp == ATYP_DOMAIN:
            domainLen = (await reader.readexactly(1))[0]
            rawDomain = await reader.readexactly(domainLen)
            host = rawDomain.decode("utf-8", errors="ignore")
        elif atyp == ATYP_IPV6:
            rawAddr = await reader.readexactly(16)
            host = socket.inet_ntop(socket.AF_INET6, rawAddr)
        else:
            writer.write(buildSocksReply(REP_ATYP_NOT_SUPPORTED))
            await writer.drain()
            return None

        rawPort = await reader.readexactly(2)
        port = struct.unpack("!H", rawPort)[0]
        return host, port, atyp

    async def _openTargetConnection(
        self,
        host: str,
        port: int,
        atyp: int,
        channel: ChannelSpec | None,
    ) -> tuple[asyncio.StreamReader | None, asyncio.StreamWriter | None, int]:
        loop = asyncio.get_running_loop()
        candidates = await self._resolveTargets(loop, host, port, atyp, channel)
        lastError: Exception | None = None

        for family, sockaddr in candidates:
            ifIndex = 0
            localIp = ""
            portRange: tuple[int, int] | None = None

            if channel is not None:
                if channel.kind == "local_nic":
                    localIp = channel.localIp
                    ifIndex = (
                        channel.nicIfIndex
                        if family == socket.AF_INET
                        else channel.nicIpv6IfIndex
                    )
                elif channel.kind == "src_port":
                    localIp = channel.localIp
                    ifIndex = (
                        channel.nicIfIndex
                        if family == socket.AF_INET
                        else channel.nicIpv6IfIndex
                    )
                    if channel.portStart > 0 and channel.portEnd >= channel.portStart:
                        portRange = (channel.portStart, channel.portEnd)

            sock: socket.socket | None = None
            leasedPort = 0
            try:
                sock, leasedPort = createBoundSocket(
                    family=family,
                    localIp=localIp,
                    ifIndex=ifIndex,
                    portRange=portRange,
                    leasedPorts=self._leasedPorts,
                )
                await asyncio.wait_for(
                    loop.sock_connect(sock, sockaddr),
                    timeout=CONNECT_TIMEOUT_SECONDS,
                )
                sockname = sock.getsockname()
                reader, writer = await asyncio.open_connection(sock=sock)
                if channel is not None:
                    logger.info(
                        "MultiWan 桥接出站: channel={} ({}) local={}:{} -> {}:{}",
                        channel.id,
                        channel.kind,
                        sockname[0],
                        sockname[1],
                        host,
                        port,
                    )
                return reader, writer, leasedPort
            except (OSError, ValueError, asyncio.TimeoutError) as exc:
                lastError = exc
                if sock is not None:
                    with contextlib.suppress(OSError):
                        sock.close()
                if leasedPort > 0:
                    self._leasedPorts.discard(leasedPort)
                continue

        fallbackProxyUrl = self._getFallbackProxyUrl()
        if fallbackProxyUrl:
            proxyReader, proxyWriter = await self._openViaUpstreamProxy(
                fallbackProxyUrl,
                host,
                port,
                atyp,
            )
            if proxyReader is not None and proxyWriter is not None:
                logger.info(
                    "MultiWan 桥接直连失败，已回退上游代理: channel={} target={}:{} proxy={}",
                    channel.id if channel is not None else "-",
                    host,
                    port,
                    fallbackProxyUrl,
                )
                return proxyReader, proxyWriter, 0

        if channel is not None:
            logger.warning(
                "MultiWan 桥接出站失败: channel={} ({}) target={}:{} candidates={} err={}",
                channel.id,
                channel.kind,
                host,
                port,
                len(candidates),
                repr(lastError),
            )
        return None, None, 0

    def _getFallbackProxyUrl(self) -> str | None:
        getter = self._fallbackProxyGetter
        if getter is None:
            return None
        try:
            url = getter()
        except Exception:
            return None
        return str(url).strip() if url else None

    async def _openViaUpstreamProxy(
        self,
        proxyUrl: str,
        host: str,
        port: int,
        atyp: int,
    ) -> tuple[asyncio.StreamReader | None, asyncio.StreamWriter | None]:
        parsed = urlsplit(proxyUrl)
        scheme = (parsed.scheme or "").lower()
        proxyHost = parsed.hostname
        proxyPort = parsed.port
        if not proxyHost or not proxyPort:
            return None, None
        if proxyHost in {"127.0.0.1", "localhost", "::1"} and proxyPort == self._port:
            return None, None

        writer: asyncio.StreamWriter | None = None
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(proxyHost, proxyPort),
                timeout=CONNECT_TIMEOUT_SECONDS,
            )
            if scheme in {"http", "https"}:
                authority = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
                lines = [
                    f"CONNECT {authority} HTTP/1.1",
                    f"Host: {authority}",
                    "Proxy-Connection: Keep-Alive",
                ]
                if parsed.username is not None or parsed.password is not None:
                    user = unquote(parsed.username or "")
                    pwd = unquote(parsed.password or "")
                    token = base64.b64encode(f"{user}:{pwd}".encode("utf-8")).decode("ascii")
                    lines.append(f"Proxy-Authorization: Basic {token}")
                req = ("\r\n".join(lines) + "\r\n\r\n").encode("ascii")
                writer.write(req)
                await writer.drain()

                headerBlock = await asyncio.wait_for(
                    reader.readuntil(b"\r\n\r\n"),
                    timeout=HANDSHAKE_TIMEOUT_SECONDS,
                )
                statusLine = headerBlock.split(b"\r\n", 1)[0].decode("latin-1", errors="ignore")
                parts = statusLine.split(" ", 2)
                if len(parts) < 2 or not parts[0].upper().startswith("HTTP/") or int(parts[1]) != 200:
                    raise OSError(f"Upstream HTTP proxy rejected CONNECT: {statusLine}")
                return reader, writer

            if scheme in {"socks5", "socks5h"}:
                hasAuth = parsed.username is not None or parsed.password is not None
                if hasAuth:
                    writer.write(bytes([SOCKS_VERSION, 0x02, AUTH_NONE, AUTH_USERPASS]))
                else:
                    writer.write(bytes([SOCKS_VERSION, 0x01, AUTH_NONE]))
                await writer.drain()

                ver, method = await asyncio.wait_for(
                    reader.readexactly(2),
                    timeout=HANDSHAKE_TIMEOUT_SECONDS,
                )
                if ver != SOCKS_VERSION:
                    raise OSError(f"Invalid upstream SOCKS5 version: {ver}")
                if method == AUTH_USERPASS:
                    userBytes = unquote(parsed.username or "").encode("utf-8")[:255]
                    passBytes = unquote(parsed.password or "").encode("utf-8")[:255]
                    writer.write(
                        bytes([AUTH_USERPASS_VERSION, len(userBytes)])
                        + userBytes
                        + bytes([len(passBytes)])
                        + passBytes
                    )
                    await writer.drain()
                    _, authStatus = await asyncio.wait_for(
                        reader.readexactly(2),
                        timeout=HANDSHAKE_TIMEOUT_SECONDS,
                    )
                    if authStatus != 0x00:
                        raise OSError("Upstream SOCKS5 authentication failed")
                elif method != AUTH_NONE:
                    raise OSError(f"Unsupported upstream SOCKS5 auth method: {method}")

                if atyp == ATYP_IPV4:
                    addrPayload = bytes([ATYP_IPV4]) + socket.inet_pton(socket.AF_INET, host)
                elif atyp == ATYP_IPV6:
                    addrPayload = bytes([ATYP_IPV6]) + socket.inet_pton(socket.AF_INET6, host)
                else:
                    hostBytes = host.encode("utf-8")
                    addrPayload = bytes([ATYP_DOMAIN, len(hostBytes)]) + hostBytes

                writer.write(
                    bytes([SOCKS_VERSION, CMD_CONNECT, 0x00])
                    + addrPayload
                    + struct.pack("!H", port)
                )
                await writer.drain()

                repHeader = await asyncio.wait_for(
                    reader.readexactly(4),
                    timeout=CONNECT_TIMEOUT_SECONDS,
                )
                if repHeader[0] != SOCKS_VERSION or repHeader[1] != REP_SUCCEEDED:
                    raise OSError(f"Upstream SOCKS5 CONNECT failed: rep={repHeader[1]}")
                repAtyp = repHeader[3]
                if repAtyp == ATYP_IPV4:
                    await reader.readexactly(4 + 2)
                elif repAtyp == ATYP_IPV6:
                    await reader.readexactly(16 + 2)
                elif repAtyp == ATYP_DOMAIN:
                    domLen = (await reader.readexactly(1))[0]
                    await reader.readexactly(domLen + 2)
                else:
                    raise OSError(f"Unsupported upstream SOCKS5 reply atyp: {repAtyp}")
                return reader, writer

            return None, None
        except (OSError, ValueError, asyncio.IncompleteReadError, asyncio.TimeoutError, asyncio.LimitOverrunError) as exc:
            logger.debug("MultiWan 上游代理回退失败 ({} -> {}:{}): {}", proxyUrl, host, port, repr(exc))
            if writer is not None:
                with contextlib.suppress(OSError, RuntimeError):
                    writer.close()
                with contextlib.suppress(OSError, RuntimeError, asyncio.CancelledError):
                    await writer.wait_closed()
            return None, None

    async def _resolveTargets(
        self,
        loop: asyncio.AbstractEventLoop,
        host: str,
        port: int,
        atyp: int,
        channel: ChannelSpec | None,
    ) -> list[tuple[int, tuple]]:
        if atyp == ATYP_IPV4:
            return [(socket.AF_INET, (host, port))]
        if atyp == ATYP_IPV6:
            return [(socket.AF_INET6, (host, port, 0, 0))]

        infos: list[Any] = []
        try:
            infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError:
            infos = []

        ordered: list[tuple[int, tuple]] = []
        ipv4Items: list[tuple[int, tuple]] = []
        ipv6Items: list[tuple[int, tuple]] = []

        for family, _, _, _, sockaddr in infos:
            ipStr = str(sockaddr[0]) if sockaddr else ""
            if isSinkholeIp(ipStr):
                continue
            if family == socket.AF_INET:
                ipv4Items.append((family, sockaddr))
            elif family == socket.AF_INET6:
                ipv6Items.append((family, sockaddr))

        if not ipv4Items and not ipv6Items:
            mcdnIp = decodeMcdnIpv4Fallback(host)
            if mcdnIp is not None:
                logger.info(
                    "MultiWan 本地 DNS 未解析到 {}，使用 MCDN IP 回退: {}:{}",
                    host,
                    mcdnIp,
                    port,
                )
                ipv4Items.append((socket.AF_INET, (mcdnIp, port)))

        if channel is not None and channel.kind == "local_nic":
            hasV4 = channel.nicIfIndex > 0 or (bool(channel.localIp) and ":" not in channel.localIp)
            hasV6 = channel.nicIpv6IfIndex > 0 or (bool(channel.localIp) and ":" in channel.localIp)
            if hasV4 and not hasV6:
                return ipv4Items or ipv6Items
            if hasV6 and not hasV4:
                return ipv6Items or ipv4Items

        ordered.extend(ipv4Items)
        ordered.extend(ipv6Items)
        return ordered
