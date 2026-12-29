"""Offline tests with disposable files only."""
import hashlib
import os
from pathlib import Path
import stat
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from lane_files import access, LIMIT


BODY = """# AUTH-01
- [AC-01] requirement 1 T1
- [AC-02] requirement 2 T2
- [EDIT] src/
- [EDIT] docs/
- [EDIT] AGENTS.md
- [LOCK] src/private/
- [LOCK] src/Locked.java
"""
STATE = dict(task="AUTH-01", criteria=BODY, mode="implement")


class LaneFiles(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="awr-lanes-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "worktree"
        self.root.mkdir()

    def put(self, rel, data=b"before"):
        target = self.root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return target

    def read(self, rel):
        return access(self.root, STATE, "read", {"path": rel})

    def write(self, rel, sha="NEW", text="after"):
        return access(self.root, STATE, "write", dict(path=rel, expected=sha, text=text))

    def ls(self, prefix=""):
        return access(self.root, STATE, "list", dict(prefix=prefix))

    def test_read_no_side_effect_and_create(self):
        path = "src/profiles/한글.java"
        ticket = self.read(path)
        self.assertEqual(ticket, dict(path=path, missing=True, sha256="NEW"))
        self.assertEqual(list(self.root.iterdir()), [])
        result = self.write(path, ticket["sha256"], "한글")
        self.assertEqual(result["sha256"], hashlib.sha256("한글".encode()).hexdigest())
        self.assertEqual(self.read(path)["text"], "한글")
        self.assertEqual(self.ls("src/")["files"], [path])
        self.assertEqual(self.ls("src"), self.ls("src/"))
        with self.assertRaises(ValueError):
            self.write(path)

    def test_preserve_crlf_and_bom(self):
        rel = "src/Main.java"
        path = self.put(rel, b"\xef\xbb\xbfhello\r\n")
        sha = self.read(rel)["sha256"]
        receipt = self.write(rel, sha, "one\ntwo\n")
        self.assertEqual(path.read_bytes(), b"\xef\xbb\xbfone\r\ntwo\r\n")
        self.assertEqual(receipt["sha256"], self.read(rel)["sha256"])

    def test_scope_and_test_files_are_read_only(self):
        for rel in ("lib/App.java", "src/Locked.java", "src/private/data.txt",
                    "src/test/App.java", "src/MeTest.java", "src/main.spec.ts",
                    "AGENTS.md", "docs/awr/AUTH-01.md"):
            self.put(rel)
            sha = self.read(rel)["sha256"]
            with self.subTest(path=rel), self.assertRaises(ValueError):
                self.write(rel, sha)
        with self.assertRaises(ValueError):
            self.write("src/PRIVATE/x.txt")
        with self.assertRaises(ValueError):
            self.write("src2/file.txt")

    def test_hidden_secret_metadata_and_other_contracts(self):
        for rel in (".git/HEAD", ".env", "src/.aws/file", "src/credentials.json",
                    "src/service_account.json", "src/server.pem", "src/id_rsa",
                    "src/secret.properties", "docs/awr/OTHER-01.md", "build/output.txt"):
            self.put(rel)
            with self.subTest(path=rel), self.assertRaises(ValueError):
                self.read(rel)
        self.put("docs/awr/AUTH-01.md")
        self.assertEqual(self.ls()["files"], ["docs/awr/AUTH-01.md"])

    def test_unsafe_names_and_unknown_fields(self):
        for path in ("../main.py", "src/../file", "/absolute", r"src\name", "src//a",
                     "C:/windows", "src/name:stream", "src/Aux.py", "src/x.", "src/CON",
                     "src/.x", "src/./file", "src/PROGRA~1/foo", "src/a\n.txt"):
            for op in (self.read, self.write, self.ls):
                with self.subTest(path=path, op=op), self.assertRaises(ValueError):
                    op(path)
        with self.assertRaises(ValueError):
            access(self.root, STATE, "list", {"prefix": "", "root": "x"})
        self.assertEqual(list(self.root.iterdir()), [])

    def test_size_binary_and_content_filter(self):
        for data in (b"x"* (LIMIT + 1), b"\x00", b"\xff", b"password=example-untrusted-value"):
            self.put("src/file", data)
            with self.assertRaises(ValueError) as err:
                self.read("src/file")
            self.assertNotIn("example-untrusted-value", str(err.exception))
        for text in ("x" * (LIMIT + 1), "\x00", "password=example-untrusted-value"):
            with self.assertRaises(ValueError):
                self.write("src/new/path", text=text)
        self.assertFalse((self.root / "src/new").exists())

    def test_hash_mismatch_leaves_external_edits(self):
        rel = "src/Main.java"
        path = self.put(rel)
        sha = self.read(rel)["sha256"]
        path.write_bytes(b"concurrent update")
        with self.assertRaises(ValueError):
            self.write(rel, sha)
        self.assertEqual(path.read_bytes(), b"concurrent update")

    def test_change_during_temporary_write_preserves_original_and_cleans_up(self):
        rel = "src/Main.java"
        path = self.put(rel)
        sha = self.read(rel)["sha256"]
        with patch("lane_files.os.fsync", side_effect=lambda fd: path.write_bytes(b"newer")):
            with self.assertRaises(ValueError):
                self.write(rel, sha)
        self.assertEqual(path.read_bytes(), b"newer")
        self.assertEqual(list(path.parent.iterdir()), [path])

    def test_hardlink_and_reparse_point(self):
        path = self.put("src/one")
        target = self.root / "src/two"
        try:
            os.link(path, target)
            self.assertEqual(self.ls()["files"], [])
        except PermissionError:
            # Windows sandbox prohibits hardlink creation. Emulate its lstat metadata.
            target.write_bytes(path.read_bytes())
        actual = Path.lstat
        def hardlinked(p):
            info = actual(p)
            if p.name in {"one", "two"}:
                return SimpleNamespace(st_mode=stat.S_IFREG, st_nlink=2)
            return info
        with patch.object(Path, "lstat", hardlinked):
            with self.assertRaises(ValueError):
                self.read("src/one")
            with self.assertRaises(ValueError):
                self.write("src/two")
            self.assertEqual(self.ls()["files"], [])
        fake = SimpleNamespace(st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
        with patch.object(Path, "lstat", return_value=fake), self.assertRaises(ValueError):
            self.write("src/x")

    def test_directory_link_and_file_link(self):
        outside = self.root.parent / "other"
        outside.mkdir()
        (outside / "file").write_bytes(b"outside")
        (self.root / "src").mkdir()
        try:
            (self.root / "src/linked").symlink_to(outside, target_is_directory=True)
            (self.root / "src/file").symlink_to(outside / "file")
        except OSError:
            # Exercise the same refusal with synthetic link metadata on restricted hosts.
            (self.root / "src/linked").mkdir(exist_ok=True)
            (self.root / "src/file").touch(exist_ok=True)
        actual = Path.lstat
        def linked(p):
            info = actual(p)
            if p.name in {"linked", "file"} and not stat.S_ISLNK(info.st_mode):
                return SimpleNamespace(st_mode=stat.S_IFLNK)
            return info
        with patch.object(Path, "lstat", linked):
            for path in ("src/linked/file", "src/file"):
                with self.assertRaises(ValueError):
                    self.read(path)
                with self.assertRaises(ValueError):
                    self.write(path)
            self.assertEqual(self.ls()["files"], [])
        self.assertEqual((outside / "file").read_bytes(), b"outside")

    def test_listing_is_bounded(self):
        for i in range(201):
            self.put(f"src/files/{i}.py")
        data = self.ls("src/")
        self.assertEqual(len(data["files"]), 200)
        self.assertTrue(data["truncated"])
