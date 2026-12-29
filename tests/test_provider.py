"""Offline CI adapter protocol tests. No adapter or network is actually run."""
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

import provider


SHA = "b" * 40
REPO = "group/unit/service"
REQ = ["build", "테스트"]
JOB = {"name": REQ[0], "id": 9, "sha": SHA, "status": "completed", "conclusion": "success"}
TEST = dict(JOB, name=REQ[1], id=3)
REPLY = {"repo": REPO, "pr": 4, "sha": SHA, "state": "open", "checks": [TEST, JOB]}
SCRIPT = Path(__file__).resolve()


class ProviderTests(unittest.TestCase):
    def setUp(self):
        # Use this real file solely for the path and digest. Simulate a separate repo.
        cwd = patch("provider.Path.cwd", return_value=SCRIPT.parent / "repo")
        runner = patch("provider.subprocess.run")
        self.addCleanup(cwd.stop)
        self.addCleanup(runner.stop)
        cwd.start()
        self.run_cli = runner.start()
        self.profile = dict(repo=REPO, required=REQ, test=["not-transmitted"],
                            adapter=provider.adapter_spec(str(SCRIPT)))

    def reply(self, data):
        self.run_cli.return_value = subprocess.CompletedProcess([], 0, json.dumps(data).encode())
        return provider.verify(self.profile, 4, SHA)

    def test_local_blocks_and_default_uses_github(self):
        with patch("ci_gate.check_ci", return_value={"receipt": True}) as gh:
            with self.assertRaises(ValueError):
                provider.verify(dict(self.profile, repo="local"), 4, SHA)
            self.assertEqual(provider.verify(dict(self.profile, adapter=None, repo="a/b"), 4, SHA),
                             {"receipt": True})
            gh.assert_called_once_with("a/b", 4, SHA, REQ)
        self.run_cli.assert_not_called()

    def test_trusted_path_and_digest(self):
        with patch("provider.Path.cwd", return_value=SCRIPT.parent), self.assertRaises(ValueError):
            provider.adapter_spec(str(SCRIPT))
        with patch("provider.Path.is_symlink", return_value=True), self.assertRaises(ValueError):
            provider.adapter_spec(str(SCRIPT))
        self.profile["adapter"]["sha256"] = "0" * 64
        with self.assertRaises(ValueError):
            provider.verify(self.profile, 4, SHA)
        self.run_cli.assert_not_called()

    def test_success_normalized_and_only_scoped_input_sent(self):
        self.assertEqual(self.reply(REPLY), {"repo": REPO, "pr": 4, "sha": SHA, "checks": [
            {"name": "build", "id": 9, "conclusion": "success"},
            {"name": "테스트", "id": 3, "conclusion": "success"}]})
        call = self.run_cli.call_args
        self.assertEqual(call.args[0], [sys.executable, "-I", str(SCRIPT)])
        self.assertFalse(call.kwargs.get("shell"))
        self.assertEqual(json.loads(call.kwargs["input"].decode("utf-8")),
                         {"repo": REPO, "pr": 4, "sha": SHA, "required": REQ})

    def test_invalid_receipts(self):
        overrides = [dict(repo="other"), dict(state="closed"), dict(sha="a"*40), dict(pr=4.0),
                     dict(extra="private"), dict(checks=[TEST]), dict(checks=[TEST, JOB, JOB])]
        for field in [dict(id=True), dict(id=0), dict(id=3), dict(name=REQ[1]), dict(name="Build"),
                      dict(status="queued"), dict(conclusion="skipped"), dict(sha="c"*40),
                      dict(extra="private")]:
            overrides.append(dict(checks=[TEST, dict(JOB, **field)]))
        for change in overrides:
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.reply(dict(REPLY, **change))

    def test_no_raw_utility_error(self):
        self.run_cli.side_effect = subprocess.TimeoutExpired(["private"], 30)
        with self.assertRaises(ValueError) as error:
            provider.verify(self.profile, 4, SHA)
        self.assertNotIn("private", str(error.exception))
        self.run_cli.assert_called_once()
