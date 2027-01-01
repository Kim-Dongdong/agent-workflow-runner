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

CI runs the files in several jobs at once to shorten the wait:

    python -B tools/ci_regression.py --shard 2/4 --report shard-2-of-4.json
    python -B tools/ci_regression.py --verify reports --shards 4

A shard runs its share of the files and writes what happened to a report. The verification
collects every test id again, reads the reports of all shards and applies the same comparison
to them together. A shard that is missing, reported twice, ran other files than its share, came
from another commit or had a problem fails the verification, as does a test that no shard ran.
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
REPORT = "shard-{}-of-{}.json"

# Seconds each file took on the Windows runner (run 52696296637). They only balance the shards:
# a wrong or missing number makes one shard slower and changes nothing about what is checked.
WEIGHTS = {
    "test_feature_fix.py": 314, "test_feature_view.py": 263, "test_feature.py": 204,
    "test_parallel.py": 141, "test_feature_view_fix.py": 139, "test_short_path.py": 110,
    "test_baseline_fix.py": 77, "test_feature_view_wire.py": 68, "test_feature_wire.py": 46,
    "test_workflow.py": 34, "test_parallel_wire.py": 23, "test_integration.py": 15,
    "test_local_commit.py": 6, "test_conversation.py": 3, "test_approval.py": 1,
    "test_assessment.py": 1, "test_ci_gate.py": 1, "test_dependencies.py": 1, "test_lane_files.py": 1,
    "test_launch.py": 10, "test_mcp_wire.py": 1, "test_provider.py": 1,
    # Added later, timed on a local Windows machine.
    "test_check_launch.py": 290, "test_check_runner.py": 1, "test_programs.py": 2,
    "test_settings.py": 75,
    "test_settings_tool.py": 90,
    "test_diagnosis.py": 40,
    "test_candidates.py": 25,
    "test_check_count.py": 80,
}
WEIGHT = 30  # For a file that is not listed above, such as a new one.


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


def partition(files, count):
    """Split the files into `count` shares of similar running time. The same input gives the same shares."""
    shares, loads = [[] for _ in range(count)], [0] * count
    for name in sorted(files, key=lambda item: (-WEIGHTS.get(item, WEIGHT), item)):
        index = min(range(count), key=lambda i: (loads[i], i))
        shares[index].append(name)
        loads[index] += WEIGHTS.get(name, WEIGHT)
    return [sorted(share) for share in shares]


def collect(files):
    """The ids of the tests in these files, and a problem for each file that could not be loaded."""
    collected = []
    for name in files:
        collected += ids(unittest.defaultTestLoader.discover(TESTS, pattern=name))
    return collected, [f"could not be loaded: {i}" for i in sorted(collected) if i.startswith("unittest.loader.")]


def execute(files):
    """Run each file in its own process. Returns the ids that started, the table rows and the problems."""
    ran, lines, problems = [], [], []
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
    return ran, lines, problems


def compare(collected, ran):
    """Every collected id ran exactly once and nothing else ran. Returns the problems and the counts."""
    times, wanted = collections.Counter(ran), collections.Counter(collected)
    missing = sorted(set(wanted) - set(times))
    extra = sorted(set(times) - set(wanted))
    repeated = sorted(i for i, n in times.items() if n > 1)
    twice = sorted(i for i, n in wanted.items() if n > 1)
    problems = [f"collected but not run: {i}" for i in missing]
    problems += [f"run but not collected: {i}" for i in extra]
    problems += [f"run {times[i]} times: {i}" for i in repeated]
    problems += [f"collected {wanted[i]} times: {i}" for i in twice]
    if not ran:
        problems.append("no test ran")
    counts = [f"- Collected {len(collected)} test ids (unique {len(wanted)})",
              f"- Ran {len(ran)} test ids (unique {len(times)})",
              f"- Not run {len(missing)}, not collected {len(extra)}, repeated {len(repeated)}"]
    return problems, counts


def finish(title, notes, counts, files, lines, problems):
    """Print the summary, add it to the job summary on GitHub and return the exit code."""
    summary = [f"## {title}", "", f"- Python {sys.version.split()[0]} on {sys.platform}", *notes,
               f"{counts[0]} in {files} files", *counts[1:],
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


def run(args, files):
    """Run the files here: all of them, the ones named with --only, or one shard."""
    problems, notes = [], []
    count, bad = syntax()
    print(f"syntax: {count} Python files compiled, {len(bad)} with errors", flush=True)
    problems += [f"syntax error: {item}" for item in bad]

    if args.only:
        problems += [f"no such test file: {name}" for name in sorted(set(args.only) - set(files))]
        files = [name for name in files if name in args.only]
    if args.shard:
        index, total = args.shard
        files = partition(files, total)[index - 1]
        notes.append(f"- Shard {index} of {total}: {', '.join(files) or 'no file'}")
        print(f"shard {index}/{total}: {' '.join(files)}", flush=True)

    collected, broken = collect(files)
    problems += broken
    print(f"collected: {len(collected)} tests in {len(files)} files", flush=True)
    began = time.time()
    ran, lines, failed = execute(files)
    wrong, counts = compare(collected, ran)
    problems += failed + wrong

    if args.report:
        index, total = args.shard
        Path(args.report).write_text(json.dumps(dict(
            shard=index, of=total, sha=os.environ.get("GITHUB_SHA"), python=sys.version.split()[0],
            platform=sys.platform, files=files, collected=collected, ran=ran, lines=lines,
            problems=problems, seconds=round(time.time() - began)), indent=1), encoding="utf-8")
    return finish("Offline regression", notes, counts, len(files), lines, problems)


def verify(args, files):
    """Put the reports of all shards together and apply the comparison to the whole suite."""
    total, problems, notes, lines, ran = args.shards, [], [], [], []
    shares = partition(files, total)
    collected, broken = collect(files)
    problems += broken
    print(f"collected: {len(collected)} tests in {len(files)} files", flush=True)

    result = os.environ.get("SHARD_JOBS_RESULT")
    if result not in (None, "success"):
        problems.append(f"the shard jobs ended with '{result}'")
    sha, seen = os.environ.get("GITHUB_SHA"), 0
    for index in range(1, total + 1):
        label = f"shard {index}/{total}"
        found = sorted(Path(args.verify).rglob(REPORT.format(index, total)))
        if len(found) != 1:
            problems.append(f"{label}: {len(found)} reports found, 1 expected")
            notes.append(f"- Shard {index} of {total}: {'no report' if not found else 'more than one report'}")
            continue
        try:
            got = json.loads(found[0].read_text(encoding="utf-8"))
            own = [got[key] for key in ("shard", "of", "sha", "files", "ran", "lines", "problems", "seconds")]
        except (ValueError, KeyError, TypeError) as exc:
            problems.append(f"{label}: the report could not be read ({type(exc).__name__}: {exc})")
            notes.append(f"- Shard {index} of {total}: unreadable report")
            continue
        seen += 1
        if own[:2] != [index, total]:
            problems.append(f"{label}: the report says shard {own[0]}/{own[1]}")
        if sha and own[2] != sha:
            problems.append(f"{label}: the report is for commit {own[2]}, not {sha}")
        if own[3] != shares[index - 1]:
            problems.append(f"{label}: ran {own[3]}, its share is {shares[index - 1]}")
        problems += [f"{label}: {item}" for item in own[6]]
        ran += own[4]
        lines += own[5]
        notes.append(f"- Shard {index} of {total}: {len(own[3])} files, {len(own[4])} tests, {own[7]} s, "
                     f"{'ok' if not own[6] else 'FAILED'}")
    notes.insert(0, f"- Shards reported: {seen} of {total}")

    wrong, counts = compare(collected, ran)
    return finish("Offline regression", notes, counts, len(files), sorted(lines), problems + wrong)


def shard(text):
    """'2/4' as (2, 4)."""
    try:
        index, total = (int(part) for part in text.split("/"))
    except ValueError:
        raise argparse.ArgumentTypeError("write it as INDEX/TOTAL, for example 2/4")
    if not 1 <= index <= total:
        raise argparse.ArgumentTypeError("INDEX is between 1 and TOTAL")
    return index, total


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--only", action="append", default=[], metavar="FILE",
                        help="run only this test file (repeatable); the comparison covers these files")
    parser.add_argument("--shard", type=shard, metavar="INDEX/TOTAL",
                        help="run only this share of the test files; the comparison covers that share")
    parser.add_argument("--report", metavar="PATH", help="with --shard: write what happened to this file")
    parser.add_argument("--verify", metavar="DIR",
                        help="run nothing; compare the shard reports under DIR with every collected test id")
    parser.add_argument("--shards", type=int, metavar="TOTAL", help="with --verify: how many shards there are")
    args = parser.parse_args()
    if args.shard and args.only:
        parser.error("--shard and --only cannot be used together")
    if args.report and not args.shard:
        parser.error("--report needs --shard")
    if args.verify and (args.shard or args.only or not args.shards or args.shards < 1):
        parser.error("--verify needs --shards TOTAL and takes neither --shard nor --only")
    if args.shards and not args.verify:
        parser.error("--shards needs --verify")
    for name in ("report", "verify"):  # Paths are given from where the command was started.
        if getattr(args, name):
            setattr(args, name, str(Path(getattr(args, name)).resolve()))
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    files = sorted(p.name for p in Path(TESTS).glob(PATTERN))
    return verify(args, files) if args.verify else run(args, files)


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--child":
        sys.exit(child(sys.argv[2], sys.argv[3]))
    sys.exit(main())
