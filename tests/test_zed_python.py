import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from textwrap import dedent
import unittest
import venv


LAUNCHER = Path(__file__).resolve().parents[1] / "zed_python.py"


class ZedPythonTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="zed python ")
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name).resolve()
        self.worktree = self.folder / "Course $(false)"
        self.worktree.mkdir()
        self.lesson_dir = self.worktree / "Module & Exercises" / "Practice"
        self.lesson_dir.mkdir(parents=True)
        self.script = self.lesson_dir / "lesson 'sample'.py"
        self.script.write_text("import sys\nprint(sys.prefix)\n")

    def create_venv(self, directory, name=".venv"):
        environment = directory / name
        venv.EnvBuilder(symlinks=True, with_pip=False).create(environment)
        return environment

    def add_venv_module(self, environment):
        interpreter = environment / "bin" / "python"
        site_packages = subprocess.check_output(
            [interpreter, "-I", "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"],
            text=True,
            timeout=8,
        ).strip()
        (Path(site_packages) / "zed_test_package.py").write_text("label = 'from-venv'\n")

    def launch(self, mode="run", *, script=None, worktree=None, commands=""):
        env = os.environ.copy()
        env.pop("PYTHONHOME", None)
        env.pop("PYTHONPATH", None)
        env["ZED_FILE"] = str(self.script if script is None else script)
        env["ZED_WORKTREE_ROOT"] = str(self.worktree if worktree is None else worktree)
        if not env["ZED_WORKTREE_ROOT"]:
            del env["ZED_WORKTREE_ROOT"]
        return subprocess.run(
            [sys.executable, "-I", "-S", LAUNCHER, mode],
            cwd=self.folder,
            env=env,
            input=commands,
            capture_output=True,
            text=True,
            timeout=8,
        )

    def assert_prefix(self, result, expected):
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), str(expected))

    def test_run_uses_venv_and_preserves_direct_script_behavior(self):
        environment = self.create_venv(self.worktree)
        self.add_venv_module(environment)
        (self.lesson_dir / "neighbor.py").write_text("value = 'sibling'\n")
        self.script.write_text(dedent("""\
            import json
            import os
            import sys
            from neighbor import value
            from zed_test_package import label

            print(json.dumps([
                os.getcwd(), sys.argv, __file__, sys.executable, label, value, input(),
                sys.flags.isolated, sys.flags.no_site, sys.stdout.write_through,
            ]))
            print('ordinary stderr', file=sys.stderr)
            raise SystemExit(7)
        """))

        result = self.launch(commands="answer from stdin\n")

        self.assertEqual(result.returncode, 7, result.stderr)
        self.assertEqual(result.stderr, "ordinary stderr\n")
        self.assertEqual(json.loads(result.stdout), [
            str(self.lesson_dir), [str(self.script)], str(self.script),
            str(environment / "bin" / "python"), "from-venv", "sibling", "answer from stdin",
            0, 0, True,
        ])

    def test_step_uses_venv_package_and_existing_stepper(self):
        self.add_venv_module(self.create_venv(self.worktree))
        self.script.write_text(dedent("""\
            from zed_test_package import label

            value = input("Enter a value: ")
            print(label, value)
        """))

        result = self.launch("step", commands="r\nfixture-answer\nr\n")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("| Completed]", result.stdout)
        self.assertIn("\nfrom-venv fixture-answer\n", result.stdout)

    def test_nearest_venv_wins_and_dot_venv_precedes_venv_in_same_directory(self):
        self.create_venv(self.worktree)
        legacy = self.create_venv(self.lesson_dir.parent, "venv")
        (self.lesson_dir / ".venv").mkdir()
        self.assert_prefix(self.launch(), legacy)

        preferred = self.create_venv(self.lesson_dir.parent)
        self.assert_prefix(self.launch(), preferred)

    def test_worktree_boundary_preserves_the_launchers_python_fallback(self):
        self.create_venv(self.folder)
        self.script.write_text("import sys\nprint(sys.executable)\n")
        self.assert_prefix(self.launch(), sys.executable)

    def test_without_containing_directory_worktree_only_uses_lesson_directory(self):
        self.create_venv(self.worktree)
        unrelated = self.folder / "Unrelated"
        unrelated.mkdir()
        for worktree in ("", self.script, unrelated):
            with self.subTest(worktree=worktree):
                self.assert_prefix(self.launch(worktree=worktree), sys.prefix)

        local = self.create_venv(self.lesson_dir)
        for worktree in ("", self.script, unrelated):
            with self.subTest(worktree=worktree):
                self.assert_prefix(self.launch(worktree=worktree), local)

    def test_broken_nearer_marked_venv_is_reported(self):
        self.create_venv(self.worktree)
        broken = self.lesson_dir / ".venv"
        (broken / "bin").mkdir(parents=True)
        (broken / "pyvenv.cfg").write_text("home = /missing\n")
        python = broken / "bin" / "python"
        python.symlink_to(broken / "bin" / "missing")

        for mode in ("run", "step"):
            with self.subTest(mode=mode):
                result = self.launch(mode)
                self.assertEqual(result.returncode, 1)
                self.assertIn(f"needs an executable at {python}", result.stderr)
                self.assertEqual(result.stdout, "")

    def test_unsaved_or_non_python_file_is_reported(self):
        non_python = self.lesson_dir / "lesson.txt"
        non_python.touch()
        for script in ("", self.script.name, self.lesson_dir / "unsaved.py", non_python):
            with self.subTest(script=script):
                result = self.launch(script=script)
                self.assertEqual(result.returncode, 1)
                self.assertIn("Select and save a local .py file", result.stderr)


if __name__ == "__main__":
    unittest.main()
