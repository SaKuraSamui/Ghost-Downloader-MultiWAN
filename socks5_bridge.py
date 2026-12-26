from __future__ import annotations

import asyncio
import contextlib
import socket
import struct

from .models import ChannelSpec
from .nic_windows import createBoundSocket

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
        return self._port

    async def stop(self) -> None:
        server = self._server
        self._server = None
        self._port = 0

        if server is not None:
            server.close()
            with contextlib.suppress(OSError, asyncio.CancelledError):
                await server.wait_closed()

        tasks = list(self._clientTasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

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
                reader, writer = await asyncio.open_connection(sock=sock)
                return reader, writer, leasedPort
            except (OSError, ValueError, asyncio.TimeoutError):
                if sock is not None:
                    with contextlib.suppress(OSError):
                        sock.close()
                if leasedPort > 0:
                    self._leasedPorts.discard(leasedPort)
                continue

        return None, None, 0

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

        try:
            infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError:
            return []

        ordered: list[tuple[int, tuple]] = []
        ipv4Items: list[tuple[int, tuple]] = []
        ipv6Items: list[tuple[int, tuple]] = []

        for family, _, _, _, sockaddr in infos:
            if family == socket.AF_INET:
                ipv4Items.append((family, sockaddr))
            elif family == socket.AF_INET6:
                ipv6Items.append((family, sockaddr))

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
