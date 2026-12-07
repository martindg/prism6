#!/usr/bin/env python3

import asyncio
import ipaddress
import random
import socket
import struct
import logging

LISTENERS = [
    ("127.0.0.1", 1080, socket.AF_INET),
    ("::1", 1080, socket.AF_INET6),
]

SOCKS_VERSION = 5
SOCKS_CONNECT = 1
SOCKS_ATYP_IPV4 = 1
SOCKS_ATYP_DOMAIN = 3
SOCKS_ATYP_IPV6 = 4

REP_SUCCEEDED = 0x00
REP_GENERAL_FAILURE = 0x01
REP_CONNECTION_NOT_ALLOWED = 0x02
REP_NETWORK_UNREACHABLE = 0x03
REP_HOST_UNREACHABLE = 0x04
REP_CONNECTION_REFUSED = 0x05
REP_COMMAND_NOT_SUPPORTED = 0x07
REP_ADDRESS_TYPE_NOT_SUPPORTED = 0x08

CONNECT_TIMEOUT = 10
HANDSHAKE_TIMEOUT = 30

# Linux interface address flags
IFA_F_TEMPORARY = 0x01
IFA_F_DADFAILED = 0x08
IFA_F_DEPRECATED = 0x20
IFA_F_TENTATIVE = 0x40

EXCLUDED_FLAGS = (
    IFA_F_TEMPORARY |
    IFA_F_DADFAILED |
    IFA_F_DEPRECATED |
    IFA_F_TENTATIVE
)

SHELL_FUNCTION_STR = """
ipv6_host() {
	NET="${1}"
	HOST="$(od -An -N8 -tx2 /dev/urandom | sed -s 's: :\::g')"
	echo "${NET}${HOST}"
}
"""

def discover_ipv6_addresses(proc_path="/proc/net/if_inet6"):
    """Discover usable global IPv6 addresses on this Linux host."""
    addresses = []

    try:
        with open(proc_path, encoding="ascii") as f:
            for line in f:
                fields = line.split()

                if len(fields) != 6:
                    continue

                raw_address, _, _, _, raw_flags, _ = fields

                try:
                    address = ipaddress.IPv6Address(bytes.fromhex(raw_address))
                    flags = int(raw_flags, 16)
                except (ValueError, ipaddress.AddressValueError):
                    continue

                if flags & EXCLUDED_FLAGS:
                    continue

                if not address.is_global:
                    continue

                addresses.append(str(address))
    except (OSError, UnicodeDecodeError):
        return []

    return sorted(set(addresses))


async def read_exact(reader, n):
    return await reader.readexactly(n)


async def pipe(reader, writer):
    try:
        while True:
            data = await reader.read(65536)

            if not data:
                break

            writer.write(data)
            await writer.drain()

    except (ConnectionError, asyncio.CancelledError):
        pass

    finally:
        try:
            if writer.can_write_eof():
                writer.write_eof()
        except (OSError, AttributeError):
            pass


async def send_reply(writer, rep, address="::", port=0):
    """Send a SOCKS5 reply. IPv6 reply addresses are packed in network form."""
    if ":" in address:
        packed = socket.inet_pton(socket.AF_INET6, address)
        atyp = SOCKS_ATYP_IPV6
    else:
        packed = socket.inet_pton(socket.AF_INET, address)
        atyp = SOCKS_ATYP_IPV4

    writer.write(
        struct.pack("!BBBB", SOCKS_VERSION, rep, 0, atyp)
        + packed
        + struct.pack("!H", port)
    )
    await writer.drain()


async def close_writer(writer):
    if writer.is_closing():
        return

    writer.close()
    try:
        await writer.wait_closed()
    except (ConnectionError, OSError):
        pass


async def handle_client(reader, writer):
    remote_writer = None
    tasks = []
    reply_sent = False
    peer = writer.get_extra_info("peername")
    peer_text = f"{peer}" if peer else "unknown"
    logger = logging.getLogger(__name__)

    try:
        # SOCKS5 greeting
        greeting = await asyncio.wait_for(
            read_exact(reader, 2),
            timeout=HANDSHAKE_TIMEOUT,
        )
        ver, nmethods = struct.unpack("!BB", greeting)
        methods = await asyncio.wait_for(
            read_exact(reader, nmethods),
            timeout=HANDSHAKE_TIMEOUT,
        )

        if ver != 5 or 0 not in methods:
            writer.write(b"\x05\xff")
            await writer.drain()
            reply_sent = True
            return

        writer.write(b"\x05\x00")
        await writer.drain()

        # SOCKS5 request
        header = await asyncio.wait_for(
            read_exact(reader, 4),
            timeout=HANDSHAKE_TIMEOUT,
        )
        ver, cmd, _, atyp = struct.unpack("!BBBB", header)

        if ver != SOCKS_VERSION:
            await send_reply(writer, REP_GENERAL_FAILURE)
            reply_sent = True
            return

        if cmd != SOCKS_CONNECT:
            await send_reply(writer, REP_COMMAND_NOT_SUPPORTED)
            reply_sent = True
            return

        if atyp == SOCKS_ATYP_IPV4:
            host = socket.inet_ntop(
                socket.AF_INET,
                await asyncio.wait_for(
                    read_exact(reader, 4),
                    timeout=HANDSHAKE_TIMEOUT,
                )
            )

        elif atyp == SOCKS_ATYP_DOMAIN:
            length = (
                await asyncio.wait_for(
                    read_exact(reader, 1),
                    timeout=HANDSHAKE_TIMEOUT,
                )
            )[0]
            if length == 0:
                await send_reply(writer, REP_GENERAL_FAILURE)
                reply_sent = True
                return
            raw_host = await asyncio.wait_for(
                read_exact(reader, length),
                timeout=HANDSHAKE_TIMEOUT,
            )
            try:
                host = raw_host.decode("idna")
            except UnicodeError:
                await send_reply(writer, REP_GENERAL_FAILURE)
                reply_sent = True
                return

        elif atyp == SOCKS_ATYP_IPV6:
            host = socket.inet_ntop(
                socket.AF_INET6,
                await asyncio.wait_for(
                    read_exact(reader, 16),
                    timeout=HANDSHAKE_TIMEOUT,
                )
            )

        else:
            await send_reply(writer, REP_ADDRESS_TYPE_NOT_SUPPORTED)
            reply_sent = True
            return

        port = struct.unpack(
            "!H",
            await asyncio.wait_for(
                read_exact(reader, 2),
                timeout=HANDSHAKE_TIMEOUT,
            )
        )[0]

        # Discover addresses and choose one randomly
        sources = discover_ipv6_addresses()

        if not sources:
            await send_reply(writer, REP_GENERAL_FAILURE)
            reply_sent = True
            logger.error("No usable global IPv6 addresses found")
            return

        source = random.choice(sources)

        loop = asyncio.get_running_loop()

        # Resolve destination
        infos = await loop.getaddrinfo(
            host,
            port,
            family=socket.AF_INET6,
            type=socket.SOCK_STREAM
        )

        if not infos:
            await send_reply(writer, REP_HOST_UNREACHABLE)
            reply_sent = True
            return

        random.shuffle(infos)

        remote_reader = None

        for family, socktype, proto, _, sockaddr in infos:
            sock = socket.socket(family, socktype, proto)
            sock.setblocking(False)

            try:
                # Bind selected source IPv6 address
                sock.bind((source, 0, 0, 0))

                await asyncio.wait_for(
                    loop.sock_connect(sock, sockaddr),
                    timeout=CONNECT_TIMEOUT,
                )

                remote_reader, remote_writer = (
                    await asyncio.open_connection(sock=sock)
                )

                break

            except (OSError, asyncio.TimeoutError):
                sock.close()

        if remote_writer is None:
            await send_reply(writer, REP_HOST_UNREACHABLE)
            reply_sent = True
            return

        logger.info("%s: %s:%d -> %s", peer_text, host, port, source)

        # SOCKS5 success response
        await send_reply(writer, REP_SUCCEEDED, address=source)
        reply_sent = True

        # Bidirectional forwarding
        tasks = [
            asyncio.create_task(pipe(reader, remote_writer)),
            asyncio.create_task(pipe(remote_reader, writer)),
        ]

        done, pending = await asyncio.wait(
            tasks,
            return_when=asyncio.FIRST_COMPLETED
        )

        for task in pending:
            task.cancel()

        await asyncio.gather(*tasks, return_exceptions=True)

    except (
        asyncio.IncompleteReadError,
        ConnectionError,
        OSError,
        ValueError,
        asyncio.TimeoutError,
    ) as exc:
        logging.getLogger(__name__).warning(
            "Connection error for %s: %s",
            peer_text,
            exc,
        )
        if not reply_sent and not writer.is_closing():
            try:
                await send_reply(writer, REP_GENERAL_FAILURE)
            except (ConnectionError, OSError):
                pass

    finally:
        for task in tasks:
            if not task.done():
                task.cancel()

        if remote_writer:
            remote_writer.close()
            try:
                await remote_writer.wait_closed()
            except (ConnectionError, OSError):
                pass

        await close_writer(writer)


async def main():
    addresses = discover_ipv6_addresses()

    if not addresses:
        raise RuntimeError("No usable global IPv6 addresses found")

    logger = logging.getLogger(__name__)
    logger.info("Discovered IPv6 source addresses:")

    for address in addresses:
        logger.info("  %s", address)

    logger.info(f"Shell function for IPv6 host generation:{SHELL_FUNCTION_STR}\n")
    logger.info("Test prism6:\n\tcurl -6 -x socks5://[::1]:1080 ifconfig.io\n")


    servers = []

    try:
        for address, port, family in LISTENERS:
            server = await asyncio.start_server(
                handle_client,
                address,
                port,
                family=family,
            )

            servers.append(server)
            logger.info("Listening on %s:%d", address, port)

        await asyncio.gather(
            *(server.serve_forever() for server in servers)
        )

    finally:
        for server in servers:
            server.close()

        await asyncio.gather(
            *(server.wait_closed() for server in servers),
            return_exceptions=True,
        )


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logging.getLogger(__name__).info("Shutting down")

