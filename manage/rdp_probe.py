"""Identify an RDP listener without credentials or starting a desktop session."""
import socket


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
