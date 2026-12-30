"""Exercise the actual release controller against a disposable loopback registry."""
import json
import socket
import subprocess
import sys
import tempfile
import time
import threading
from urllib.request import ProxyHandler, build_opener
from unittest.mock import patch
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / "deploy"))
from website_release import Release, SERVICE, exclusive


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True, timeout=150).strip()


def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class ReleaseTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.name = "site-test-" + uuid.uuid4().hex[:10]
        self.addr = f"127.0.0.1:{port()}"
        # Only the engine's loopback should see this anonymous test registry.
        registry = docker("run", "-d", "--network", "host", "-e", "REGISTRY_HTTP_ADDR=" + self.addr,
                          "--tmpfs", "/var/lib/registry", "registry:2.8.3")
        self.addCleanup(docker, "rm", "-fv", registry)
        for _ in range(20):
            if subprocess.run(["docker", "exec", registry, "wget", "-qO-", f"http://{self.addr}/v2/"],
                              stdout=subprocess.DEVNULL, timeout=5).returncode == 0:
                break
            time.sleep(0.3)
        else:
            self.fail("Test registry did not become ready")
        self.repo = self.addr + "/" + self.name
        endpoint = port()
        self.site = Release(self.root, self.repo, f"http://127.0.0.1:{endpoint}", self.name, self.name, grace=5)
        self.first = self.build("legacy")
        self.good = self.build("second", "a" * 40)
        self.bad = self.build("broken", "b" * 40, broken=True)
        # The host has no source checkout or Dockerfile. Use an unrelated sibling as a sentinel.
        spec = {"services": {
            SERVICE: {"container_name": self.name, "image": self.repo + ":legacy",
                      "platform": "linux/amd64", "build": ".", "ports": [f"127.0.0.1:{endpoint}:80"]},
            "sentinel": {"image": self.repo + ":legacy", "platform": "linux/amd64"}
        }}
        if self._testMethodName == "test_rolling":
            self.setup_gateway(spec, endpoint)
        (self.root / "docker-compose.yml").write_text(json.dumps(spec))
        self.addCleanup(self.site.compose, "down", "--remove-orphans", "--timeout", "3")
        self.site.compose("up", "-d", "--no-build", "--pull", "never")

    def setup_gateway(self, spec, endpoint):
        site = self.site
        site.switch_dir.mkdir()
        (site.switch_dir / "enabled").write_text("blue-green-v1")
        spec["networks"] = {"portfolio-public": {}}
        service = spec["services"][SERVICE]
        service.pop("ports")
        service["networks"] = ["portfolio-public"]
        conf = self.root / "gateway.conf"
        conf.write_text("map $http_upgrade $connection_upgrade { default upgrade; '' close; }\n"
                        "server {listen 80; include /etc/nginx/snippets/portfolio-routes.conf;}")
        spec["services"]["gateway"] = {
            "image": "nginx:1.27-alpine", "networks": ["portfolio-public"],
            "depends_on": [SERVICE], "ports": [f"127.0.0.1:{endpoint}:80"], "volumes": [
                f"{conf}:/etc/nginx/conf.d/default.conf:ro",
                f"{ROOT}/deploy/portfolio-routes.conf:/etc/nginx/snippets/portfolio-routes.conf:ro",
                f"{site.switch_dir}:/etc/nginx/website-switch:ro"]}

    def build(self, version, revision=None, broken=False):
        ref = self.repo + ":" + version
        with tempfile.TemporaryDirectory() as build:
            files = Path(build)
            config = (ROOT / "nginx.conf").read_text()
            if broken:
                config = config.replace("location /assets/ {",
                         "location = /assets/app.js { rewrite ^ /index.html last; }\n    location /assets/ {")
            (files / "default.conf").write_text(config)
            (files / "index.html").write_text(
                f'<div id="app">{version}</div><link rel="stylesheet" href="/assets/style.css">'
                '<script type="module" src="/assets/app.js"></script>')
            (files / "app.js").write_text(f"window.version='{version}'")
            (files / "style.css").write_text("body{color:black}")
            dockerfile = ("FROM nginx:1.27-alpine\n"
                          "COPY default.conf /etc/nginx/conf.d/default.conf\n"
                          "COPY index.html /usr/share/nginx/html/\n"
                          "COPY app.js style.css /usr/share/nginx/html/assets/\n"
                          f"COPY app.js /usr/share/nginx/html/assets/page-{version:0<8}.js\n")
            if revision:
                dockerfile += f"LABEL org.opencontainers.image.revision={revision}\n"
            (files / "Dockerfile").write_text(dockerfile)
            docker("build", "-q", "--platform", "linux/amd64", "--provenance=false", "-t", ref, build)
        self.addCleanup(docker, "image", "rm", ref)
        result = docker("push", ref)
        digest = result.split("digest: ")[-1].split()[0]
        self.assertRegex(digest, "^sha256:[0-9a-f]{64}$")
        docker("pull", "--platform", "linux/amd64", self.repo + "@" + digest)
        return digest

    def test_rolling(self):
        site = self.site
        time.sleep(2)
        site.probe()
        stable = site.current()
        self.assertEqual(stable, self.first)
        site.save(site.load())
        gateway = site.compose("ps", "-q", "gateway")
        sibling = site.compose("ps", "-q", "sentinel")
        initial_id = site.compose("ps", "-q", SERVICE)
        stop = threading.Event()
        failures, responses = [], []
        http = build_opener(ProxyHandler({}))

        def traffic():
            while not stop.is_set():
                try:
                    with http.open(site.origin + "/", timeout=3) as reply:
                        html = reply.read()
                        self.assertTrue(b"legacy" in html or b"second" in html)
                        responses.append(reply.headers.get("X-Website-Slot"))
                    with http.open(site.origin + "/assets/app.js", timeout=3) as reply:
                        self.assertTrue(reply.read().startswith(b"window.version="))
                except Exception as exc:
                    failures.append(str(exc))
                stop.wait(0.05)

        worker = threading.Thread(target=traffic)
        worker.start()
        try:
            with self.assertRaisesRegex(RuntimeError, "disabled"):
                site.run("deploy", self.good, "a" * 40, stable, baseline="c" * 40)
            (site.switch_dir / "auto").write_text("c" * 40)
            with self.assertRaisesRegex(RuntimeError, "approval changed"):
                site.run("deploy", self.good, "a" * 40, stable, baseline="d" * 40)
            site.run("deploy", self.good, "a" * 40, stable, baseline="c" * 40)
            site.run("status")
            self.assertEqual(site.load()["slot"], "green")
            self.assertEqual(site.current(), self.good)
            self.assertEqual(site.compose("ps", "-q", SERVICE), initial_id)
            with http.open(site.origin + "/assets/page-legacy00.js") as reply:
                self.assertIn(b"legacy", reply.read())
            with self.assertRaisesRegex(RuntimeError, "Stale"):
                site.run("deploy", self.bad, "b" * 40, stable)
            with self.assertRaisesRegex(RuntimeError, "Previous version restored"):
                site.run("deploy", self.bad, "b" * 40, self.good)
            self.assertIn(self.bad, site.load()["blocked"])
            self.assertEqual(site.current(), self.good)
            with http.open(site.origin + "/assets/page-legacy00.js") as reply:
                self.assertIn(b"legacy", reply.read())
            site.run("rollback", apply=self.good)
            self.assertEqual(site.current(), self.first)
            probe = site.probe

            def fail_after_promotion(direct=False):
                if not direct and site.slot == "green":
                    raise RuntimeError("simulated public probe failure")
                probe(direct=direct)

            with patch.object(site, "probe", fail_after_promotion):
                with self.assertRaisesRegex(RuntimeError, "Previous version restored"):
                    site.run("deploy", self.good, "a" * 40, stable)
            self.assertEqual(site.load()["current"], stable)
            self.assertFalse((site.switch_dir / "green").exists())
            site.save(dict(site.load(), pending=self.good))
            site.mark("green", True)
            site.run("recover", apply=stable)
            self.assertFalse((site.switch_dir / "green").exists())
            self.assertIsNone(site.load()["pending"])
            site.probe()
        finally:
            stop.set()
            worker.join()
        self.assertEqual(gateway, site.compose("ps", "-q", "gateway"))
        self.assertEqual(sibling, site.compose("ps", "-q", "sentinel"))
        self.assertEqual(set(responses), {"blue", "green"})
        self.assertGreater(len(responses), 10)
        self.assertEqual(failures[:5], [])
        print(f"PASS: {len(responses)} HTML + JS pairs, no failed requests, old assets, rollback and recovery")

    def test_lifecycle(self):
        site = self.site
        sibling = site.compose("ps", "-q", "sentinel")
        self.assertTrue(sibling.strip())
        first_id = site.compose("ps", "-q", SERVICE)
        site.run("deploy", self.good, "a" * 40)
        self.assertFalse(site.override.exists())
        with exclusive(self.root), self.assertRaises(BlockingIOError):
            site.run("deploy", self.good, "a" * 40, self.first)
        with self.assertRaisesRegex(RuntimeError, "revision"):
            site.run("deploy", self.good, "b" * 40, self.first)
        with self.assertRaisesRegex(RuntimeError, "Expected sha256"):
            site.run("deploy", "latest", "a" * 40, self.first)
        with self.assertRaises(RuntimeError):
            site.run("deploy", "sha256:" + "0" * 64, "a" * 40, self.first)
        self.assertEqual(first_id, site.compose("ps", "-q", SERVICE))
        # Existing custom Compose overrides must never be silently replaced.
        site.override.write_text('{"services":{}}')
        with self.assertRaisesRegex(RuntimeError, "unmanaged override"):
            site.run("deploy", self.good, "a" * 40, self.first)
        self.assertEqual(site.override.read_text(), '{"services":{}}')
        site.override.unlink()
        site.run("deploy", self.good, "a" * 40, self.first)
        self.assertEqual(site.current(), self.good)
        self.assertEqual(site.load()["previous"], self.first)
        stable_id = site.compose("ps", "-q", SERVICE)
        site.run("deploy", self.good, "a" * 40, self.good)
        with self.assertRaisesRegex(RuntimeError, "Stale"):
            site.run("deploy", self.bad, "b" * 40, self.first)
        self.assertEqual(stable_id, site.compose("ps", "-q", SERVICE))

        with self.assertRaisesRegex(RuntimeError, "Previous version restored"):
            site.run("deploy", self.bad, "b" * 40, self.good)
        self.assertEqual(site.current(), self.good)
        site.probe()
        with self.assertRaisesRegex(RuntimeError, "previously failed"):
            site.run("deploy", self.bad, "b" * 40, self.good)
        site.run("rollback", apply=self.good)
        self.assertEqual(site.current(), self.first)
        # Simulate termination after replacement but before committing success.
        site.save(dict(site.load(), pending=self.good))
        site.switch(self.good)
        with self.assertRaisesRegex(RuntimeError, "Interrupted"):
            site.run("rollback", apply=self.good)
        site.run("recover", apply=self.first)
        self.assertEqual(site.current(), self.first)
        self.assertIsNone(site.load()["pending"])
        merged = json.loads(site.docker("compose", "-p", self.name, "config", "--format", "json"))
        self.assertEqual(merged["services"][SERVICE]["image"], site.ref(self.first))
        self.assertEqual(sibling, site.compose("ps", "-q", "sentinel"))
        print("PASS: preflight, lock, invalid/missing image, deployment, rollback, recovery and sibling isolation")


if __name__ == "__main__":
    unittest.main()
