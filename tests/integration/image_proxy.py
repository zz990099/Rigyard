"""Check that one Rigyard image layer uses a local HTTP proxy on Linux Docker."""

import os
import subprocess
import sys
from contextlib import closing
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from uuid import uuid4

import yaml


def verify_layer_proxy(project: Path, rigyard: str) -> None:
    docker_config = project / "docker-config"
    docker_config.mkdir()
    environment = {**os.environ, "DOCKER_CONFIG": str(docker_config)}
    gateway = subprocess.check_output(
        [
            "docker",
            "network",
            "inspect",
            "bridge",
            "--format",
            "{{(index .IPAM.Config 0).Gateway}}",
        ],
        env=environment,
        text=True,
    ).strip()
    origin_requests: list[str] = []
    proxy_requests: list[str] = []

    class RequestHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.server is origin:
                origin_requests.append(self.path)
                status, body = 200, b"probe"
            elif self.path.startswith(f"{origin_url}/"):
                path = self.path.removeprefix(origin_url)
                proxy_requests.append(path)
                with closing(HTTPConnection(gateway, origin.server_port, timeout=5)) as connection:
                    connection.request("GET", path)
                    response = connection.getresponse()
                    status, body = response.status, response.read()
            else:
                self.send_error(400, "Expected an absolute URL for the test origin")
                return
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with (
        ThreadingHTTPServer((gateway, 0), RequestHandler) as origin,
        ThreadingHTTPServer(("127.0.0.1", 0), RequestHandler) as proxy,
    ):
        origin_url = f"http://{gateway}:{origin.server_port}"
        layers = []
        probe_id = uuid4().hex
        label = f"rigyard.proxy-probe={probe_id}"
        paths = [f"/{probe_id}/layer{index}" for index in range(5)]
        for index, path in enumerate(paths):
            name = f"layer{index}"
            fragment = f"{name}.Dockerfile"
            label_instruction = f"LABEL {label}\n" if index == 0 else ""
            (project / fragment).write_text(
                f"{label_instruction}RUN wget -qO- {origin_url}{path}\n"
            )
            layers.append({"name": name, "dockerfile": fragment})
        image = {
            "base": "alpine:3.20",
            "tag": f"rigyard/ci-layer-proxy:{probe_id}",
            "layers": layers,
            "build_proxy": {
                "only_layers": ["layer4"],
                "network": "host",
                "build_args": {"http_proxy": f"http://127.0.0.1:{proxy.server_port}"},
            },
        }
        (project / "rigyard.yaml").write_text(
            "version: 3\nmetadata: {name: layer-proxy-smoke}\nsources: {images: images.yaml}\n"
        )
        (project / "images.yaml").write_text(yaml.safe_dump({"probe": image}))
        for server in (origin, proxy):
            Thread(target=server.serve_forever, daemon=True).start()
        try:
            subprocess.run(
                [rigyard, "image", "build", "probe", "--non-interactive"],
                cwd=project,
                env=environment,
                check=True,
            )
            assert origin_requests == paths, origin_requests
            assert proxy_requests == paths[-1:], proxy_requests
        finally:
            for server in (origin, proxy):
                server.shutdown()
            tags = subprocess.check_output(
                [
                    "docker",
                    "image",
                    "ls",
                    "--filter",
                    f"label={label}",
                    "--format",
                    "{{.Repository}}:{{.Tag}}",
                ],
                env=environment,
                text=True,
            ).splitlines()
            if tags:
                subprocess.run(["docker", "image", "rm", *tags], env=environment, check=True)


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        verify_layer_proxy(Path(directory), sys.argv[1])
    print("Docker built four layers directly and one through the host proxy.")
