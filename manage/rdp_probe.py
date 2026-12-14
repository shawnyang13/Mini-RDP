"""Identify RDP and SSH listeners without credentials or starting a session."""
import socket


def ssh_banner(host, port, timeout=3):
    """The server's SSH identification line, or "" when nothing SSH answers (e.g. a tunnel
    whose far-end sshd is down accepts the TCP connection and closes it at once)."""
    try:
        port = int(port)
        if not host or not 1 <= port <= 65535:
            return ""
        with socket.create_connection((host, port), timeout=timeout) as connection:
            connection.settimeout(timeout)
            data = bytearray()
            while b"\n" not in data and len(data) < 512:
                part = connection.recv(256)
                if not part:
                    break
                data.extend(part)
            line = bytes(data).split(b"\n", 1)[0].strip().decode("ascii", errors="replace")
            if not line.startswith("SSH-"):
                return ""
            # Identify ourselves so the server logs a clean close instead of a protocol error.
            try:
                connection.sendall(b"SSH-2.0-WFH-probe\r\n")
            except OSError:
                pass
            return line
    except (OSError, TypeError, ValueError, OverflowError):
        return ""


REQUEST = bytes.fromhex('030000130ee000000000000100080003000000')


def rdp_available(host, port, timeout=2):
    try:
        port = int(port)
        if not host or not 1 <= port <= 65535:
            return False
        with socket.create_connection((host, port), timeout=timeout) as connection:
            connection.settimeout(timeout)
            connection.sendall(REQUEST)
            def read(size):
                data = bytearray()
                while len(data) < size:
                    part = connection.recv(size - len(data))
                    if not part:
                        raise ConnectionError('No RDP response')
                    data.extend(part)
                return bytes(data)
            header = read(4)
            if header[:2] != b'\x03\x00':
                return False
            length = int.from_bytes(header[2:4], 'big')
            if length not in (11, 19):
                return False
            payload = read(length - 4)
            # X.224 Connection Confirm; negotiation failure also proves an RDP server exists.
            if payload[0] != length - 5 or payload[1] != 0xd0:
                return False
            return length == 11 or (payload[7] in (2, 3) and payload[9:11] == b'\x08\x00')
    except (OSError, TypeError, ValueError, OverflowError):
        return False
