"""Offline contract analysis, including schedule quality and fail-closed inputs."""
import json
import unittest
from itertools import permutations

from dependencies import analyze, waiting


A, B, C, D = "AA-01", "BB-01", "CC-01", "DD-01"


def spec(path, depends=("NONE",), extra=""):
    return ("# 공개 기준\n- [AC-01] 정상 입력 T1\n- [AC-02] 회귀 T2\n"
            f"- [EDIT] {path}\n" +
            "".join(f"- [DEPENDS] {task}\n" for task in depends) + extra)


class Dependencies(unittest.TestCase):
    def test_independent_pair_and_shared_read(self):
        result = analyze({A: spec("src/api/", extra="- [READ] common/config.py"),
                          B: spec("src/api2/", extra="- [LOCK] common/")})
        self.assertEqual(result, {"waves": [[A, B]], "dependencies": {A: [], B: []},
                                  "conflicts": [], "can_parallel": True})
        self.assertEqual(result, json.loads(json.dumps(result)))

    def test_prerequisites_keep_explicit_direction(self):
        result = analyze({A: spec("a", (D, C)), B: spec("b", (D,)),
                          C: spec("c", (D,)), D: spec("d")})
        self.assertEqual(result["dependencies"][A], [C, D])
        self.assertEqual(result["waves"], [[D], [B, C], [A]])
        self.assertFalse(result["can_parallel"])
        result = analyze({A: spec("abc", (B,)), B: spec("abc")})
        self.assertEqual(result["waves"], [[B], [A]])
        self.assertTrue(result["conflicts"])

    def test_write_scope_in_both_directions(self):
        for x, y in (("a/", "A/b"), ("lib/a.py", "LIB/"), ("a", "A"), ("Foo", "foo/Bar"),
                     ("src/한글", "src/한글"), ("x/s/", "x/s/")):
            with self.subTest(x=x, y=y):
                plan = analyze({A: spec(x), B: spec(y)})
                self.assertEqual(plan["waves"], [[A], [B]])
                self.assertIn(A, plan["conflicts"][0])
                self.assertIn(B, plan["conflicts"][0])
                self.assertFalse(plan["can_parallel"])

    def test_write_against_read_or_protected(self):
        for tag in ["READ", "LOCK"]:
            one = spec("src/main/", extra="- [EDIT] docs/extra.md")
            two = spec("b", extra=f"- [{tag}] src/Main/X.java\n- [{tag}] z")
            for left, right in ((one, two), (two, one)):
                result = analyze({A: left, B: right})
                self.assertFalse(result["can_parallel"])
                self.assertIn("src/main", result["conflicts"][0])

    def test_matching_resource_is_case_insensitive_but_not_prefix(self):
        base = spec("x", extra="- [RESOURCE] db:Members\n- [RESOURCE] api:/me")
        for token, expected in (("DB:members", False), ("API:/me", False), ("api:/me2", True)):
            result = analyze({A: base, B: spec("y", extra="- [RESOURCE] " + token)})
            self.assertEqual(result["can_parallel"], expected)
            if not expected:
                self.assertIn(token.casefold(), result["conflicts"][0])

    def test_maximal_pairs_avoid_trapping_last_two(self):
        items = [(A, spec("a")), (B, spec("b")), (C, spec("c")), (D, spec("c"))]
        for order in permutations(items):
            plan = analyze(dict(order))
            self.assertEqual(plan["waves"], [[A, C], [B, D]])
            self.assertFalse(plan["can_parallel"])

    def test_two_workers_max_and_every_task_once(self):
        values = {f"AB-{n:02}": spec(f"pkg/{n}/") for n in range(12)}
        plan = analyze(values)
        self.assertEqual(len(plan["waves"]), 6)
        self.assertTrue(all(len(g) == 2 for g in plan["waves"]))
        self.assertEqual([t for group in plan["waves"] for t in group], sorted(values))
        self.assertFalse(plan["can_parallel"])

    def test_invalid_selection_or_document(self):
        for bad in [None, [], {}, {A: spec("a")}, {A: None, B: spec("b")},
                    {A: spec("x"), "../tests": spec("y")}, {A: "missing", B: spec("b")},
                    {f"AB-{n}": spec(f"path/{n}") for n in range(13)}]:
            with self.subTest(value=bad), self.assertRaises(ValueError):
                analyze(bad)

    def test_ambiguous_and_missing_dependencies_rejected(self):
        for deps in ((), ("NONE", B), ("NONE", "NONE"), (C,), (B, B), ("",),
                     (A,), ("none",), ("B-01",), ("BB-01,CC-01",)):
            with self.subTest(deps=deps), self.assertRaises(ValueError):
                analyze({A: spec("a", deps), B: spec("b")})

    def test_malformed_extra_lines_rejected(self):
        for bad in ("- [READ] ../lib", "- [READ] /absolute", "- [READ] src//file", "- [READ] .",
                    "- [READ] name/*", "- [RESOURCE] ", "- [resource] db:x", "- [READ] x y",
                    "- [RESOURCE] foo,bar", "- [DEPENDS]  BB-01", " - [DEPENDS] BB-01",
                    "- [DEPENDS]BB-01", "- [DEPENDS BB-01", "- [DEPAND] BB-01", "- [LOCK] x/../y"):
            with self.subTest(line=bad), self.assertRaises(ValueError):
                analyze({A: spec("a", extra=bad), B: spec("b")})

    def test_cycle_even_after_independent_tasks(self):
        with self.assertRaisesRegex(ValueError, "순환"):
            analyze({A: spec("a", (B,)), B: spec("b", (C,)), C: spec("c", (A,)), D: spec("d")})

    def test_limit_three_fills_a_wave_only_with_compatible_tasks(self):
        four = [(A, spec("a")), (B, spec("b")), (C, spec("c")), (D, spec("d"))]
        for order in permutations(four):
            self.assertEqual(analyze(dict(order), 3)["waves"], [[A, B, C], [D]])
        self.assertEqual(analyze(dict(four[:3]), 3, least=1), {
            "waves": [[A, B, C]], "dependencies": {A: [], B: [], C: []}, "conflicts": [], "can_parallel": True})
        self.assertEqual(analyze(dict(four), 2)["waves"], [[A, B], [C, D]])
        self.assertEqual(analyze(dict(four), 1)["waves"], [[A], [B], [C], [D]])
        self.assertEqual(analyze(dict(four)), analyze(dict(four), 2))  # The earlier pair planning is unchanged.
        self.assertEqual(waiting(dict(four), 3), {D: [dict(
            kind="capacity", detail="충돌 없음 — 동시 구현 상한 3건이 차서 다음 묶음으로 대기")]})
        self.assertEqual(analyze({A: spec("a")}, 3, least=1)["waves"], [[A]])
        for bad in (0, 4, "3", True, None):
            with self.subTest(limit=bad), self.assertRaises(ValueError):
                analyze(dict(four), bad)

    def test_exclusive_resource_separates_only_the_two_that_share_it(self):
        items = [(A, spec("a")), (B, spec("b", extra="- [RESOURCE] db:users")),
                 (C, spec("c", extra="- [RESOURCE] db:users"))]
        for order in permutations(items):
            values = dict(order)
            self.assertEqual(analyze(values, 3)["waves"], [[A, B], [C]])
            why = waiting(values, 3)
            self.assertEqual(list(why), [C])
            self.assertEqual(why[C][0]["kind"], "conflict")
            self.assertIn("공유 자원 db:users", why[C][0]["detail"])

    def test_every_pair_of_a_wave_is_checked(self):
        # A and C are compatible, and so are A and B. B and C are not, so the three never share a wave.
        values = {A: spec("a"), B: spec("src/x/"), C: spec("src/x/y.py"), D: spec("d", extra="- [READ] src/x/y.py")}
        self.assertEqual(analyze(values, 3)["waves"], [[A, B], [C], [D]])
        kinds = {t: [r["kind"] for r in why] for t, why in waiting(values, 3).items()}
        self.assertEqual(kinds, {C: ["conflict"], D: ["conflict"]})
        shared = {A: spec("a", extra="- [READ] lib/common.py"), B: spec("b", extra="- [READ] lib/common.py"),
                  C: spec("c", extra="- [READ] lib/common.py")}
        self.assertEqual(analyze(shared, 3)["waves"], [[A, B, C]])  # Reading the same file is not a conflict.

    def test_task_that_needs_all_three_waits_and_finished_tasks_satisfy_it(self):
        values = {A: spec("a"), B: spec("b"), C: spec("c"), D: spec("d", (A, B, C))}
        self.assertEqual(analyze(values, 3)["waves"], [[A, B, C], [D]])
        self.assertEqual(waiting(values, 3)[D], [dict(kind="dependency", detail=f"선행 작업 미완료 — {A}, {B}, {C}")])
        only = {D: values[D]}
        self.assertEqual(analyze(only, 3, done=[A, B, C], least=1)["waves"], [[D]])
        for done in ([], [A, B]):
            with self.subTest(done=done), self.assertRaisesRegex(ValueError, "목록에 없습니다"):
                analyze(only, 3, done=done, least=1)
        with self.assertRaisesRegex(ValueError, "순환"):
            analyze({A: spec("a", (B,)), B: spec("b", (A,)), C: spec("c")}, 3)
        with self.assertRaisesRegex(ValueError, "자기 자신"):
            analyze({A: spec("a", (A,)), B: spec("b")}, 3)

    def test_crlf_contracts(self):
        self.assertTrue(analyze({A: spec("a/").replace("\n", "\r\n"), B: spec("b/")})["can_parallel"])
