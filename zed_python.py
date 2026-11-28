"""Launch a saved Python file from a manually started Zed task."""

import os
from pathlib import Path
import sys


def active_script():
    script = Path(os.environ.get("ZED_FILE", ""))
    if not script.is_absolute() or script.suffix != ".py" or not script.is_file():
        raise ValueError("Select and save a local .py file in Zed first.")
    return script


def select_python(directory):
    directory = directory.resolve()
    worktree = Path(os.environ.get("ZED_WORKTREE_ROOT", ""))
    root = worktree.resolve() if worktree.is_absolute() and worktree.is_dir() else directory
    if not directory.is_relative_to(root):
        root = directory

    while True:
        for name in (".venv", "venv"):
            environment = directory / name
            marker = environment / "pyvenv.cfg"
            if not os.path.lexists(marker):
                continue
            if not marker.is_file() or not os.access(marker, os.R_OK):
                raise ValueError(f"Cannot read the virtual environment marker at {marker}.")

            interpreter = environment / "bin" / "python"
            if not interpreter.is_file() or not os.access(interpreter, os.X_OK):
                raise ValueError(f"Virtual environment {environment} needs an executable at {interpreter}.")
            # Python uses the launcher path to find pyvenv.cfg. Keep the symlink.
            return str(interpreter)

        if directory == root:
            return sys.executable
        directory = directory.parent


def main():
    if sys.argv[1:] not in (["run"], ["step"]):
        print("Usage: zed_python.py {run|step}", file=sys.stderr)
        return 2

    try:
        script = active_script()
        interpreter = select_python(script.parent)
        os.chdir(script.parent)
        arguments = [interpreter, "-u"]
        if sys.argv[1] == "step":
            arguments.append(str(Path(__file__).with_name("step_lesson.py")))
        arguments.append(str(script))
        os.execv(interpreter, arguments)
    except (OSError, ValueError) as exc:
        print(f"Zed Python: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
