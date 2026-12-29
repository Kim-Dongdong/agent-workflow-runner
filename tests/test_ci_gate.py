"""No network. Even invalid-input tests intercept subprocess.run."""
import json
import subprocess
import unittest
from unittest.mock import patch

from ci_gate import check_ci


REPO = "owner/hello.world"
SHA = "a" * 40
PR = {"number": 17, "state": "open", "head": {"sha": SHA, "repo": {"full_name": REPO}},
      "base": {"repo": {"full_name": REPO}}}
RUN = {"name": "tests", "app": {"slug": "github-actions"}, "head_sha": SHA,
       "id": 7, "status": "completed", "conclusion": "success"}


def page(*runs):
    return {"total_count": len(runs), "check_runs": runs}


class GateTests(unittest.TestCase):
    def setUp(self):
        stub = patch("ci_gate.subprocess.run")
        self.gh = stub.start()
        self.addCleanup(stub.stop)

    def responses(self, *data):
        self.gh.side_effect = [subprocess.CompletedProcess([], 0, json.dumps(d).encode())
                               for d in data]

    def test_success_and_double_pr_check(self):
        checks = page(dict(RUN, name="build", id=8), RUN, dict(RUN, name="optional", id=9,
                                                              conclusion="failure"))
        self.responses(PR, checks, PR)
        result = check_ci(REPO, 17, SHA, ["tests", "build"])
        self.assertEqual(result, {"repo": REPO, "pr": 17, "sha": SHA, "checks": [
            {"name": "tests", "id": 7, "conclusion": "success"},
            {"name": "build", "id": 8, "conclusion": "success"}]})
        calls = [c.args[0] for c in self.gh.call_args_list]
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0], calls[2])
        self.assertEqual(calls[0][-1], f"repos/{REPO}/pulls/17")
        self.assertEqual(calls[1][-1], f"repos/{REPO}/commits/{SHA}/check-runs?filter=latest&per_page=100")
        for argv in calls:
            self.assertEqual(argv[:-1], ["gh", "api", "--hostname", "github.com", "--method", "GET"])

    def test_invalid_inputs_never_call_gh(self):
        for args in [("../repo", 1, SHA, ["test"]), (REPO, True, SHA, ["test"]),
                     (REPO, 1, SHA[:8], ["tests"]), (REPO, 1, SHA, []),
                     (REPO, 1, SHA, ["tests", "tests"]), (REPO, 1, SHA, [" "])]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                check_ci(*args)
        self.gh.assert_not_called()

    def test_fork_closed_mismatch_or_changed_during_gate(self):
        for changed in [dict(PR, state="closed"), dict(PR, number=42), {},
                        dict(PR, head=dict(PR["head"], sha="b" * 40)),
                        dict(PR, head=dict(PR["head"], repo={"full_name": "fork/name"})),
                        dict(PR, base={"repo": None})]:
            for order in [(changed,), (PR, page(RUN), changed)]:
                self.responses(*order)
                with self.subTest(change=changed, position=len(order)), self.assertRaises(ValueError):
                    check_ci(REPO, 17, SHA, ["tests"])

    def test_incomplete_or_ambiguous_checks(self):
        for data in [page(), page({}), page(dict(RUN, name="Tests")), page(RUN, dict(RUN, id=9)),
                     dict(page(RUN), total_count=101), page(dict(RUN, app={"slug": "other"})),
                     page(dict(RUN, head_sha="b" * 40)), page(dict(RUN, status="in_progress")),
                     page(dict(RUN, conclusion="failure")), page(dict(RUN, conclusion="skipped")),
                     page(dict(RUN, conclusion=None)), page(RUN, dict(RUN, id=10, status="queued"))]:
            self.responses(PR, data)
            with self.subTest(data=data), self.assertRaises(ValueError):
                check_ci(REPO, 17, SHA, ["tests"])

    def test_cli_error_stays_private(self):
        self.gh.side_effect = subprocess.CalledProcessError(1, ["secret"], stderr=b"private")
        with self.assertRaises(ValueError) as error:
            check_ci(REPO, 17, SHA, ["tests"])
        self.assertNotIn("secret", str(error.exception))
        self.assertNotIn(REPO, str(error.exception))
