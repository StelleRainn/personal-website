"""Run the reviewed release controller on the matching ECS through Alibaba Cloud Workbench."""
import json
import re
import shlex
import shutil
import socket
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy"))
import website_release as release

REGION = "cn-wulanchabu"


def workbench(*args):
    cli = shutil.which("workbench") or str(Path.home() / ".local/bin/workbench")
    result = subprocess.run([cli, *args, "--region", REGION, "--output", "json"],
                            text=True, capture_output=True)
    if not result.stdout.strip():
        sys.exit(result.stderr.strip() or "Workbench did not return JSON")
    data = json.loads(result.stdout)
    if isinstance(data, dict) and "message" in data and "exit_code" not in data:
        sys.exit(data["message"])
    if result.returncode and not (isinstance(data, dict) and "exit_code" in data):
        sys.exit("Workbench failed")
    return data


def instance():
    addresses = set(socket.gethostbyname_ex("stellerainn.com")[2])
    result = workbench("list", "ecs", "--status", "Running")
    instances = result["instances"] if isinstance(result, dict) else result
    matches = [i["instance_id"] for i in instances if i.get("public_ip") in addresses]
    if len(matches) != 1 or len(addresses) != 1:
        sys.exit("Unable to identify a unique running ECS for stellerainn.com")
    return matches[0]


def main():
    if len(sys.argv) == 4 and sys.argv[1] == "watch":
        event, run = sys.argv[2:]
        if event not in ("start", "success", "failure") or not re.fullmatch(r"[a-f0-9]{32}", run):
            sys.exit("Unexpected release monitor event")
        reply = workbench("exec", "--instance-id", instance(), "--timeout", "45", "--command",
                          f"python3 -I /opt/website-monitor/watch.py {event} {run}")
        if reply.get("exit_code") != 0:
            sys.exit("Check the release monitor and any unfinished delivery on ECS.")
        return
    args = release.arguments()
    for pattern, value in [(release.DIGEST, args.digest), (release.DIGEST, args.apply),
                           (release.REVISION, args.revision)]:
        if value is not None and not pattern.fullmatch(value):
            sys.exit("Use a full sha256 digest or full Git revision")
    # Deliver the controller through stdin. No SSH ingress, git pull or script installation.
    script = Path(release.__file__).read_text()
    command = f"python3 -I - {shlex.join(sys.argv[1:])} <<'WEBSITE_PY'\n{script}\nWEBSITE_PY"
    reply = workbench("exec", "--instance-id", instance(), "--timeout",
                      "900" if args.apply else "60", "--command", command)
    output = reply.get("stdout") or reply.get("output", "")
    print(output, end="")
    if reply.get("stderr"):
        print(reply["stderr"], file=sys.stderr)
    if reply.get("exit_code") != 0:
        sys.exit("Workbench release operation failed. Check the result before retrying.")
    if args.action != "status" and not args.apply and "Already active" not in output:
        stable = re.search(r"^STABLE (sha256:[0-9a-f]{64})$", output, re.M)
        if not stable:
            sys.exit("No stable version returned")
        print("确认切换主站后执行以下命令")
        print(shlex.join(["pnpm", "release", *sys.argv[1:], "--apply", stable.group(1)]))


if __name__ == "__main__":
    main()
