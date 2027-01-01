"""Offline validation and CLI-boundary tests. No filesystem or model calls."""
import json
import os
import subprocess
import unittest
from unittest.mock import patch

import assessment as review


ANCHORS = {"candidate_sha": "c" * 40, "criteria_hash": "d" * 64, "input_hash": "e" * 64}
IDS = ["AC-01", "AC-02"]


def report(verdict="PASS", first="met", second="met"):
    rows = [{"id": ac, "status": status, "evidence": "Order.java:24",
             "reproduction": "POST twice: 500 instead of 409" if status == "violated" else ""}
            for ac, status in zip(IDS, [first, second])]
    return dict(ANCHORS, verdict=verdict, coverage=rows, limitations=[])


class ReportTests(unittest.TestCase):
    def test_verdict_and_precedence(self):
        for data in [report(), report("FAIL", "violated"), report("FAIL", "unknown", "violated"),
                     report("INCONCLUSIVE", "met", "unknown")]:
            with self.subTest(data=data):
                self.assertEqual(review.validate(data, ANCHORS, IDS), data["verdict"])

    def test_all_bindings_are_mandatory(self):
        for key in ANCHORS:
            data = report()
            data[key] = "0" * len(data[key])
            with self.subTest(key=key), self.assertRaises(ValueError):
                review.validate(data, ANCHORS, IDS)

    def test_invalid_coverage_and_contradictions(self):
        one, two = report()["coverage"]
        broken = report("FAIL", "violated")
        broken["coverage"][0]["reproduction"] = " "
        for data in [broken, report("FAIL"), report("PASS", "unknown"),
                     report("INCONCLUSIVE", "violated"), report("PASS", "violated"),
                     dict(report(), coverage=[one]), dict(report(), coverage=[one, two, one]),
                     dict(report(), coverage=[one, dict(two, id="AC-03")]),
                     dict(report(), coverage=[one, dict(two, evidence=" ")]),
                     dict(report(), limitations=["authorization: bearer dummy-value"])]:
            with self.subTest(data=data), self.assertRaises(ValueError):
                review.validate(data, ANCHORS, IDS)


class CliTests(unittest.TestCase):
    @patch("assessment.programs.path", return_value="codex")
    @patch("assessment.subprocess.run")
    def test_api_environment_never_launches_codex(self, run, _which):
        for name in ("OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL"):
            with patch.dict(os.environ, {name: "dummy"}, clear=True), self.assertRaises(ValueError):
                review.command()
        run.assert_not_called()

    @patch("assessment.tempfile.TemporaryDirectory")
    @patch("assessment.Path")
    @patch("assessment.subprocess.run")
    def test_only_final_message_and_numeric_usage_survive(self, run, path, directory):
        directory.return_value.__enter__.return_value = "mock-review"
        path.return_value.read_bytes.return_value = b"final"
        event = {"type": "turn.completed", "usage": {"input_tokens": 7, "output_tokens": 2,
                 "cached_input_tokens": "private", "trace": "private"}}
        stdout = b"private debug\n" + json.dumps(event).encode()
        run.return_value = subprocess.CompletedProcess([], 0, stdout, b"private")
        self.assertEqual(review.evaluate("codex", {}, ANCHORS),
                         (b"final", {"input_tokens": 7, "output_tokens": 2}))
        self.assertIn("--ephemeral", run.call_args.args[0])
        self.assertIn("read-only", run.call_args.args[0])
        self.assertEqual(run.call_args.kwargs["cwd"], "mock-review")

    @patch("assessment.tempfile.TemporaryDirectory")
    @patch("assessment.Path")
    @patch("assessment.subprocess.run")
    def test_failure_no_log_leak_or_retry(self, run, _path, _directory):
        run.return_value = subprocess.CompletedProcess([], 1, b"private", b"private")
        with self.assertRaises(ValueError) as error:
            review.evaluate("codex", {}, ANCHORS)
        self.assertNotIn("private", str(error.exception))
        run.assert_called_once()
