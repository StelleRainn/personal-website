"""Operator-only push. Supply a ten-minute repository grant for one reviewed CI commit."""
import base64
import json
import os
import subprocess
import sys
import time

import docker.auth
import requests
from nacl.public import PublicKey, SealedBox
from requests.utils import parse_dict_header

ORIGIN = "https://github.com/StelleRainn/personal-website.git"
BRANCH = "codex/website-ci"
API = "https://api.github.com/repos/StelleRainn/personal-website"
REGISTRY = "crpi-wwifswyqz8bp8ddb.cn-wulanchabu.personal.cr.aliyuncs.com"
REPO = "stellerainn/personal-website"
AUTH = "https://dockerauth-cn-wulanchabu.aliyuncs.com/auth"


def check(ok, reason):
    if not ok:
        raise SystemExit(reason)


def git(*args, stdin=None):
    return subprocess.check_output(
        ["git", *args], input=stdin, text=True, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    ).strip()


def grant():
    challenge = requests.head(f"https://{REGISTRY}/v2/{REPO}/manifests/frontend-latest", timeout=15)
    header = challenge.headers.get("WWW-Authenticate", "")
    params = parse_dict_header(header.removeprefix("Bearer "))
    check(header.startswith("Bearer ") and params.get("realm") == AUTH
          and params.get("service", "").startswith("registry.aliyuncs.com:cn-wulanchabu:")
          and params.get("scope") == f"repository:{REPO}:pull", "Unexpected registry challenge")
    # Only authenticate to the fixed Alibaba Cloud endpoint. No persistent login leaves it.
    login = docker.auth.load_config().resolve_authconfig(REGISTRY)
    check(login, "Log into the website ACR registry with Docker first")
    credentials = {k.lower(): v for k, v in login.items()}
    result = requests.get(AUTH, params={"service": params["service"], "scope": f"repository:{REPO}:pull,push"},
                          auth=(credentials["username"].encode(), credentials["password"].encode()),
                          timeout=15, allow_redirects=False)
    check(result.status_code == 200, "ACR refused the requested scope")
    token = result.json()["token"]
    # Check the scope returned over TLS. The registry validates the token on use.
    claims = json.loads(base64.urlsafe_b64decode(token.split(".")[1] + "==="))
    rules = claims["access"]
    check(120 < claims["exp"] - time.time() <= 610 and len(rules) == 1
          and rules[0]["type"] == "repository" and rules[0]["name"] == REPO
          and set(rules[0]["actions"]) == {"pull", "push"}, "Refusing unexpected ACR grant")
    return token


def publish():
    check(git("branch", "--show-current") == BRANCH and git("remote", "get-url", "--push", "origin") == ORIGIN,
          "Run only on the website trial branch with the original GitHub remote")
    check(not git("status", "--porcelain"), "Commit the reviewed changes before publishing")
    check(git("log", "-1", "--format=%s").startswith("ci(acr-test):"), "Missing trial marker")
    sha = git("rev-parse", "HEAD")
    parent = git("ls-remote", ORIGIN, "refs/heads/" + BRANCH).split()[0]
    check(parent != sha and git("merge-base", parent, sha) == parent, "Expected a new fast-forward commit")
    files = git("diff", "--no-renames", "--name-only", parent, sha).splitlines()
    check(any(not f.startswith(("appendix/", "deploy/")) and f not in {"README.md", "docker-compose.yml"}
              for f in files), "No website build scheduled")

    # Use the operator's existing Git credential helper for this repository's API only.
    auth = git("credential", "fill", stdin=f"url={ORIGIN}\n\n")
    fields = dict(line.split("=", 1) for line in auth.splitlines() if "=" in line)
    headers = {"Authorization": "Bearer " + fields["password"], "X-GitHub-Api-Version": "2022-11-28"}

    def api(method, path, **kwargs):
        return requests.request(method, API + path, headers=headers, timeout=15,
                                allow_redirects=False, **kwargs)

    secret = "/actions/secrets/ACR_TRIAL_" + sha.upper()
    check(api("GET", secret).status_code == 404, "Trial secret already exists or is unavailable")
    key = api("GET", "/actions/secrets/public-key").json()
    box = SealedBox(PublicKey(base64.b64decode(key["key"])))
    sealed = base64.b64encode(box.encrypt(grant().encode())).decode()
    created = api("PUT", secret, json={"key_id": key["key_id"], "encrypted_value": sealed})
    check(created.status_code == 201, f"Could not create the temporary secret ({created.status_code})")
    try:
        git("push", "origin", f"{sha}:refs/heads/{BRANCH}")
        # Repository secrets are captured when GitHub queues the run.
        for _ in range(20):
            response = api("GET", "/actions/runs", params={"head_sha": sha, "event": "push", "branch": BRANCH})
            for run in response.json()["workflow_runs"]:
                if run["head_sha"] == sha and run["name"] == "Website CI":
                    print("https://github.com/StelleRainn/personal-website/actions/runs/" + str(run["id"]))
                    return
            time.sleep(2)
        sys.exit("Run not found. Check GitHub Actions before retrying.")
    finally:
        for _ in range(3):
            try:
                if api("DELETE", secret).status_code in (204, 404) and api("GET", secret).status_code == 404:
                    print("Temporary Actions secret removed")
                    break
            except requests.RequestException:
                pass
            time.sleep(1)
        else:
            sys.exit("Check GitHub secret cleanup for " + secret.rsplit("/", 1)[-1])


if __name__ == "__main__":
    try:
        publish()
    except Exception as exc:
        # SDK exceptions can contain authentication details.
        sys.exit("Trial stopped: " + type(exc).__name__ + ". Check operator sign-ins and network.")
