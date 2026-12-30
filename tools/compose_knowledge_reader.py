"""Relay GET requests to the Hindsight API on loopback inside a Compose container."""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
import shutil
import subprocess


# The private API has no published port on an internal Docker network. Keep the
# chosen container's bearer credential on stdin and forward the response bytes.
CONTAINER_READER = """\
import http.client
import json
import shutil
import sys

path, authorization = json.load(sys.stdin)
headers = {"Authorization": authorization} if authorization else {}
connection = http.client.HTTPConnection("127.0.0.1", 8888, timeout=60)
connection.request("GET", path, headers=headers)
response = connection.getresponse()
print(json.dumps([
    response.status, response.getheader("Content-Type"), response.getheader("Content-Length"),
]), flush=True)
shutil.copyfileobj(response, sys.stdout.buffer)
"""


class Reader(BaseHTTPRequestHandler):
    command_prefix: tuple[str, ...] = ()

    def log_message(self, *_args):
        # Paths may contain private source IDs.
        pass

    def do_GET(self):
        if not self.path.startswith("/") or self.path.startswith("//"):
            self.send_error(400)
            return
        with subprocess.Popen(
            self.command_prefix, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        ) as child:
            assert child.stdin is not None and child.stdout is not None
            try:
                request = [self.path, self.headers.get("Authorization")]
                child.stdin.write(json.dumps(request).encode())
                child.stdin.close()
                status, content_type, content_length = json.loads(child.stdout.readline())
            except (BrokenPipeError, ValueError):
                self.send_error(502, "Hindsight read failed")
                return

            self.send_response(status)
            if content_type:
                self.send_header("Content-Type", content_type)
            if content_length:
                self.send_header("Content-Length", content_length)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                shutil.copyfileobj(child.stdout, self.wfile)
            except (BrokenPipeError, ConnectionResetError):
                child.terminate()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("container", help="ID of the verified disposable Hindsight container")
    parser.add_argument("--context", help="Docker context used by Compose")
    parser.add_argument("--port", type=int, default=18888)
    args = parser.parse_args()
    if not re.fullmatch(r"[a-f0-9]{12,64}", args.container):
        parser.error("pass the container ID from docker compose ps -q hindsight")
    if not 1 <= args.port <= 65535:
        parser.error("choose an unused port between 1 and 65535")

    docker = ["docker", "--context", args.context] if args.context else ["docker"]
    Reader.command_prefix = (
        *docker, "exec", "-i", args.container, "python3", "-c", CONTAINER_READER,
    )
    with ThreadingHTTPServer(("127.0.0.1", args.port), Reader) as server:
        print(f"Hindsight reader listening at http://127.0.0.1:{args.port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
