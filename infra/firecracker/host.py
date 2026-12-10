"""Run Firecracker with a narrow vsock HTTP relay and no network device."""

import http.client
from contextlib import closing
import http.server
import json
import os
import select
import socket
import socketserver
import subprocess
import sys
import threading
from pathlib import Path
from urllib.parse import urlsplit


class Proxy(http.server.BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass

    def do_CONNECT(self):
        if self.path != "openrouter.ai:443":
            self.send_error(403)
            return
        with socket.create_connection(("openrouter.ai", 443), timeout=60) as upstream:
            self.send_response(200, "Connection established")
            self.end_headers()
            while True:
                ready, _, _ = select.select([self.connection, upstream], [], [], 90)
                if not ready:
                    return
                for source in ready:
                    chunk = source.recv(65536)
                    if not chunk:
                        return
                    (upstream if source is self.connection else self.connection).sendall(chunk)

    def forward(self):
        target = urlsplit(self.path)
        if target.scheme != "http" or target.netloc != "localhost:3000":
            self.send_error(403)
            return
        body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        with closing(http.client.HTTPConnection("127.0.0.1", 3000, timeout=30)) as upstream:
            headers = {
                k: v
                for k, v in self.headers.items()
                if k.lower() not in ("connection", "proxy-connection")
            }
            upstream.request(
                self.command,
                target.path + ("?" + target.query if target.query else ""),
                body,
                headers,
            )
            response = upstream.getresponse()
            data = response.read()
            self.send_response(response.status)
            for key, value in response.getheaders():
                if key.lower() not in ("connection", "transfer-encoding", "content-length"):
                    self.send_header(key, value)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    do_GET = forward
    do_POST = forward


class UnixServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True


def main():
    config = json.load(sys.stdin)
    work = Path("/work")
    proxy = UnixServer(str(work / "vsock_8000"), Proxy)
    threading.Thread(target=proxy.serve_forever, daemon=True).start()
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(work / "vsock_9000"))
    listener.listen(1)
    listener.settimeout(180)
    vm_config = {
        "boot-source": {
            "kernel_image_path": "/assets/vmlinux.bin",
            "boot_args": "console=ttyS0 reboot=k panic=1 pci=off root=/dev/vda rw init=/init random.trust_cpu=on",
        },
        "drives": [
            {
                "drive_id": "rootfs",
                "path_on_host": "/work/rootfs.ext4",
                "is_root_device": True,
                "is_read_only": False,
            }
        ],
        "machine-config": {"vcpu_count": 2, "mem_size_mib": 1024},
        "vsock": {"guest_cid": 3, "uds_path": "/work/vsock"},
    }
    (work / "vm.json").write_text(json.dumps(vm_config))
    with (work / "boot.log").open("wb") as boot:
        vm = subprocess.Popen(
            ["/assets/firecracker", "--no-api", "--config-file", "/work/vm.json"],
            stdout=boot,
            stderr=subprocess.STDOUT,
        )
        try:
            connection, _ = listener.accept()
            with connection:
                connection.settimeout(180)
                connection.sendall((json.dumps(config) + "\n").encode())
                result = json.loads(connection.makefile("rb").readline())
            result["execution"] = "firecracker"
            result["guest_network_device"] = False
            (work / "result.json").write_text(json.dumps(result, indent=2) + "\n")
            print(json.dumps({"passed": result["passed"], "execution": "firecracker"}))
            if not result["passed"]:
                raise SystemExit(1)
        finally:
            vm.terminate()
            try:
                vm.wait(timeout=10)
            except subprocess.TimeoutExpired:
                vm.kill()
                vm.wait()
            listener.close()
            proxy.shutdown()
    os.chmod(work / "result.json", 0o644)


if __name__ == "__main__":
    main()
