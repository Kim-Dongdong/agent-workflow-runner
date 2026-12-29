"""Offline regression gate: every collected test runs exactly once, one test file per process.

Run from the repository root:

    python -B tools/ci_regression.py

Steps
1. Compile every Python source in memory (no bytecode is written).
2. Collect the id of every test under tests/.
3. Run each tests/test_*.py in its own Python process and record the ids that started.
4. Fail on a syntax error, a failed import, a failure or error, a skipped test, a test that was
   collected but did not run, one that ran more than once, one that ran without being collected,
   a file that did not finish, or zero tests.

One process for the whole suite has been stopped for lack of memory before, so the files are
run apart and the ids are compared instead of trusting a single total.
No network, model or account is used. Only the standard library is needed.
"""
import argparse
import collections
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS = "tests"
PATTERN = "test_*.py"
FILE_TIMEOUT = 1500  # Seconds for one test file. The longest takes about five minutes locally.


def ids(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from ids(item)
        else:
            yield item.id()


class Recording(unittest.TextTestResult):
    started = []

    def startTest(self, test):
        super().startTest(test)
        self.started.append(test.id())


def child(pattern, report):
    """Run one file. What happened goes to the report file; the text output goes to stdout."""
    sys.path.insert(0, str(ROOT))
    suite = unittest.defaultTestLoader.discover(TESTS, pattern=pattern)
    result = unittest.TextTestRunner(stream=sys.stdout, resultclass=Recording, verbosity=2).run(suite)
    Path(report).write_text(json.dumps(dict(
        ran=Recording.started, failed=[t.id() for t, _ in result.failures],
        errors=[t.id() for t, _ in result.errors], skipped=[t.id() for t, _ in result.skipped],
        unexpected=[t.id() for t in result.unexpectedSuccesses])), encoding="utf-8")
    return 0 if result.wasSuccessful() else 1


def syntax():
    """Every tracked-looking Python file compiles. Nothing is imported and nothing is written."""
    bad = []
    files = sorted(p for p in ROOT.rglob("*.py") if not ({".git", ".idea", "__pycache__"} & set(p.parts)))
    for path in files:
        try:
            compile(path.read_bytes(), str(path), "exec")
        except (SyntaxError, ValueError) as exc:
            bad.append(f"{path.relative_to(ROOT)}: {exc}")
    return len(files), bad


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--only", action="append", default=[], metavar="FILE",
                        help="run only this test file (repeatable); the comparison covers these files")
    args = parser.parse_args()
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    problems, lines = [], []

    count, bad = syntax()
    print(f"syntax: {count} Python files compiled, {len(bad)} with errors", flush=True)
    problems += [f"syntax error: {item}" for item in bad]

    files = sorted(p.name for p in Path(TESTS).glob(PATTERN))
    if args.only:
        unknown = sorted(set(args.only) - set(files))
        problems += [f"no such test file: {name}" for name in unknown]
        files = [name for name in files if name in args.only]
    collected = []
    for name in files:
        collected += ids(unittest.defaultTestLoader.discover(TESTS, pattern=name))
    broken = sorted(i for i in collected if i.startswith("unittest.loader."))
    problems += [f"could not be loaded: {i}" for i in broken]
    print(f"collected: {len(collected)} tests in {len(files)} files", flush=True)

    ran = []
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8")
    with tempfile.TemporaryDirectory(prefix="awr-ci-") as temp:
        for name in files:
            report = Path(temp, name + ".json")
            began = time.time()
            try:
                done = subprocess.run([sys.executable, "-B", str(Path(__file__).resolve()), "--child", name, str(report)],
                                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                      env=env, timeout=FILE_TIMEOUT)
                code, output = done.returncode, done.stdout.decode("utf-8", "replace")
            except subprocess.TimeoutExpired as exc:
                code, output = None, (exc.stdout or b"").decode("utf-8", "replace")
            took = time.time() - began
            got = json.loads(report.read_text(encoding="utf-8")) if report.exists() else None
            if got is None or code not in (0, 1):
                problems.append(f"{name}: did not finish (exit {code})")
                lines.append(f"| {name} | did not finish | | | | {took:.0f} |")
                print(f"::group::{name} DID NOT FINISH (exit {code})\n{output}\n::endgroup::", flush=True)
                continue
            ran += got["ran"]
            wrong = got["failed"] + got["errors"] + got["unexpected"]
            problems += [f"failed: {i}" for i in wrong] + [f"skipped: {i}" for i in got["skipped"]]
            if code and not wrong:
                problems.append(f"{name}: exit {code} without a recorded failure")
            status = "ok" if not code and not got["skipped"] else "FAILED"
            lines.append(f"| {name} | {status} | {len(got['ran'])} | {len(wrong)} | {len(got['skipped'])} | {took:.0f} |")
            print(f"{name}: {status}, ran {len(got['ran'])}, failed {len(wrong)}, "
                  f"skipped {len(got['skipped'])}, {took:.0f}s", flush=True)
            if status != "ok":  # The whole output of a file that did not pass, folded in the Actions log.
                print(f"::group::{name} output\n{output}\n::endgroup::", flush=True)

    times, wanted = collections.Counter(ran), collections.Counter(collected)
    missing = sorted(set(wanted) - set(times))
    extra = sorted(set(times) - set(wanted))
    repeated = sorted(i for i, n in times.items() if n > 1)
    twice = sorted(i for i, n in wanted.items() if n > 1)
    problems += [f"collected but not run: {i}" for i in missing]
    problems += [f"run but not collected: {i}" for i in extra]
    problems += [f"run {times[i]} times: {i}" for i in repeated]
    problems += [f"collected {wanted[i]} times: {i}" for i in twice]
    if not ran:
        problems.append("no test ran")

    summary = ["## Offline regression", "",
               f"- Python {sys.version.split()[0]} on {sys.platform}",
               f"- Collected {len(collected)} test ids (unique {len(wanted)}) in {len(files)} files",
               f"- Ran {len(ran)} test ids (unique {len(times)})",
               f"- Not run {len(missing)}, not collected {len(extra)}, repeated {len(repeated)}",
               f"- Result: {'PASSED' if not problems else 'FAILED'}", "",
               "| File | Status | Ran | Failed | Skipped | Seconds |", "|---|---|---|---|---|---|", *lines]
    if problems:
        summary += ["", "### Problems", "", *[f"- {item}" for item in problems]]
    text = "\n".join(summary) + "\n"
    print("\n" + text, flush=True)
    target = os.environ.get("GITHUB_STEP_SUMMARY")
    if target:
        with open(target, "a", encoding="utf-8") as out:
            out.write(text)
    return 1 if problems else 0


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--child":
        sys.exit(child(sys.argv[2], sys.argv[3]))
    sys.exit(main())
