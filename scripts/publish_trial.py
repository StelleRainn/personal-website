"""Operator-only push. Supply a ten-minute repository grant for one reviewed CI commit."""
import base64
import json
import os
import re
import subprocess
import sys
import time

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
    import docker.auth
    import requests
    from requests.utils import parse_dict_header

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


def publish(branch=BRANCH, expected=None):
    check(branch in (BRANCH, "main") and (branch != "main" or expected), "Expected a reviewed plan")
    check(git("branch", "--show-current") == branch and git("remote", "get-url", "--push", "origin") == ORIGIN,
          "Wrong branch or website remote")
    check(not git("status", "--porcelain"), "Commit the reviewed changes before publishing")
    if branch == BRANCH:
        check(git("log", "-1", "--format=%s").startswith("ci(acr-test):"), "Missing trial marker")
    sha = git("rev-parse", "HEAD")
    parent = git("ls-remote", ORIGIN, "refs/heads/" + branch).split()[0]
    check(parent != sha and git("merge-base", parent, sha) == parent, "Expected a new fast-forward commit")
    if expected:
        check(expected == (parent, sha), "Branch moved since preflight")
    files = git("diff", "--no-renames", "--name-only", parent, sha).splitlines()
    check(any(not f.startswith(("appendix/", "deploy/")) and f not in {"README.md", "docker-compose.yml"}
              for f in files), "No website build scheduled")

    import requests
    from nacl.public import PublicKey, SealedBox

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
    try:
        created = api("PUT", secret, json={"key_id": key["key_id"], "encrypted_value": sealed})
        check(created.status_code == 201, "Could not create the temporary secret")
        git("push", "origin", f"{sha}:refs/heads/{branch}")
        # Repository secrets are captured when GitHub queues the run.
        for _ in range(20):
            response = api("GET", "/actions/runs", params={"head_sha": sha, "event": "push", "branch": branch})
            for run in response.json()["workflow_runs"]:
                if run["head_sha"] == sha and run["name"] == "Website CI":
                    print("https://github.com/StelleRainn/personal-website/actions/runs/" + str(run["id"]))
                    return run["id"], api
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


def website_only(paths):
    check(paths and all(path.startswith(("src/", "public/")) or path == "index.html"
                        for path in paths), "Only src/, public/ and index.html may ship automatically")


def remote_main():
    return git("ls-remote", ORIGIN, "refs/heads/main").split()[0]


def verify_run(run, sha):
    check(run["event"] == "push" and run["head_branch"] == "main" and run["head_sha"] == sha
          and run["path"] == ".github/workflows/ci.yml" and run["run_attempt"] == 1
          and run["repository"]["full_name"] == "StelleRainn/personal-website"
          and run["actor"]["login"] == "StelleRainn", "Unexpected CI provenance")


def result_digest(log, sha, run_id):
    tag = f"ci-test-{sha[:12]}-{run_id}-1"
    tags = re.findall(r"ACR_TEST_TAG=(ci-test-[\w-]+)\s*$", log, re.M)
    digests = re.findall(r"ACR_TEST_DIGEST=(sha256:[a-f0-9]{64})\s*$", log, re.M)
    check(tags == [tag] and len(digests) == 1, "Missing or ambiguous CI receipt")
    return digests[0]


def await_image(run_id, api, sha):
    import requests

    # Read the digest reported by the verified push, never resolve a mutable tag to approve it.
    endpoint = f"/actions/runs/{run_id}"
    for _ in range(100):
        run = api("GET", endpoint).json()
        verify_run(run, sha)
        if run["status"] == "completed":
            check(run["conclusion"] == "success", "CI did not succeed")
            break
        time.sleep(10)
    else:
        sys.exit("Timed out waiting for CI. Nothing deployed.")
    jobs = api("GET", endpoint + "/jobs").json()["jobs"]
    check(len(jobs) == 1 and jobs[0]["conclusion"] == "success", "Unexpected CI jobs")
    redirect = api("GET", f"/actions/jobs/{jobs[0]['id']}/logs")
    url = redirect.headers.get("Location", "")
    check(redirect.status_code == 302 and url.startswith("https://"), "No CI log available")
    # Do not forward GitHub authorization to the temporary log endpoint.
    result = requests.get(url, timeout=30, allow_redirects=False)
    check(result.status_code == 200, "Cannot read CI receipt")
    return result_digest(result.text, sha, run_id)


def status():
    output = subprocess.check_output(["python3", "-B", "scripts/website.py", "status"], text=True)
    stable = re.search(r"^STABLE (sha256:[a-f0-9]{64})$", output, re.M)
    revision = re.search(r"^REVISION ([a-f0-9]{40})$", output, re.M)
    check(stable and revision, "Missing verified ECS status")
    baseline = re.search(r"^BASELINE ([a-f0-9]{40})$", output, re.M)
    check(baseline, "Automatic shipping not enabled on this host")
    return stable[1], revision[1], baseline[1]


def ship(apply):
    check(git("branch", "--show-current") == "main" and git("remote", "get-url", "--push", "origin") == ORIGIN
          and not git("status", "--porcelain"), "Use a clean main checkout of the website")
    parent, sha = remote_main(), git("rev-parse", "HEAD")
    check(parent != sha and git("merge-base", parent, sha) == parent, "Expected a new main commit")
    website_only(git("diff", "--no-renames", "--name-only", "-z", parent, sha).rstrip("\0").split("\0"))
    stable, revision, baseline = status()
    check(git("merge-base", revision, parent) == revision, "Live revision is outside main history")
    check(git("merge-base", baseline, parent) == baseline, "Unknown infrastructure baseline")
    # The bootstrap commit may include the explicitly approved gateway migration.
    start = baseline if git("merge-base", revision, baseline) == revision else revision
    website_only(git("diff", "--no-renames", "--name-only", "-z", start, sha).rstrip("\0").split("\0"))
    print(f"main {parent} -> {sha}\nECS {stable}", flush=True)
    if not apply:
        print("PLAN ONLY. To push, verify and deploy this revision use pnpm ship:website --apply " + sha)
        return
    check(sha == apply, "Reviewed SHA changed")
    monitored_delivery(parent, sha, stable, revision, baseline)


def monitored_delivery(parent, sha, stable, revision, baseline):
    # Register before pushing. The server can alert even if this workstation disappears.
    run = os.urandom(16).hex()

    def report(event):
        subprocess.run(["python3", "-B", "scripts/website.py", "watch", event, run], check=True)

    report("start")
    try:
        run_id, api = publish("main", (parent, sha))
        digest = await_image(run_id, api, sha)
        check(status() == (stable, revision, baseline) and remote_main() == sha and git("rev-parse", "HEAD") == sha
              and not git("status", "--porcelain"), "State changed during CI. Deployment skipped.")
        subprocess.run(["python3", "-B", "scripts/website.py", "deploy", digest, sha, "--apply", stable,
                        "--baseline", baseline], check=True)
        check(status() == (digest, sha, baseline), "Recheck ECS. Final status differs.")
    except BaseException:
        try:
            report("failure")
        except BaseException:
            print("Monitor unreachable. Check ECS for an unfinished release.", file=sys.stderr)
        raise
    report("success")


if __name__ == "__main__":
    try:
        if len(sys.argv) == 1:
            publish()
        elif sys.argv[1:] == ["ship"]:
            ship(None)
        elif len(sys.argv) == 4 and sys.argv[1:3] == ["ship", "--apply"]:
            ship(sys.argv[3])
        else:
            sys.exit("Expected ship [--apply <reviewed full revision>]")
    except Exception as exc:
        # SDK exceptions can contain authentication details.
        sys.exit("Stopped: " + type(exc).__name__ + ". Check CI, Workbench and the active release.")
