"""Do not open a real GUI or create a live AI conversation."""
import contextlib
import io
from pathlib import Path
from subprocess import CompletedProcess
import sys
from unittest import TestCase
from unittest.mock import patch

import launch


class Launch(TestCase):
    def test_choose_once_opens_a_single_manager(self):
        folder = Path.cwd()
        with patch.object(sys, "argv", ["launch.py", "--pick"]), \
                patch("launch.choose", return_value=str(folder)), \
                patch("launch.shutil.which", side_effect=lambda command: command), \
                patch("launch.subprocess.run", side_effect=[
                    CompletedProcess([], 0, str(folder).encode()), CompletedProcess([], 0)]) as run, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(launch.main(), 0)
        self.assertEqual(run.call_count, 2)
        args = run.call_args.args[0]
        self.assertEqual(args[1:], ["--plugin-dir", str(Path(launch.__file__).resolve().parent),
                                    "--agent", "awr:manager"])
        self.assertEqual(run.call_args.kwargs["cwd"], folder.resolve())

    def test_folder_cancellation_never_starts_claude(self):
        with patch.object(sys, "argv", ["launch.py", "--pick"]), \
                patch("launch.choose", return_value=""), patch("launch.subprocess.run") as run:
            self.assertEqual(launch.main(), 0)
            run.assert_not_called()
