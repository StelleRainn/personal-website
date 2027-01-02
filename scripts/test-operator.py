"""Test the release operator without network, credentials, Git pushes or service access."""
import subprocess
import sys
import unittest
from unittest.mock import call, patch

sys.dont_write_bytecode = True
import publish_trial as op

PARENT = "1" * 40
SHA = "2" * 40
LIVE = "3" * 40
OLD = "sha256:" + "a" * 64
NEW = "sha256:" + "b" * 64
STATUS = (OLD, LIVE, PARENT)


def git(command, *args):
    if command == "merge-base":
        return args[0]
    return {"branch": "main", "remote": op.ORIGIN, "status": "", "rev-parse": SHA,
            "diff": "src/App.vue\0index.html\0"}[command]


class Operator(unittest.TestCase):
    def test_scope(self):
        op.website_only(["src/main.js", "public/icon.svg", "index.html"])
        for name in ("deploy/script.sh", "docker-compose.yml", ".github/workflows/ci.yml",
                     "appendix/log.md", "Dockerfile", "nginx.conf", "package.json", "scripts/website.py"):
            with self.assertRaises(SystemExit):
                op.website_only(["src/main.js", name])

    def test_provenance(self):
        run = dict(event="push", head_branch="main", head_sha=SHA, path=".github/workflows/ci.yml",
                   run_attempt=1, repository=dict(full_name="StelleRainn/personal-website"),
                   actor=dict(login="StelleRainn"))
        op.verify_run(run, SHA)
        for key, value in (("head_sha", LIVE), ("head_branch", "other"), ("run_attempt", 2),
                           ("event", "pull_request"), ("actor", {"login": "other"})):
            with self.assertRaises(SystemExit):
                op.verify_run({**run, key: value}, SHA)
        receipt = f"t ACR_TEST_TAG=ci-test-{SHA[:12]}-42-1\nt ACR_TEST_DIGEST={NEW}\n"
        self.assertEqual(op.result_digest(receipt, SHA, 42), NEW)
        for log in ("", receipt * 2, receipt.replace("42-1", "43-1"), receipt.replace(NEW, "latest")):
            with self.assertRaises(SystemExit):
                op.result_digest(log, SHA, 42)

    def test_shipping(self):
        with patch.object(op, "git", side_effect=git), patch.object(op, "publish", return_value=(42, None)) as push, \
             patch.object(op, "await_image", return_value=NEW) as wait, patch.object(op, "status") as status, \
             patch.object(op, "remote_main") as main, patch.object(subprocess, "run") as apply:
            main.return_value = PARENT
            status.return_value = STATUS
            op.ship(None)
            with self.assertRaises(SystemExit):
                op.ship(LIVE)
            push.assert_not_called()
            with self.assertRaises(SystemExit):
                op.ship(SHA)  # remote branch moved during CI
            main.side_effect = [PARENT, SHA]
            status.side_effect = [STATUS, (NEW, SHA, PARENT)]
            with self.assertRaises(SystemExit):
                op.ship(SHA)
            wait.side_effect = SystemExit("failed CI")
            main.side_effect = [PARENT]
            status.side_effect = [STATUS]
            with self.assertRaises(SystemExit):
                op.ship(SHA)
            events = [c.args[0][4] for c in apply.call_args_list]
            self.assertEqual(events, ["start", "failure"] * 3)
            for a, b in zip(apply.call_args_list[::2], apply.call_args_list[1::2]):
                self.assertEqual(a.args[0][-1], b.args[0][-1])
            apply.reset_mock()
            wait.side_effect = None
            main.side_effect = [PARENT, SHA]
            status.side_effect = [STATUS, STATUS, (NEW, SHA, PARENT)]
            op.ship(SHA)
            prefix = ["python3", "-B", "scripts/website.py"]
            key = apply.call_args_list[0].args[0][-1]
            self.assertRegex(key, r"^[a-f0-9]{32}$")
            self.assertEqual(apply.call_args_list, [
                call(prefix + ["watch", "start", key], check=True),
                call(prefix + ["deploy", NEW, SHA, "--apply", OLD, "--baseline", PARENT], check=True),
                call(prefix + ["watch", "success", key], check=True),
            ])
            push.reset_mock()
            apply.side_effect = subprocess.CalledProcessError(1, "watch")
            with self.assertRaises(subprocess.CalledProcessError):
                op.monitored_delivery(PARENT, SHA, OLD, LIVE, PARENT)
            push.assert_not_called()


if __name__ == "__main__":
    unittest.main()
