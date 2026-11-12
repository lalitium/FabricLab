import json
import os
import socket
import socketserver
import struct
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Thread
from time import monotonic_ns, sleep

TCP_PORT = 5101
UDP_PORT = 5102
BLOCK = bytes(65536)
MAX_BYTES = 128 * 1024 * 1024
PIDFILE = Path("/run/fabric-workload.pid")


def wait_until(when):
    sleep(max(0, (when - monotonic_ns()) / 1e9))


def read_exact(sock, length):
    data = bytearray()
    while len(data) < length:
        block = sock.recv(length - len(data))
        if not block:
            raise OSError("Unexpected EOF")
        data.extend(block)
    return data


class TCPHandler(socketserver.BaseRequestHandler):
    def handle(self):
        sock = self.request
        sock.settimeout(20)
        try:
            (length,) = struct.unpack("!Q", read_exact(sock, 8))
            if not 0 < length <= MAX_BYTES:
                return
            remaining = length
            while remaining:
                data = sock.recv(min(remaining, len(BLOCK)))
                if not data:
                    return
                remaining -= len(data)
            sock.sendall(b"K")
        except OSError:
            return


class UDPHandler(socketserver.BaseRequestHandler):
    def handle(self):
        data, sock = self.request
        if len(data) == 8:
            sock.sendto(data, self.client_address)


class TCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 128


def serve(address, tcp_port, udp_port):
    with (
        TCPServer((address, tcp_port), TCPHandler) as tcp,
        socketserver.UDPServer((address, udp_port), UDPHandler) as udp,
    ):
        PIDFILE.write_text(str(os.getpid()))
        Thread(target=udp.serve_forever, daemon=True).start()
        tcp.serve_forever()


def tcp_flow(address, start, spec):
    wait_until(start + spec["offset_ns"])
    began = monotonic_ns()
    delivered = 0
    error = None
    try:
        with socket.socket() as sock:
            sock.settimeout(15)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.bind((address, spec["source_port"]))
            sock.connect((spec["address"], spec.get("port", TCP_PORT)))
            remaining = spec["size"]
            sock.sendall(struct.pack("!Q", remaining))
            while remaining:
                chunk = min(remaining, len(BLOCK))
                sock.sendall(BLOCK[:chunk])
                remaining -= chunk
            if read_exact(sock, 1) != b"K":
                raise OSError("Invalid acknowledgement")
            delivered = spec["size"]
    except OSError as exc:
        error = str(exc)
    return {
        **spec,
        "start_ns": began,
        "end_ns": monotonic_ns(),
        "delivered": delivered,
        "error": error,
    }


def run_flows(job):
    with ThreadPoolExecutor(
        max_workers=min(64, max(1, len(job["flows"])))
    ) as pool:
        futures = [
            pool.submit(tcp_flow, job["address"], job["start_ns"], flow)
            for flow in job["flows"]
        ]
        return [future.result() for future in futures]
