"""Expose two fixed services from the isolated network on loopback ports."""

import os
import select
import socket
import socketserver
import sys
import threading
from pathlib import Path
from typing import cast


class Relay(socketserver.BaseRequestHandler):
    def handle(self):
        target = cast("Server | UnixServer", self.server).target
        upstream = (
            socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            if isinstance(target, str)
            else socket.socket()
        )
        upstream.settimeout(30)
        with upstream:
            upstream.connect(target)
            while True:
                ready, _, _ = select.select([self.request, upstream], [], [], 120)
                if not ready:
                    return
                for source in ready:
                    data = source.recv(65536)
                    if not data:
                        return
                    (upstream if source is self.request else self.request).sendall(data)


class Server(socketserver.ThreadingTCPServer):
    target: str | tuple[str, int]
    allow_reuse_address = True
    daemon_threads = True


class UnixServer(socketserver.ThreadingUnixStreamServer):
    target: str | tuple[str, int]
    daemon_threads = True


for name, port, destination in [
    ("web", 3000, ("langfuse-web", 3000)),
    ("minio", 9090, ("minio", 9000)),
]:
    path = f"/sockets/{name}.sock"
    if sys.argv[1] == "backend":
        Path(path).unlink(missing_ok=True)
        server = UnixServer(path, Relay)
        server.target = destination
    else:
        server = Server((os.environ.get("TARA_RELAY_BIND", "127.0.0.1"), port), Relay)
        server.target = path
    threading.Thread(target=server.serve_forever, daemon=True).start()
threading.Event().wait()
