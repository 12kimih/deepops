"""cluster_tools.unix_http: one time for the whole call and a limit on the answer, whatever
the program at the socket does. Each answer here is played on a real unix socket."""

import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles/cluster_tools_lib/files"))
from cluster_tools import unix_http  # noqa: E402

HEAD = b"HTTP/1.1 200 OK\r\n"


class Call(unittest.TestCase):
    def play(self, *parts, pause=0.0, ask=unix_http.call, timeout=None):
        """Ask a socket that answers with PARTS, PAUSE seconds before each."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = f"{tmp.name}/s"
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(server.close)
        server.bind(path)
        server.listen(1)

        def answer():
            with server.accept()[0] as conn:
                conn.recv(4096)
                try:
                    for part in parts:
                        time.sleep(pause)
                        conn.sendall(part)
                except OSError:  # the caller has gone
                    pass

        thread = threading.Thread(target=answer, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 10)
        # A child has its start in its time: more of it on a busy host.
        return ask(path, "GET", "/x", timeout or (0.5 if ask is unix_http.call else 10))

    def test_an_answer_with_a_length_or_until_the_close(self):
        self.assertEqual(self.play(HEAD + b"Content-Length: 2\r\n\r\nok"), (200, b"ok"))
        self.assertEqual(self.play(HEAD + b"Connection: close\r\n\r\nok"), (200, b"ok"))

    def test_a_byte_now_and_then_does_not_hold_the_caller(self):
        for head in (b"Content-Length: 99\r\n\r\n", b"Connection: close\r\n\r\n", b"X: "):
            with self.subTest(head=head):
                began = time.monotonic()
                with self.assertRaises(TimeoutError):
                    self.play(HEAD + head, *[b"x"] * 40, pause=0.1)
                self.assertLess(time.monotonic() - began, 2)

    def test_an_answer_without_end_is_refused(self):
        with (
            mock.patch.object(unix_http, "MOST", 1 << 20),
            self.assertRaisesRegex(OSError, "more than 1 MiB"),
        ):
            self.play(HEAD + b"Connection: close\r\n\r\n", *[b"x" * 65536] * 40)

    def test_an_answer_cut_short_is_none(self):
        for body in (b"Content-Length: 5\r\n\r\nok", b"Transfer-Encoding: chunked\r\n\r\n5\r\nok"):
            with self.subTest(body=body), self.assertRaisesRegex(OSError, "IncompleteRead"):
                self.play(HEAD + body)

    def test_a_silent_daemon_ends_in_one_way(self):
        for _ in range(5):
            with self.assertRaisesRegex(TimeoutError, "no whole answer within 0.5 s"):
                self.play(b"", b"", pause=0.4)

    def test_a_child_gives_the_same_answer_or_none(self):
        body = bytes(range(256))
        head = HEAD + b"Content-Length: 256\r\n\r\n"
        self.assertEqual(self.play(head + body, ask=unix_http.ask), (200, body))
        with self.assertRaises(OSError):
            self.play(b"hello\n", ask=unix_http.ask)
        with self.assertRaises(OSError):
            unix_http.ask("/nonexistent/s", "GET", "/", 5)
        with self.assertRaisesRegex(TimeoutError, "no whole answer within 0.5 s"):
            self.play(b"", pause=3, ask=unix_http.ask, timeout=0.5)

    def test_no_http_and_no_socket_are_oserrors(self):
        with self.assertRaises(OSError):
            self.play(b"hello\n")
        with self.assertRaises(FileNotFoundError):
            unix_http.call("/nonexistent/s", "GET", "/", 0.5)


if __name__ == "__main__":
    unittest.main()
