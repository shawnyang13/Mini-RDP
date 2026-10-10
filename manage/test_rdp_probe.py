import socket
import threading
import unittest

from rdp_probe import REQUEST, rdp_available


class RdpProbeTests(unittest.TestCase):
    def probe(self, reply):
        received = []
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen(1)
            listener.settimeout(2)
            port = listener.getsockname()[1]
            def server():
                with listener.accept()[0] as connection:
                    connection.settimeout(2)
                    received.append(connection.recv(1024))
                    if reply:
                        connection.sendall(reply[:2])
                        connection.sendall(reply[2:])
            thread = threading.Thread(target=server)
            thread.start()
            result = rdp_available('127.0.0.1', port, timeout=1)
            thread.join(2)
            self.assertFalse(thread.is_alive())
        self.assertEqual(received, [REQUEST])
        return result

    def test_real_rdp_responses_require_no_login(self):
        for reply in ('0300000b06d00000123400', '030000130ed000001234000200080002000000',
                      '030000130ed000001234000300080005000000'):
            with self.subTest(reply=reply):
                self.assertTrue(self.probe(bytes.fromhex(reply)))

    def test_tcp_acceptance_without_rdp_is_rejected(self):
        for reply in (b'', b'HTTP/1.1 200 OK\r\n', bytes.fromhex('030000130ed0'),
                      bytes.fromhex('030000130ee000001234000200080002000000')):
            with self.subTest(reply=reply):
                self.assertFalse(self.probe(reply))

    def test_missing_or_invalid_endpoint_is_rejected(self):
        for host, port in (('', 3389), ('127.0.0.1', None), ('127.0.0.1', 0), ('127.0.0.1', 65536)):
            self.assertFalse(rdp_available(host, port))


if __name__ == '__main__':
    unittest.main()
