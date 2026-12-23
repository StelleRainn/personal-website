"""Release only the portfolio frontend. Run on the Docker host with Python 3.10+."""
import argparse
import fcntl
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from html.parser import HTMLParser
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

SERVICE = "personal-website"
REPOSITORY = "crpi-wwifswyqz8bp8ddb.cn-wulanchabu.personal.cr.aliyuncs.com/stellerainn/personal-website"
ROOT = Path("/opt/personal-website")
DIGEST = re.compile(r"sha256:[a-f0-9]{64}")
REVISION = re.compile(r"[a-f0-9]{40}")


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


@contextmanager
def exclusive(root):
    # A directory lock works even on the very first run, without creating a lockfile.
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


class Entries(HTMLParser):
    def __init__(self):
        super().__init__()
        self.assets = {}

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if tag == "script" and fields.get("src"):
            self.assets[fields["src"]] = {"application/javascript", "text/javascript"}
        if tag == "link" and fields.get("rel") == "stylesheet":
            self.assets[fields.get("href", "")] = {"text/css"}


class Release:
    def __init__(self, root=ROOT, repository=REPOSITORY, origin="https://stellerainn.com",
                 project=SERVICE, container=SERVICE, grace=55):
        self.root, self.repo, self.origin = root, repository, origin
        self.project, self.container, self.grace = project, container, grace
        self.override = root / "docker-compose.override.yml"
        self.http = build_opener(ProxyHandler({}))

    def docker(self, *args, timeout=30, stdin=None):
        result = subprocess.run(
            ["docker", *args], cwd=self.root, input=stdin, capture_output=True,
            timeout=timeout, check=False
        )
        if result.returncode:
            error = result.stderr.decode(errors="replace").strip()
            if args[:2] == ("image", "inspect") and "no such image" in error.lower():
                raise FileNotFoundError("Image is not cached: " + args[-1])
            raise RuntimeError(error[-600:] or f"docker {args[0]} failed")
        return result.stdout

    def compose(self, *args, **kwargs):
        return self.docker("compose", "-p", self.project, "-f", "docker-compose.yml", *args, **kwargs)

    def ref(self, digest):
        require(DIGEST.fullmatch(digest), "Expected sha256:<64 lowercase hex digits>")
        return self.repo + "@" + digest

    def image(self, ref):
        item = json.loads(self.docker("image", "inspect", ref))[0]
        require((item["Os"], item["Architecture"]) == ("linux", "amd64"), "Unexpected platform")
        if "@" in ref:
            require(ref in item["RepoDigests"], "Registry digest mismatch")
        return item

    def check_candidate(self, target, revision, preview):
        try:
            config = self.image(target)["Config"]
        except FileNotFoundError:
            if not preview:
                raise
            # Inspect metadata by immutable reference, without pulling layers onto the ECS.
            metadata = json.loads(self.docker("buildx", "imagetools", "inspect", target,
                                              "--format", "{{json .Image}}"))
            require((metadata["os"], metadata["architecture"]) == ("linux", "amd64"),
                    "Unexpected registry platform")
            config = metadata["config"]
        require((config.get("Labels") or {}).get("org.opencontainers.image.revision") == revision,
                "Image revision does not match the approved commit")

    def current(self):
        live = json.loads(self.docker("container", "inspect", self.container))[0]
        labels = live["Config"]["Labels"]
        require(live["State"]["Running"] and labels["com.docker.compose.project"] == self.project
                and labels["com.docker.compose.service"] == SERVICE, "Unexpected running service")
        image = self.image(live["Image"])
        # A local image ID is not a registry digest. Resolve the running image, never 'latest'.
        refs = [r for r in image["RepoDigests"] if r.startswith(self.repo + "@")]
        configured = live["Config"]["Image"]
        if configured in refs:
            refs = [configured]
        require(len(refs) == 1, "No unambiguous rollback digest for the running container")
        digest = refs[0].split("@")[1]
        require(self.image(self.ref(digest))["Id"] == live["Image"], "Running image changed")
        return digest

    def document(self, state):
        return {"services": {SERVICE: {"image": self.ref(state["current"])}},
                "x-website-release": state}

    def load(self):
        for other in ("compose.yml", "compose.yaml", "compose.override.yml",
                      "compose.override.yaml", "docker-compose.override.yaml"):
            require(not (self.root / other).exists(), f"Review existing {other} before release")
        require(not self.override.is_symlink(), "Refusing a symlinked Compose override")
        if not self.override.exists():
            return {"current": self.current(), "previous": None, "blocked": [], "pending": None}
        try:
            doc = json.loads(self.override.read_text())
        except ValueError:
            raise RuntimeError("Refusing to overwrite an unmanaged override") from None
        require(isinstance(doc, dict) and "x-website-release" in doc,
                "Refusing to overwrite an unmanaged override")
        state = doc["x-website-release"]
        require(set(state) == {"current", "previous", "blocked", "pending"}
                and doc == self.document(state), "Refusing to overwrite an unmanaged override")
        for value in [state["previous"], state["pending"], *state["blocked"]]:
            if value is not None:
                self.ref(value)
        return state

    def save(self, state):
        fd, path = tempfile.mkstemp(dir=self.root, prefix=".website-release-")
        try:
            with os.fdopen(fd, "w") as stream:
                json.dump(self.document(state), stream, indent=2)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(path, self.override)
        finally:
            Path(path).unlink(missing_ok=True)

    def check_config(self, digest):
        candidate = json.dumps({"services": {SERVICE: {"image": self.ref(digest)}}})
        config = json.loads(self.compose("-f", "-", "config", "--format", "json",
                                         stdin=candidate.encode()))
        site = config["services"][SERVICE]
        require(site["container_name"] == self.container and site["image"] == self.ref(digest)
                and site["platform"] == "linux/amd64" and not site.get("volumes")
                and not site.get("privileged"), "Unexpected site configuration")
        return candidate

    def get(self, path, types):
        url = self.origin + path
        with self.http.open(url, timeout=4) as response:
            require(response.status == 200 and response.url == url and
                    response.headers.get_content_type() in types, "Bad HTTP response for " + path)
            return response.read(16 * 1024 * 1024)

    def probe(self):
        # Compare against the selected container, not just a 200 from the gateway's previous upstream.
        root = "/usr/share/nginx/html"
        index = self.docker("exec", self.container, "cat", root + "/index.html")
        parser = Entries()
        parser.feed(index.decode())
        require(b'id="app"' in index and any("text/javascript" in t for t in parser.assets.values())
                and any("text/css" in t for t in parser.assets.values()), "Missing SPA entry points")
        for route in ("/", "/collection", "/project/bookshelf"):
            require(self.get(route, {"text/html"}) == index, "Wrong HTML for " + route)
        for path, types in parser.assets.items():
            require(re.fullmatch(r"/assets/[\w.-]+\.(js|css)", path), "Unexpected asset path")
            data = self.get(path, types)
            require(data and not data.lstrip().startswith(b"<") and
                    data == self.docker("exec", self.container, "cat", root + path),
                    "Invalid or stale asset " + path)

    def switch(self, digest):
        candidate = self.check_config(digest)
        self.compose("-f", "-", "up", "-d", "--no-build", "--pull", "never", "--no-deps",
                     "--force-recreate", SERVICE, stdin=candidate.encode(), timeout=90)
        require(self.current() == digest, "Wrong image after replacement")
        deadline = time.monotonic() + self.grace
        while True:
            try:
                self.probe()
                return
            except (OSError, RuntimeError):
                if time.monotonic() >= deadline:
                    raise
                time.sleep(2)

    def run(self, action, digest=None, revision=None, apply=None):
        with exclusive(self.root):
            state = self.load()
            old = state["current"]
            print(f"STABLE {old}", flush=True)
            if state["pending"]:
                require(action == "recover", "Interrupted change. Review and run recover.")
                if apply:
                    require(apply == old, "Stale recovery request")
                    self.restore(state)
                return
            require(action in ("deploy", "rollback"), "No interrupted change to recover")
            require(self.current() == old, "Running container differs from the recorded version")
            if action == "rollback":
                digest = state["previous"]
                require(digest, "No previous release recorded")
            else:
                require(revision and REVISION.fullmatch(revision), "Expected full commit SHA")
            target = self.ref(digest)
            require(digest not in state["blocked"], "This image previously failed verification")
            self.check_config(digest)
            if digest == old:
                print("Already active")
                return
            print(f"TARGET {digest}", flush=True)
            if apply is not None:
                require(apply == old, "Stale approval. Recheck the active version.")
                if action == "deploy":
                    # Both must be retrievable before the original container is touched.
                    for ref in (self.ref(old), target):
                        self.docker("pull", "--platform", "linux/amd64", ref, timeout=180)
                require(self.current() == old, "Active version changed during preflight")
            if action == "deploy":
                self.check_candidate(target, revision, apply is None)
            else:
                self.image(target)
            if apply is None:
                print("PLAN ONLY. No files, images or containers changed.")
                return
            # A broken site must still be able to roll back.
            if action == "deploy":
                self.probe()
            require(self.current() == old, "Active version changed during preflight")
            # Keep the known-good reference pinned until the replacement passes HTTP checks.
            state["pending"] = digest
            self.save(state)
            try:
                self.switch(digest)
                self.save(dict(state, current=digest, previous=old, pending=None))
            except (Exception, KeyboardInterrupt) as error:
                print(f"FAILED {digest}: {error}", file=sys.stderr, flush=True)
                self.restore(state)
                raise RuntimeError("Release failed. Previous version restored.") from error
            print("VERIFIED", digest)

    def restore(self, state):
        digest = state["current"]
        print("RESTORING", digest, flush=True)
        self.image(self.ref(digest))
        self.switch(digest)
        self.save(dict(state, blocked=state["blocked"] + [state["pending"]], pending=None))
        print("RESTORED", digest, flush=True)


def arguments():
    parser = argparse.ArgumentParser(description="Preview a main site release by default")
    parser.add_argument("action", choices=("deploy", "rollback", "recover"))
    parser.add_argument("digest", nargs="?")
    parser.add_argument("revision", nargs="?")
    parser.add_argument("--apply", metavar="EXPECTED_STABLE_DIGEST")
    args = parser.parse_args()
    if args.action == "deploy" and not (args.digest and args.revision):
        parser.error("deploy requires a registry digest and full Git commit SHA")
    if args.action != "deploy" and (args.digest or args.revision):
        parser.error("rollback and recover select the recorded version")
    return args


if __name__ == "__main__":
    def interrupted(*_):
        raise InterruptedError("Release interrupted")

    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGHUP, interrupted)
    try:
        Release().run(**vars(arguments()))
    except (Exception, KeyboardInterrupt) as exc:
        sys.exit(f"ERROR: {exc}")
