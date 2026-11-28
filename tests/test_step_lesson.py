"""Exercise the stepper with synthetic programs in temporary directories."""
import builtins
import contextlib
import importlib.util
import io
import os
from pathlib import Path
import re
import select
import signal
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
STEPPER = ROOT / "step_lesson.py"
SPEC = importlib.util.spec_from_file_location("lesson_stepper_under_test", STEPPER)
helper = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = helper
SPEC.loader.exec_module(helper)
OBJECT_PREVIEW_DEPS = all(importlib.util.find_spec(name) is not None for name in ("requests", "bs4"))


def terminal_screen(raw, rows, columns):
    """Small VT screen reader for the cursor/erase commands curses emits."""
    grid = [[" "] * columns for _ in range(rows)]
    x = y = 0
    scroll_top, scroll_bottom = 0, rows - 1
    text = raw.decode("utf-8", "replace")
    i = 0
    def clear_line(start, end):
        grid[y][max(0, start):min(columns, end)] = [" "] * max(0, min(columns, end) - max(0, start))
    while i < len(text):
        char = text[i]
        if char == "\x1b":
            match = re.match(r"\x1b\[([0-9;?]*)([ -/]*)([@-~])", text[i:])
            if match:
                params, _, command = match.groups()
                values = [int(value) if value else 0 for value in params.lstrip("?").split(";")]
                n = values[0] or 1
                if command in ("H", "f"):
                    y, x = n - 1, (values[1] or 1) - 1 if len(values) > 1 else 0
                elif command == "A": y -= n
                elif command == "B": y += n
                elif command == "C": x += n
                elif command == "D": x -= n
                elif command == "G": x = n - 1
                elif command == "d": y = n - 1
                elif command == "r":
                    scroll_top = n - 1
                    scroll_bottom = (values[1] if len(values) > 1 and values[1] else rows) - 1
                    x = y = 0
                elif command == "J":
                    if values[0] in (2, 3):
                        grid = [[" "] * columns for _ in range(rows)]
                    elif values[0] == 0:
                        clear_line(x, columns)
                        for row in range(y + 1, rows): grid[row] = [" "] * columns
                elif command == "K":
                    clear_line(0 if values[0] in (1, 2) else x, x + 1 if values[0] == 1 else columns)
                elif command == "L":
                    for _ in range(n):
                        del grid[scroll_bottom]
                        grid.insert(y, [" "] * columns)
                elif command == "M":
                    for _ in range(n):
                        del grid[y]
                        grid.insert(scroll_bottom, [" "] * columns)
                elif command == "S":
                    for _ in range(n):
                        del grid[scroll_top]
                        grid.insert(scroll_bottom, [" "] * columns)
                elif command == "T":
                    for _ in range(n):
                        del grid[scroll_bottom]
                        grid.insert(scroll_top, [" "] * columns)
                elif command == "X": clear_line(x, x + n)
                elif command == "P": grid[y] = (grid[y][:x] + grid[y][x + n:] + [" "] * n)[:columns]
                elif command == "@": grid[y] = (grid[y][:x] + [" "] * n + grid[y][x:])[:columns]
                y, x = min(rows - 1, max(0, y)), min(columns - 1, max(0, x))
                i += len(match.group())
                continue
            if text[i:i + 2] == "\x1bM":
                if y == scroll_top:
                    del grid[scroll_bottom]
                    grid.insert(scroll_top, [" "] * columns)
                else:
                    y = max(0, y - 1)
            if i + 1 < len(text) and text[i + 1] in "()":
                i += 3
            else:
                i += 2
            continue
        if char == "\r": x = 0
        elif char == "\n":
            if y == scroll_bottom:
                del grid[scroll_top]
                grid.insert(scroll_bottom, [" "] * columns)
            else:
                y = min(rows - 1, y + 1)
        elif char == "\b": x = max(0, x - 1)
        elif char.isprintable():
            grid[y][x] = char
            x += 1
            if x >= columns:
                x = 0
                y = min(rows - 1, y + 1)
        i += 1
    return "\n".join("".join(row).rstrip() for row in grid)


class Terminal:
    def __init__(self, script, rows=16, columns=110, memory=False, runtime=None):
        import fcntl
        import pty
        import struct
        import termios
        self.rows, self.columns, self.raw = rows, columns, b""
        self.master, slave = pty.openpty()
        self.slave = slave
        self.termios = termios
        self.original = termios.tcgetattr(slave)
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", rows, columns, 0, 0))
        self.runtime = Path(runtime) if runtime is not None else script.parent / "runtime"
        env = dict(os.environ, TERM="xterm-256color", ZED_PYTHON_STEPPER_RUNTIME_DIR=str(self.runtime))
        arguments = ["--memory-view"] if memory else [str(script)]
        self.process = subprocess.Popen([sys.executable, "-u", str(STEPPER)] + arguments,
                                        stdin=slave, stdout=slave, stderr=slave,
                                        cwd=str(script.parent), env=env, close_fds=True)

    @property
    def screen(self):
        return terminal_screen(self.raw, self.rows, self.columns)

    def wait_for(self, text):
        deadline = time.monotonic() + 6
        def matches():
            if callable(text):
                return bool(text(self.screen))
            return bool(text.search(self.screen)) if hasattr(text, "search") else text in self.screen
        while not matches():
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([self.master], [], [], remaining)[0]:
                raise AssertionError("Timed out waiting for %r:\n%s" % (text, self.screen))
            self.raw += os.read(self.master, 65536)
        # Read the rest of the same curses refresh before inspecting cells.
        while select.select([self.master], [], [], 0.03)[0]:
            self.raw += os.read(self.master, 65536)
        return self.screen

    def wait_step(self, number, line=None):
        location = r" \| Line %s" % line if line is not None else ""
        return self.wait_for(re.compile(r"Step %s/(?:[0-9]+|Input needed)%s" % (number, location)))

    def resize(self, rows, columns):
        import fcntl
        import struct
        self.rows, self.columns = rows, columns
        self.raw = b""
        fcntl.ioctl(self.slave, self.termios.TIOCSWINSZ, struct.pack("HHHH", rows, columns, 0, 0))
        self.process.send_signal(signal.SIGWINCH)

    def wait_exit(self, timeout=5):
        deadline = time.monotonic() + timeout
        while self.process.poll() is None:
            if time.monotonic() >= deadline:
                raise AssertionError("Terminal did not exit: " + self.screen)
            if select.select([self.master], [], [], 0.03)[0]:
                self.raw += os.read(self.master, 65536)
        return self.process.returncode

    def send(self, text):
        os.write(self.master, text.encode())

    def assert_restored(self, test):
        actual = self.termios.tcgetattr(self.slave)
        expected = list(self.original)
        # macOS adds PENDIN when canonical input resumes; even tcsetattr
        # cannot clear this kernel reinput marker. Check every mode flag.
        pending = getattr(self.termios, "PENDIN", 0)
        actual[3] &= ~pending
        expected[3] &= ~pending
        test.assertEqual(actual, expected)

    def close(self):
        if self.process.poll() is None:
            self.process.kill()
            self.process.wait(timeout=3)
        os.close(self.master)
        os.close(self.slave)


class StepperTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="lesson stepper ")
        self.addCleanup(self.directory.cleanup)
        self.folder = Path(self.directory.name)

    def fixture(self, source):
        path = self.folder / "lesson with spaces.py"
        path.write_text(source)
        return path

    def run_fixture(self, source, commands="\n" * 50, arguments=()):
        path = self.fixture(source)
        return subprocess.run([sys.executable, "-u", str(STEPPER), str(path)] + list(arguments),
                              cwd=self.folder, input=commands, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=8)

    def test_loop_before_line_and_bound_variables(self):
        result = self.run_fixture("total = 0\nfor n in range(2):\n    total += n\nprint(total)\n")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(result.stdout.count(" | Line "), 7)
        self.assertEqual(result.stdout.count(".py:3 (global)"), 2)
        first = result.stdout.split("[STEP COMMAND]", 1)[0]
        self.assertIn("(no variables)", first)
        self.assertNotIn("\ntotal =", first)
        self.assertNotIn("n =", first)
        self.assertIn("total = 1", result.stdout)
        self.assertIn("| Completed]", result.stdout)

    def test_function_scope_and_result_with_function_bindings_and_hidden_modules(self):
        result = self.run_fixture("import math\nouter = 10\ndef add(amount):\n    local = outer + amount\n    return local\nresult = add(3)\n")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("(add)", result.stdout)
        self.assertIn("amount = 3", result.stdout)
        self.assertIn("local = 13", result.stdout)
        self.assertIn("add returned 13", result.stdout)
        self.assertIn("result = 13", result.stdout)
        self.assertNotIn("math =", result.stdout)
        self.assertIn("Functions\n  add", result.stdout)

    def test_input_q_r_b_are_data_in_step_and_run_modes(self):
        for value in ("q", "r", "b"):
            for command in ("\n", "r\n"):
                result = self.run_fixture("value = input('Data: ')\nprint('received:', value)\n", command + value + "\n\n")
                self.assertEqual(result.returncode, 0, result.stdout)
                self.assertIn("received: " + value, result.stdout)
                self.assertIn("| Completed]", result.stdout)

    def test_quit_eof_and_run(self):
        for command in ("q\n", ""):
            result = self.run_fixture("print('MUST NOT EXECUTE')\n", command)
            self.assertEqual(result.returncode, 0)
            self.assertIn("Step 0/1", result.stdout)
            self.assertNotIn("\nMUST NOT EXECUTE\n", result.stdout)
        result = self.run_fixture("x=0\nfor n in range(4):\n    x+=n\n", "r\n")
        self.assertEqual(result.stdout.count("[STEP COMMAND]"), 1)
        self.assertIn("x = 6", result.stdout)

    def test_exception_syntax_and_system_exit(self):
        result = self.run_fixture("x=4\ny=1/0\n")
        self.assertEqual(result.returncode, 1)
        self.assertIn("ZeroDivisionError", result.stdout)
        self.assertIn('lesson with spaces.py", line 2', result.stdout)
        self.assertNotIn('step_lesson.py", line', result.stdout)
        self.assertIn("x = 4", result.stdout)
        result = self.run_fixture("if\n")
        self.assertIn("^", result.stdout)
        for expression, status in (("None", 0), ("7", 7), ("'bye'", 1)):
            result = self.run_fixture("raise SystemExit(%s)\n" % expression, "r\n")
            self.assertEqual(result.returncode, status)
            self.assertIn("Exited (%s)" % status, result.stdout)

    def test_paths_main_argv_and_callback(self):
        (self.folder / "neighbor.py").write_text("def call(f):\n    return f(4)\n")
        result = self.run_fixture("import sys\nimport __main__\nimport neighbor\ndef callback(n):\n    return n+1\nanswer=neighbor.call(callback)\nprint(sys.argv[1:])\nprint(__main__.__file__ == __file__)\n", arguments=("hello there",))
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("['hello there']", result.stdout)
        self.assertIn("True", result.stdout)
        self.assertIn("(callback)", result.stdout)
        self.assertIn("n = 4", result.stdout)
        self.assertNotIn("neighbor.py:", result.stdout)

    def test_frozen_values_history_bounds_and_output_concatenation(self):
        session = helper.Session("test.py", "items=[]\nitems.append(1)\n")
        items = []
        first = session.capture({"items": items})
        items.append(1)
        session.write("5050")
        session.capture({"items": items})
        session.write("5050")
        self.assertEqual(first.globals, (("items", "[]"),))
        self.assertEqual(first.transcript, "")
        self.assertEqual(session.transcript, "50505050")
        session.move(-1)
        self.assertIs(session.current, first)
        for _ in range(helper.MAX_HISTORY + 2):
            session.capture({"items": items})
        self.assertEqual(len(session.history), helper.MAX_HISTORY)
        self.assertGreater(session.history[0].number, 1)
        self.assertIn("Oldest", "\n".join(helper.layout(session, 16, 110)[0]))

    def test_custom_repr_not_called(self):
        result = self.run_fixture("class Loud:\n    def __repr__(self):\n        raise RuntimeError('repr ran')\nobj=Loud()\na=[]\na.append(a)\n", "r\n")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("obj = <Loud object>", result.stdout)
        self.assertIn("a = [<cycle>]", result.stdout)

    def test_object_previews_do_not_import_or_inspect_impostors(self):
        from unittest.mock import patch

        def forbidden(*args):
            self.fail("Preview called a user hook or imported a dependency")

        class CustomMeta(type):
            __eq__ = forbidden
            __hash__ = forbidden
            __name__ = property(forbidden)

        class Response(metaclass=CustomMeta):
            __module__ = "requests.models"
            __getattribute__ = forbidden
            __repr__ = forbidden

        odd = type("\x1b\u009b\nodd", (), {})()
        response = Response()
        session = helper.Session("fixture.py", "")
        with patch.object(builtins, "__import__", forbidden):
            snapshot = session.capture({"response": response, "odd": odd})
        self.assertEqual(dict(snapshot.globals)["response"], "<Response object>")
        self.assertEqual(dict(snapshot.globals)["odd"], r"<\x1b\x9b\nodd object>")

    @unittest.skipUnless(OBJECT_PREVIEW_DEPS, "Requires requests and beautifulsoup4")
    def test_object_previews_follow_bindings_and_freeze_real_values(self):
        source = "\n".join((
            "from requests import Response",
            "from bs4 import BeautifulSoup",
            "response = Response()",
            "response.status_code = 200",
            'soup = BeautifulSoup(\'<div class="quote">Example</div>\' * 10, "html.parser")',
            'matches = soup.find_all("div")',
            "tag = matches[0]",
            "response.status_code = 404",
            "matches.pop()",
            'tag["class"] = ["changed"]',
            "done = True",
        ))
        status, view = self.record_fixture(source)
        self.assertEqual(status, 0)
        before = {snapshot.line: snapshot for snapshot in view.seen}
        self.assertNotIn("tag", dict(before[7].globals))
        self.assertEqual(helper.variable_lines(before[8]), [
            "matches = ResultSet (10 matches)",
            "response = Response (HTTP 200)",
            "soup = BeautifulSoup (parsed HTML document)",
            'tag = Tag (<div class="quote">)',
        ])
        self.assertEqual(dict(before[11].globals), {
            "matches": "ResultSet (9 matches)",
            "response": "Response (HTTP 404)",
            "soup": "BeautifulSoup (parsed HTML document)",
            "tag": 'Tag (<div class="changed">)',
        })

    @unittest.skipUnless(OBJECT_PREVIEW_DEPS, "Requires requests and beautifulsoup4")
    def test_object_previews_use_bounded_stored_fields(self):
        from unittest.mock import patch
        from bs4 import BeautifulSoup
        from bs4.element import ResultSet, Tag
        from requests import Response

        def forbidden(*args):
            self.fail("Preview accessed a body, document, or user hook")

        class Collision:
            def __hash__(self):
                return hash("class")
            __eq__ = forbidden

        class HostileStatus(int):
            __repr__ = forbidden
            __str__ = forbidden

        class ResponseSubclass(Response):
            __repr__ = forbidden
            status_code = property(forbidden)

        pretender = type("Response", (), {
            "__module__": "requests.models",
            "status_code": property(forbidden),
        })()
        response = Response()
        response.status_code = 200
        soup = BeautifulSoup('<div class="quote">Example</div>', "html.parser")
        tag = soup.div
        matches = soup.find_all("div")
        with (patch.object(Response, "__getattribute__", forbidden),
              patch.object(Tag, "__getattr__", forbidden),
              patch.object(Tag, "__str__", forbidden),
              patch.object(Tag, "find_all", forbidden),
              patch.object(ResultSet, "__len__", forbidden)):
            self.assertEqual(helper.format_value(response), "Response (HTTP 200)")
            self.assertEqual(helper.format_value(pretender), "<Response object>")
            self.assertEqual(helper.format_value(soup), "BeautifulSoup (parsed HTML document)")
            # Exercise the stored XML flag without requiring an installed XML builder.
            soup.is_xml = True
            self.assertEqual(helper.format_value(soup), "BeautifulSoup (parsed XML document)")
            self.assertEqual(helper.format_value(matches), "ResultSet (1 match)")
            matches.clear()
            self.assertEqual(helper.format_value(matches), "ResultSet (0 matches)")
            self.assertEqual(helper.format_value(tag), 'Tag (<div class="quote">)')
            tag.attrs = {"class": 'x"\x1b\u009b\n<&' + "a" * 100_000}
            preview = helper.format_value(tag)
            self.assertIn(r'class="x&quot;\x1b\x9b\n&lt;&amp;', preview)
            self.assertTrue(preview.endswith('...">)'))
            self.assertTrue(preview.isprintable())
            self.assertLess(len(preview), 60)
            tag.attrs = {Collision(): "unused"}
            self.assertEqual(helper.format_value(tag), "Tag (<div>)")
            tag.name = "\x1b"
            self.assertEqual(helper.format_value(tag), "<Tag object>")
            response.status_code = HostileStatus(200)
            self.assertEqual(helper.format_value(response), "<Response object>")
            self.assertEqual(helper.format_value(object.__new__(ResponseSubclass)),
                             "<ResponseSubclass object>")

    def test_history_browsing_never_repeats_side_effects_or_input(self):
        # Before line 3, browse back twice and forward twice, then execute.
        result = self.run_fixture("value=input('Only once: ')\nwith open('effect.txt','a') as f: f.write(value)\nx=1\n", "\nq\n\nb\nb\n\n\n\n")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual((self.folder / "effect.txt").read_text(), "q")
        self.assertEqual(result.stdout.count("Only once: q"), 1)  # Accepted data is captured once.
        actual = "\n".join(line for line in result.stdout.splitlines() if not line.startswith(">"))
        self.assertEqual(actual.count("Only once: "), 1)

    def test_interpreter_hooks_restored(self):
        for source, command, expected in (("x=1\n", "r\n", 0), ("raise ValueError('bad')\n", "r\n", 1),
                                           ("raise SystemExit(5)\n", "r\n", 5), ("raise KeyboardInterrupt\n", "r\n", 130),
                                           ("x=1\n", "q\n", 0)):
            script = self.fixture(source)
            old_stdin, old_argv, old_path = sys.stdin, sys.argv, sys.path
            old_main, old_input, old_trace = sys.modules["__main__"], builtins.input, sys.gettrace()
            def trace(frame, event, arg): return trace
            try:
                sys.stdin = io.StringIO(command)
                sys.settrace(trace)
                with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
                    self.assertEqual(helper.run_lesson(str(script)), expected)
                    self.assertIs(sys.stdout, out)
                    self.assertIs(sys.stderr, err)
                self.assertIs(sys.argv, old_argv)
                self.assertIs(sys.path, old_path)
                self.assertIs(sys.modules["__main__"], old_main)
                self.assertIs(builtins.input, old_input)
                self.assertIs(sys.gettrace(), trace)
            finally:
                sys.stdin = old_stdin
                sys.settrace(old_trace)

    def test_variable_scroll_cap_and_input_cursor(self):
        session = helper.Session("test.py", "value=input()\n")
        session.capture({"item%02d" % n: n for n in range(helper.MAX_NAMES + 3)})
        values = helper.variable_lines(session.current)
        self.assertIn("3 additional names omitted", values[-1])
        initial, _ = helper.layout(session, 16, 110)
        session.variable_offset = 12
        scrolled, _ = helper.layout(session, 16, 110)
        self.assertNotEqual(initial[1], scrolled[1])
        session.variable_offset = 0
        preview = helper.replace(session.current, transcript="Data: abc")
        _, end = helper.layout(session, 16, 110, preview)
        _, middle = helper.layout(session, 16, 110, preview, input_cursor=7)
        self.assertEqual(middle, (end[0], end[1] - 2))

    @unittest.skipUnless(os.name == "posix", "PTY uses POSIX")
    def test_terminal_errors_exit_and_input_editing(self):
        for source, expected, status in (("x=1\ny=1/0\n", "ZeroDivisionError", 1),
                                          ("raise SystemExit(7)\n", "Exited (7)", 7)):
            terminal = Terminal(self.fixture(source))
            try:
                terminal.wait_for("Variables")
                terminal.send("r")
                terminal.wait_for(expected)
                self.assertIsNone(terminal.process.poll())  # Review remains open.
                terminal.send("q")
                self.assertEqual(terminal.wait_exit(), status)
                terminal.assert_restored(self)
            finally:
                terminal.close()
        terminal = Terminal(self.fixture("value=input('Data: ')\nprint(value)\n"))
        try:
            terminal.wait_step(0, 1)
            terminal.send("r")
            terminal.wait_for("Input: Enter submit")
            terminal.send("ac\x1bODb\n")  # application-cursor Left, insert b
            terminal.wait_for("value = 'abc'")
            terminal.send("r")
            terminal.wait_for("Completed")
            terminal.send("q")
            self.assertEqual(terminal.wait_exit(), 0)
            terminal.assert_restored(self)
        finally:
            terminal.close()

    def record_fixture(self, source):
        class RecordingView:
            def __init__(self):
                self.seen = []
                self.labels = []
            def record(self, session):
                self.seen.append(session.current)
                self.labels.append(helper.step_label(session, session.current))
            def pause(self, session): return "next"
            def write(self, session, text): pass
            def finish(self, session):
                session.position = len(session.history) - 1
                self.session = session
        view = RecordingView()
        status = helper.run_lesson(str(self.fixture(source)), view=view)
        return status, view

    def preview_frame(self, namespace, local=None, declared=(), line=1, builtin_namespace=None):
        from types import SimpleNamespace
        return SimpleNamespace(f_globals=namespace, f_locals=namespace if local is None else local,
                               f_builtins=builtins.__dict__ if builtin_namespace is None else builtin_namespace,
                               f_lineno=line, f_code=SimpleNamespace(co_varnames=declared, co_cellvars=(),
                               co_freevars=(), co_flags=helper.CO_OPTIMIZED if local is not None else 0,
                               co_name="pick"))

    def test_index_comparison_multiline_swap_and_frozen_back(self):
        source = ("prices=[3,2,1]\ni=0\nif prices[i] > prices[i + 1]:\n"
                  "    prices[i], prices[i+1] = (\n"
                  "        prices[i+1],\n        prices[i]\n    )\n"
                  "result=(prices[i],prices[i+1])\n")
        status, view = self.record_fixture(source)
        self.assertEqual(status, 0)
        comparison = next(snapshot for snapshot in view.seen if snapshot.line == 3)
        self.assertEqual(comparison.previews, (("prices[i]", "3"), ("prices[i + 1]", "2")))
        self.assertEqual(next(snapshot for snapshot in view.seen if snapshot.line == 5).previews,
                         (("prices[i+1]", "2"),))
        self.assertEqual(next(snapshot for snapshot in view.seen if snapshot.line == 6).previews,
                         (("prices[i]", "3"),))
        after = next(snapshot for snapshot in view.seen if snapshot.line == 8)
        self.assertEqual(after.previews, (("prices[i]", "2"), ("prices[i+1]", "3")))
        view.session.move(-len(view.session.history))
        view.session.move(view.seen.index(comparison))
        self.assertIs(view.session.current, comparison)
        self.assertEqual(view.session.current.previews[0][1], "3")
        rows, _ = helper.layout(view.session, 16, 110)
        self.assertIn("List preview", "\n".join(rows))
        self.assertIn("prices[i] = 3", "\n".join(rows))
        self.assertTrue(rows[0].startswith("Variables "))
        self.assertNotIn("Variables (global)", rows[0])

    def test_index_physical_spans_dedup_and_nested_builtins(self):
        source = "picked = prices[\n i+1\n]\nif i:\n    future=prices[0]\n"
        session = helper.Session("fixture.py", source)
        self.assertIn(2, session.expressions)
        self.assertIn(3, session.expressions)
        self.assertNotIn(4, session.expressions)  # No preview of the future if body.
        frame = self.preview_frame({"prices": [3,2,1], "i": 0}, line=2)
        self.assertEqual(session.capture(frame.f_globals, frame).previews, (("prices[i + 1]", "2"),))
        session = helper.Session("fixture.py", "x=(prices[i], prices[ i ], prices[-1], prices[+i], prices[i-1], matrix[0][i+1], word[1])\n")
        namespace = {"prices": [3,2,1], "i": 0, "matrix": [[3,2]], "word": "ab"}
        previews = dict(session.capture(namespace, self.preview_frame(namespace)).previews)
        self.assertEqual(previews["prices[i]"], "3")
        self.assertNotIn("prices[ i ]", previews)
        self.assertEqual(previews["prices[-1]"], "1")
        self.assertEqual(previews["prices[+i]"], "3")
        self.assertEqual(previews["prices[i-1]"], "1")
        self.assertEqual(previews["matrix[0][i+1]"], "2")
        self.assertEqual(previews["word[1]"], "'b'")
        self.assertLessEqual(len(previews), helper.MAX_PREVIEWS)

    def test_index_local_shadow_unbound_and_unavailable(self):
        status, view = self.record_fixture("prices=[99,98]\ni=0\ndef pick():\n    prices=[3,2]\n    return prices[i]\nanswer=pick()\n")
        self.assertEqual(status, 0)
        local = next(snapshot for snapshot in view.seen if snapshot.line == 5)
        self.assertEqual(local.previews, (("prices[i]", "3"),))
        screen = "\n".join(helper.layout(view.session, 16, 110, local)[0])
        self.assertIn("Inside pick()", screen)
        outside = helper.variable_lines(local)
        self.assertEqual(outside[outside.index("Variables outside this function") + 1:][:2],
                         ["  i = 0", "  prices = [99, 98]"])
        status, view = self.record_fixture("prices=[99,98]\ni=0\ndef pick():\n    answer=prices[i]\n    prices=[3,2]\npick()\n")
        self.assertEqual(status, 1)
        self.assertEqual(next(snapshot for snapshot in view.seen if snapshot.line == 4).previews,
                         (("prices[i]", "<not assigned>"),))
        source = "x=(prices[missing], prices[9], unknown[0], prices[huge])\n"
        session = helper.Session("fixture.py", source)
        namespace = {"prices": [3,2], "huge": 1 << 2048}
        self.assertEqual(session.capture(namespace, self.preview_frame(namespace)).previews,
                         (("prices[missing]", "<not assigned>"), ("prices[9]", "<out of range>"),
                          ("unknown[0]", "<not assigned>"), ("prices[huge]", "<index too large>")))

    def test_index_previews_never_call_user_indexing_arithmetic_or_properties(self):
        calls = []
        def forbidden(*args):
            calls.append("called")
            raise AssertionError("Preview ran user code")
        class SpyList(list):
            __getitem__ = forbidden
        class SpyIndex:
            __index__ = forbidden
            __add__ = forbidden
        class SpyInt(int):
            __index__ = forbidden
            __add__ = forbidden
            __neg__ = forbidden
        class SpyMeta(type):
            __name__ = property(forbidden)
        class SpyValue(metaclass=SpyMeta):
            __repr__ = forbidden
        class Owner:
            data = property(forbidden)
        source = "x=(custom[0], prices[index], prices[number+1], prices[-number], prices[call()], owner.data[0], prices[i*1], values[0])\n"
        namespace = {"custom": SpyList([3]), "prices": [3,2], "index": SpyIndex(), "number": SpyInt(0),
                     "call": forbidden, "owner": Owner(), "i": 0, "values": [SpyValue()]}
        session = helper.Session("fixture.py", source)
        snapshot = session.capture(namespace, self.preview_frame(namespace))
        self.assertEqual(snapshot.previews, (("values[0]", "<SpyValue object>"),))
        self.assertEqual(calls, [])
        many = helper.Session("fixture.py", "x=(" + ",".join("prices[%s]" % n for n in range(20)) + ")\n")
        self.assertEqual(len(many.expressions[1]), helper.MAX_PREVIEWS)

    def test_step_labels_next_line_history_returns_and_halt(self):
        status, view = self.record_fixture("i=0\nx=i+1\n")
        self.assertEqual(status, 0)
        initial, after = view.seen
        self.assertEqual(helper.step_counter(initial), "Step 0")
        self.assertEqual(helper.step_counter(after), "Step 1")
        self.assertEqual(dict(after.globals)["i"], "0")
        self.assertEqual(after.line, 2)
        self.assertEqual(helper.step_counter(view.session.current), "Step 2")
        view.session.move(-1)
        self.assertEqual(helper.step_label(view.session, after), "Step 1/2 | Line 2 | Next line: End  History")
        self.assertEqual(helper.step_counter(view.session.current), "Step 1")
        self.assertNotIn("/", helper.step_counter(view.session.current))
        session = helper.Session("fixture.py", "i=0\n")
        first = session.capture({})
        for outcome in ("Stopped", "Interrupted"):
            session.halt({}, outcome)
            self.assertEqual(session.count, 1)
            self.assertEqual(helper.step_counter(session.current), "Step 0")
            self.assertEqual(len(session.history), 1)
        self.assertEqual(first.number, session.current.number)
        for _ in range(helper.MAX_HISTORY + 2):
            session.capture({})
        footer = "\n".join(helper.layout(session, 16, 110)[0])
        self.assertIn("Oldest %s" % (session.history[0].number - 1), footer)
        status, view = self.record_fixture("def f():\n    return 3\nx=f()\n")
        returned = next(snapshot for snapshot in view.seen if snapshot.status == "Returned")
        view.session.position = view.session.history.index(returned)
        self.assertIn("| Line 2  Returned", helper.step_label(view.session, returned))
        self.assertIn("Next line: End", helper.step_label(view.session, returned))
        result = self.run_fixture("i=0\n", "q\n")
        self.assertIn("[Step 0/1 | Line 1", result.stdout)
        self.assertNotIn("Step 1", result.stdout)
        result = self.run_fixture("raise KeyboardInterrupt\n", "r\n")
        self.assertIn("Step 0/Pending | Interrupted", result.stdout)
        self.assertNotIn("Step 1", result.stdout)
        self.assertNotIn("Step 1", result.stdout)

    @unittest.skipUnless(os.name == "posix", "PTY uses POSIX")
    def test_terminal_simple_step_count_and_next_assignment(self):
        source = "i=0\nvalue=input('Data: ')\nif value == 'yes':\n    i=1\nelse:\n    i=2\nprint(i)\n"
        terminal = Terminal(self.fixture(source))
        try:
            initial = terminal.wait_step(0, 1)
            self.assertIn("/Input needed", initial)
            self.assertIn("Next line: 2", initial)
            self.assertIn("(no variables)", initial)
            terminal.send("\n")
            after = terminal.wait_step(1, 2)
            self.assertIn("i = 0", after)
            self.assertNotIn("Input: Enter submit", after)
            terminal.send("\n")
            terminal.wait_for("Input: Enter submit")
            terminal.send("yes\n")
            terminal.wait_step(2, 3)
            terminal.send("\n")
            before_assignment = terminal.wait_step(3, 4)
            self.assertIn("i = 0", before_assignment)
            terminal.send("r")
            completed = terminal.wait_for("Completed")
            self.assertIn("i = 1", completed)
            self.assertIn("Step 5/5 | Completed", completed)
            self.assertRegex(completed, r"Step \d+/\d+")
            terminal.send("b")
            historical = terminal.wait_for("Step 4/5 | Line 7 | Next line: End  History")
            self.assertRegex(historical, r"Step \d+/\d+")
            terminal.send("q")
            self.assertEqual(terminal.wait_exit(), 0)
            terminal.assert_restored(self)
        finally:
            terminal.close()

    def test_actual_binding_assignment_reassignment_deletion_and_function_timing(self):
        status, view = self.record_fixture("prices=[3]\nprices=[2]\ndel prices\ndone=True\n")
        self.assertEqual(status, 0)
        before = {snapshot.line: snapshot for snapshot in view.seen}
        self.assertEqual(before[1].globals, ())
        self.assertEqual(before[2].globals, (("prices", "[3]"),))
        self.assertEqual(before[3].globals, (("prices", "[2]"),))
        self.assertEqual(before[4].globals, ())
        status, view = self.record_fixture("def scale(amount):\n    local=amount+1\n    local=amount+2\n    del local\n    return amount\nanswer=scale(2)\n")
        self.assertEqual(status, 0)
        before = {snapshot.line: snapshot for snapshot in view.seen if snapshot.status == "Before line"}
        self.assertEqual(before[2].locals, (("amount", "2"),))
        self.assertEqual(dict(before[3].locals)["local"], "3")
        self.assertEqual(dict(before[4].locals)["local"], "4")
        self.assertEqual(before[5].locals, (("amount", "2"),))
        self.assertNotIn("answer", dict(before[6].globals))
        self.assertEqual(dict(view.session.current.globals)["answer"], "2")

    def test_recorded_successor_follows_real_loop_branch_and_function_paths(self):
        source = "i=0\nwhile i<2:\n    if i==0:\n        i+=1\n        continue\n    i+=1\ndone=True\n"
        status, view = self.record_fixture(source)
        self.assertEqual(status, 0)
        self.assertTrue(all("Next:" not in label for label in view.labels))
        snapshots = view.session.history
        jump = next(snapshot for snapshot in snapshots if snapshot.line == 5)
        view.session.position = snapshots.index(jump)
        self.assertIn("| Line 5 | Next line: 2", helper.step_label(view.session, jump))
        conditions = [snapshot for snapshot in snapshots if snapshot.line == 3]
        view.session.position = snapshots.index(conditions[0])
        self.assertIn("Next line: 4", helper.step_label(view.session, conditions[0]))
        view.session.position = snapshots.index(conditions[1])
        self.assertIn("Next line: 6", helper.step_label(view.session, conditions[1]))
        last_line = next(snapshot for snapshot in snapshots if snapshot.line == 7)
        view.session.position = snapshots.index(last_line)
        self.assertIn("Next line: End", helper.step_label(view.session, last_line))
        status, view = self.record_fixture("def f():\n    return 1\nvalue=f()\n")
        call = next(snapshot for snapshot in view.seen if snapshot.line == 3)
        view.session.position = view.session.history.index(call)
        self.assertIn("| Line 3 | Next line: 2", helper.step_label(view.session, call))
        before_return = next(snapshot for snapshot in view.seen if snapshot.line == 2 and snapshot.status == "Before line")
        view.session.position = view.session.history.index(before_return)
        self.assertIn("Next line: 2 (return)", helper.step_label(view.session, before_return))
        self.assertTrue(all("Next:" not in label for label in view.labels))

    def test_input_barrier_quit_cannot_be_swallowed_by_learner_handlers(self):
        for handler in ("except Exception:", "except:"):
            source = ("try:\n    value=input('Data: ')\n" + handler +
                      "\n    open('should-not-exist','w').write('handler')\n"
                      "open('should-not-exist','w').write('after')\n")
            result = self.run_fixture(source, "q\n")
            self.assertEqual(result.returncode, 0, result.stdout)
            self.assertFalse((self.folder / "should-not-exist").exists(), result.stdout)
            self.assertNotIn("Traceback", result.stdout)

    @staticmethod
    def output_pane(screen):
        return "\n".join(line.split("│", 1)[1].strip() for line in screen.splitlines() if "│" in line)

    @unittest.skipUnless(os.name == "posix", "PTY uses POSIX")
    def test_segment_two_inputs_reveal_only_reached_output_and_final_total(self):
        source = "print('before-a')\na=input('A: ')\nprint('between')\nb=input('B: ')\nprint('after:'+a+b)\n"
        terminal = Terminal(self.fixture(source))
        try:
            initial = terminal.wait_step(0, 1)
            self.assertIn("/Input needed", initial)
            self.assertNotIn("before-a", self.output_pane(initial))
            self.assertNotIn("A:", self.output_pane(initial))
            terminal.send("\n")
            at_a = terminal.wait_step(1, 2)
            self.assertIn("before-a", self.output_pane(at_a))
            self.assertNotIn("A:", self.output_pane(at_a))
            terminal.send("\n")
            terminal.wait_for("Input: Enter submit")
            terminal.send("r\n")
            middle = terminal.wait_step(2, 3)
            self.assertIn("a = 'r'", middle)
            self.assertIn("A: r", self.output_pane(middle))
            self.assertNotIn("between", self.output_pane(middle))
            self.assertNotIn("B:", self.output_pane(middle))
            terminal.send("\n")
            at_b = terminal.wait_step(3, 4)
            self.assertIn("between", self.output_pane(at_b))
            self.assertNotIn("B:", self.output_pane(at_b))
            terminal.send("\n")
            terminal.wait_for("Input: Enter submit")
            terminal.send("q\n")
            last_segment = terminal.wait_step(4, 5)
            self.assertIn("Step 4/5", last_segment)
            self.assertIn("b = 'q'", last_segment)
            self.assertNotIn("after:rq", self.output_pane(last_segment))
            terminal.send("r")
            completed = terminal.wait_for("Step 5/5 | Completed")
            self.assertEqual(self.output_pane(completed).count("A: r"), 1)
            self.assertEqual(self.output_pane(completed).count("B: q"), 1)
            self.assertEqual(self.output_pane(completed).count("after:rq"), 1)
            terminal.send("q")
            self.assertEqual(terminal.wait_exit(), 0)
            terminal.assert_restored(self)
        finally:
            terminal.close()

    @unittest.skipUnless(os.name == "posix", "PTY uses POSIX")
    def test_segment_same_line_and_function_inputs(self):
        terminal = Terminal(self.fixture("a,b=input('A: '),input('B: ')\nprint(a+b)\n"))
        try:
            terminal.wait_step(0, 1)
            terminal.send("\n")
            terminal.wait_for("Input: Enter submit")
            terminal.send("q\n")
            second = terminal.wait_for("B:")
            self.assertNotIn("a =", second)
            terminal.send("r\n")
            after = terminal.wait_step(1, 2)
            self.assertIn("a = 'q'", after)
            self.assertIn("b = 'r'", after)
            terminal.send("r")
            completed = terminal.wait_for("Step 2/2 | Completed")
            self.assertEqual(self.output_pane(completed).count("A: q"), 1)
            self.assertEqual(self.output_pane(completed).count("B: r"), 1)
            terminal.send("q")
            self.assertEqual(terminal.wait_exit(), 0)
            terminal.assert_restored(self)
        finally:
            terminal.close()
        terminal = Terminal(self.fixture("def ask():\n    return input('Inside: ')\nvalue=ask()\nprint(value)\n"))
        try:
            terminal.wait_step(0, 1)
            terminal.send("r")
            terminal.wait_for("Input: Enter submit")
            terminal.send("b\n")
            returned = terminal.wait_for("ask returned 'b'")
            self.assertIn("Inside ask()", returned)
            self.assertIn("Returned", returned)
            terminal.send("r")
            terminal.wait_for("Step 5/5 | Completed")
            terminal.send("q")
            self.assertEqual(terminal.wait_exit(), 0)
            terminal.assert_restored(self)
        finally:
            terminal.close()

    @unittest.skipUnless(os.name == "posix", "PTY uses POSIX")
    def test_segment_random_file_effect_once_and_no_initial_output_leak(self):
        source = "import random\ntoken=str(random.randrange(100000,999999))\nwith open('effect.txt','a') as f: f.write(token+'\\n')\nprint(token)\n"
        terminal = Terminal(self.fixture(source))
        try:
            initial = terminal.wait_step(0, 1)
            effect = self.folder / "effect.txt"
            tokens = effect.read_text().splitlines()
            self.assertEqual(len(tokens), 1)
            token = tokens[0]
            self.assertNotIn(token, self.output_pane(initial))
            self.assertRegex(initial, r"Step 0/\d+ \| Line 1 \| Next line: 2")
            terminal.send("r")
            completed = terminal.wait_for("Completed")
            self.assertEqual(self.output_pane(completed).count(token), 1)
            terminal.send("b")
            terminal.wait_for("History")
            terminal.send("r")
            terminal.wait_for("Completed")
            self.assertEqual(effect.read_text().splitlines(), tokens)
            terminal.send("q")
            self.assertEqual(terminal.wait_exit(), 0)
        finally:
            terminal.close()

    @unittest.skipUnless(os.name == "posix", "PTY uses POSIX")
    def test_segment_bounded_history_preserves_unseen_origin_and_resumes(self):
        terminal = Terminal(self.fixture("i=0\nwhile i<350:\n    i+=1\nprint(i)\n"))
        try:
            first = terminal.wait_for(re.compile(r"Step 0/Pending.*  Pending"))
            self.assertIn("(no variables)", first)
            self.assertNotIn("Input needed", first)
            self.assertNotIn("Oldest", first)
            terminal.send("r")
            terminal.wait_for(re.compile(r"Step 300/Pending.*  Pending"))
            terminal.send("r")
            final_segment = terminal.wait_step(600)
            self.assertIn("Oldest", final_segment)
            terminal.send("r")
            completed = terminal.wait_for("Completed")
            self.assertIn("i = 350", completed)
            terminal.send("q")
            self.assertEqual(terminal.wait_exit(), 0)
            terminal.assert_restored(self)
        finally:
            terminal.close()

    @unittest.skipUnless(os.name == "posix", "PTY uses POSIX")
    def test_segment_recording_queued_keys_quit_interrupt_and_after_input_error(self):
        source = "import time\ntime.sleep(0.2)\na=1\nb=2\nvalue=input('Data: ')\nprint(value)\n"
        terminal = Terminal(self.fixture(source))
        try:
            terminal.wait_for("Recording")
            terminal.send("\nr")
            terminal.wait_for("Input: Enter submit")
            terminal.send("q\n")
            terminal.wait_step(5, 6)
            terminal.send("r")
            terminal.wait_for("Completed")
            terminal.send("q")
            self.assertEqual(terminal.wait_exit(), 0)
            terminal.assert_restored(self)
        finally:
            terminal.close()
        for command in ("q", "interrupt"):
            terminal = Terminal(self.fixture("import time\ntime.sleep(0.3)\nwhile True:\n    pass\n"))
            try:
                terminal.wait_for("Recording")
                if command == "interrupt":
                    terminal.process.send_signal(signal.SIGINT)
                else:
                    terminal.send(command)
                self.assertEqual(terminal.wait_exit(), 130 if command == "interrupt" else 0)
                terminal.assert_restored(self)
            finally:
                terminal.close()
        terminal = Terminal(self.fixture("value=input('Data: ')\nraise ValueError('after input')\n"))
        try:
            terminal.wait_step(0, 1)
            terminal.send("r")
            terminal.wait_for("Input: Enter submit")
            terminal.send("x\n")
            before_error = terminal.wait_step(1, 2)
            self.assertNotIn("ValueError:", self.output_pane(before_error))
            terminal.send("r")
            terminal.wait_for("ValueError: after input")
            terminal.send("q")
            self.assertEqual(terminal.wait_exit(), 1)
            terminal.assert_restored(self)
        finally:
            terminal.close()

    def test_length_preview_multiline_range_spans_and_frozen_mutation(self):
        source = "products_list=[3,2,1]\nfor i in range(\n    len(products_list)-1\n):\n    size=len(products_list)\n"
        status, view = self.record_fixture(source)
        self.assertEqual(status, 0)
        reached = next(snapshot for snapshot in view.seen if snapshot.line == 3)
        self.assertEqual(reached.previews, (("len(products_list)", "3"),))
        self.assertEqual(reached.preview_kinds, (("len(products_list)", "Length preview"),))
        self.assertFalse(any(snapshot.previews for snapshot in view.seen if snapshot.line == 2))
        session = helper.Session("fixture.py", "size=len(\n    products_list\n)\n")
        self.assertEqual(set(session.expressions), {1,2,3})
        namespace = {"products_list": [3,2,1]}
        first = session.capture(namespace, self.preview_frame(namespace, line=2))
        namespace["products_list"].append(4)
        second = session.capture(namespace, self.preview_frame(namespace, line=2))
        self.assertEqual(second.previews, (("len(products_list)", "4"),))
        session.move(-1)
        self.assertIs(session.current, first)
        self.assertEqual(first.previews, (("len(products_list)", "3"),))
        self.assertEqual(first.preview_kinds, (("len(products_list)", "Length preview"),))

    def test_length_preview_exact_containers_nested_arguments_and_index_bound(self):
        cases = [([], "0"), ((1,2), "2"), ("abc", "3"), ({"cat":1}, "1"),
                 ({1,2}, "2"), (frozenset((1,2)), "2"), (b"abc", "3"),
                 (bytearray(b"a"), "1"), (range(5), "5"), (range(10**100), "<length too large>")]
        for container, expected in cases:
            with self.subTest(container_type=type(container).__name__):
                namespace = {"items": container}
                session = helper.Session("fixture.py", "size=len(items)\n")
                self.assertEqual(session.capture(namespace, self.preview_frame(namespace)).previews,
                                 (("len(items)", expected),))
        namespace = {"matrix": [[1,2,3]], "items": [3,2,1]}
        session = helper.Session("fixture.py", "x=(len(matrix[0]),len(items[1:]),items[len(items)-1],len(items))\n")
        snapshot = session.capture(namespace, self.preview_frame(namespace))
        values = dict(snapshot.previews)
        self.assertEqual(values["len(matrix[0])"], "3")
        self.assertEqual(values["len(items[1:])"], "2")
        self.assertEqual(values["items[len(items)-1]"], "1")
        self.assertEqual(values["len(items)"], "3")
        self.assertEqual(dict(snapshot.preview_kinds)["items[len(items)-1]"], "List preview")
        self.assertEqual(sum(label == "len(items)" for label, _ in snapshot.previews), 1)
        session = helper.Session("fixture.py", "x=len(missing)\n")
        self.assertEqual(session.capture({}, self.preview_frame({})).previews,
                         (("len(missing)", "<not assigned>"),))

    def test_length_preview_rejects_shadowed_custom_and_unbound_len_without_calls(self):
        calls = []
        def spy(*args, **kwargs):
            calls.append("called")
            raise AssertionError("Preview called custom len")
        class Custom:
            __len__ = spy
        class ListSubclass(list):
            __len__ = spy
        source = "size=len(items)\n"
        session = helper.Session("fixture.py", source)
        for namespace, local, declared, builtin_namespace, expected in (
            ({"items":[1], "len":spy}, None, (), None, ()),
            ({"items":[1]}, {"len":spy}, ("len",), None, ()),
            ({"items":[1], "len":helper.BUILTIN_LEN}, {}, ("len",), None, (("len(items)", "<not assigned>"),)),
            ({"items":[1]}, None, (), {"len":spy}, ()),
            ({"items":Custom()}, None, (), None, ()),
            ({"items":ListSubclass([1])}, None, (), None, ()),
        ):
            frame = self.preview_frame(namespace, local=local, declared=declared, builtin_namespace=builtin_namespace)
            self.assertEqual(session.capture(namespace, frame).previews, expected)
        for expression in ("len(items, items)", "len(items=items)", "len(*items)", "other(items)", "owner.len(items)"):
            self.assertFalse(helper.Session("fixture.py", "x="+expression+"\n").expressions)
        self.assertEqual(calls, [])
        # A genuinely unbound function-local len must not fall back to the builtin.
        status, view = self.record_fixture("items=[1,2]\ndef f():\n    size=len(items)\n    len=0\nf()\n")
        self.assertEqual(status, 1)
        unbound = next(snapshot for snapshot in view.seen if snapshot.line == 3)
        self.assertEqual(unbound.previews, (("len(items)", "<not assigned>"),))

    @unittest.skipUnless(os.name == "posix", "PTY uses POSIX")
    def test_terminal_length_preview_multiline_visibility_and_spacing(self):
        terminal = Terminal(self.fixture("products_list=[3,2,1]\nfor i in range(\n    len(products_list)-1\n):\n    pass\n"))
        try:
            terminal.wait_step(0, 1)
            terminal.send("\n")
            terminal.wait_step(1, 2)
            terminal.send("\n")
            terminal.wait_step(2, 3)
            screen = terminal.wait_for("Length preview")
            self.assertIn("len(products_list) = 3", screen)
            left = [line.split("│", 1)[0].rstrip() for line in screen.splitlines()]
            row = left.index("Length preview")
            self.assertEqual(left[row - 1], "")
            terminal.send("q")
            self.assertEqual(terminal.wait_exit(), 0)
            terminal.assert_restored(self)
        finally:
            terminal.close()

    def test_companion_private_bounded_reader_and_stable_session_binding(self):
        from unittest.mock import patch
        companion = helper.step_companion
        root = self.folder / "runtime"
        with patch.dict(os.environ, {"ZED_PYTHON_STEPPER_RUNTIME_DIR": str(root)}):
            session = helper.Session("first.py", "x=1\n")
            snapshot = session.capture({})
            first = companion.Publisher("first.py", session.source)
            second = None
            reader = companion.Reader()
            try:
                first.publish(snapshot, "Step 0/1 | Line 1")
                original = reader.poll()
                self.assertEqual(original["filename"], "first.py")
                self.assertTrue(first.attached())
                self.assertEqual(root.stat().st_mode & 0o777, 0o700)
                state_path = first.directory / "state.json"
                self.assertEqual(state_path.stat().st_mode & 0o777, 0o600)
                second = companion.Publisher("second.py", ["y=2"])
                second.publish(snapshot, "Step 0/1 | Line 1")
                self.assertEqual(reader.poll()["session"], first.session)
                state_path.write_bytes(b"x" * (companion.MAX_BYTES + 1))
                self.assertIsNone(reader.poll())
                companion.atomic_json(state_path, {"session": first.session, "snapshot": "bad"})
                self.assertIsNone(reader.poll())
                companion.atomic_json(state_path, original)
                self.assertIsNotNone(reader.poll())
                with patch.object(companion.os, "kill", side_effect=ProcessLookupError):
                    self.assertIsNone(reader.poll())
                self.assertTrue(first.directory.exists())  # Do not remove orphan/unknown files.
                self.assertEqual(reader.poll()["session"], second.session)
                first.close()
                self.assertEqual(companion.read_json(root / "active.json")["session"], second.session)
                long_source, _, notice = companion.source_window(["pass"] * 4000, 2000)
                self.assertLessEqual(len(long_source), 2000)
                self.assertTrue(notice)
                target = self.folder / "external.json"
                target.write_text('{"value": 1}')
                link = root / "linked.json"
                link.symlink_to(target)
                self.assertIsNone(companion.read_json(link))
            finally:
                reader.close()
                first.close()
                if second is not None:
                    second.close()

    @unittest.skipUnless(os.name == "posix", "PTY uses POSIX")
    def test_two_terminals_attach_frozen_history_input_and_detach(self):
        script = self.fixture("value=input('Data: ')\nother=input('Other: ')\nitems=[value,other]\nprint('OUT:'+value+other)\n")
        main = Terminal(script, columns=36)
        memory = None
        try:
            main.wait_step(0, 1)
            memory = Terminal(script, columns=120, memory=True, runtime=main.runtime)
            initial = memory.wait_for("(no variables)")
            self.assertIn("Memory:", initial)
            self.assertIn("Memory: " + script.name, initial)
            self.assertNotIn(str(script.parent), initial)
            main.wait_for(lambda screen: "Program input/output" in screen and "Variables" not in screen)
            self.assertNotIn("Program input/output", initial)
            narrow = main.wait_for("Q Quit")
            self.assertIn("Step 0/Input needed | Line 1", initial)
            self.assertNotIn("Step 0/", narrow)
            self.assertNotIn("Next line:", narrow)
            self.assertIn("R Skip", narrow)
            main.send("\n")
            self.assertIn("Ctrl+C stop", main.wait_for("Ctrl+C stop"))
            # Attach does not steal input focus or make q a debugger command.
            main.send("q\n")
            memory.wait_step(1, 2)
            after_input = memory.wait_for("value = 'q'")
            self.assertNotIn("items =", after_input)
            self.assertNotIn("OUT:q", after_input)
            main.send("\n")
            main.wait_for("Input: Enter submit")
            main.send("r\n")
            memory.wait_step(2, 3)
            memory.wait_for("other = 'r'")
            main.send("\n")
            memory.wait_for("items = ['q', 'r']")
            main.send("\n")
            main.wait_for("OUT:qr")
            main.send("b")
            memory.wait_step(3, 4)
            main.send("b")
            restored = memory.wait_for(lambda screen: "| Line 3" in screen and "items =" not in screen)
            self.assertIn("value = 'q'", restored)
            main.wait_for(lambda screen: "OUT:q" not in screen)
            memory.send("\n")  # The companion cannot advance execution/history.
            memory.wait_for("| Line 3")
            memory.wait_step(2, 3)
            self.assertIn("Step 2/4", memory.screen)
            memory.send("q")
            self.assertEqual(memory.wait_exit(), 0)
            memory.assert_restored(self)
            main.wait_for("Variables")  # Detach refreshes without a main keypress.
            main.send("q")
            self.assertEqual(main.wait_exit(), 0)
            main.assert_restored(self)
            self.assertEqual(list(main.runtime.iterdir()), [])
        finally:
            if memory is not None:
                memory.close()
            main.close()

    @unittest.skipUnless(os.name == "posix", "PTY uses POSIX")
    def test_companion_source_scroll_pins_location_and_resizes(self):
        tail = "TAIL_REACHABLE"
        script = self.fixture("message='" + "a" * 240 + tail + "'\n")
        main = Terminal(script, columns=110)
        memory = None
        try:
            combined = main.wait_step(0, 1)
            self.assertIn("Source [ ] scroll", combined)
            main.send("\x1bOF")  # End in the combined fallback.
            shifted = main.wait_for(tail)
            self.assertRegex(shifted, r"(?m)^>\s+1 ")
            main.send("\x1bOH")
            memory = Terminal(script, columns=120, memory=True, runtime=main.runtime)
            first = memory.wait_for("Memory:")
            self.assertNotIn(tail, first)
            memory.send("w")
            wrapped = memory.wait_for(tail)
            self.assertRegex(wrapped, r"(?m)^>\s+1 message=")
            self.assertRegex(wrapped, r"(?m)^>>\s+1 .*" + tail)
            memory.send("w")
            memory.wait_for(lambda screen: tail not in screen)
            memory.send("\x1bOF")
            end = memory.wait_for(tail)
            self.assertRegex(end, r"(?m)^>\s+1 ")
            self.assertNotIn("│", end)
            memory.resize(16, 80)
            memory.send("\x1bOF")
            resized = memory.wait_for(tail)
            self.assertRegex(resized, r"(?m)^>\s+1 ")
            memory.send("\x1bOH")
            memory.wait_for("message='")
            main.wait_for(lambda screen: "Program input/output" in screen and "Variables" not in screen)
            main.send("q")
            self.assertEqual(main.wait_exit(), 0)
            memory.wait_for("Waiting for a lesson")
            self.assertEqual(list(main.runtime.iterdir()), [])
            memory.send("q")
            self.assertEqual(memory.wait_exit(), 0)
            memory.assert_restored(self)
        finally:
            if memory is not None:
                memory.close()
            main.close()

    @unittest.skipUnless(os.name == "posix", "PTY uses POSIX")
    def test_companion_waits_for_fresh_lesson_and_clears_old_state(self):
        script = self.fixture("first=1\n")
        memory = Terminal(script, memory=True)
        main = second = None
        try:
            memory.wait_for("Waiting for a lesson")
            main = Terminal(script, runtime=memory.runtime)
            memory.wait_step(0, 1)
            memory.wait_for("Memory: " + script.name)
            main.send("r")
            memory.wait_for("first = 1")
            main.send("q")
            self.assertEqual(main.wait_exit(), 0)
            waiting = memory.wait_for("Waiting for a lesson")
            self.assertNotIn("first = 1", waiting)
            next_script = self.folder / "second lesson.py"
            next_script.write_text("second=2\n")
            second = Terminal(next_script, runtime=memory.runtime)
            fresh = memory.wait_for("Memory: second lesson.py")
            self.assertNotIn("first = 1", fresh)
            self.assertIn("(no variables)", fresh)
            second.send("q")
            self.assertEqual(second.wait_exit(), 0)
            memory.wait_for("Waiting for a lesson")
            memory.send("q")
            self.assertEqual(memory.wait_exit(), 0)
        finally:
            if second is not None:
                second.close()
            if main is not None:
                main.close()
            memory.close()

    def test_python_function_binding_definition_call_return_and_result_timing(self):
        status, view = self.record_fixture("def give_number():\n    return 7\nresult=give_number()\nprint(result)\n")
        self.assertEqual(status, 0)
        before = [snapshot for snapshot in view.seen if snapshot.status == "Before line"]
        self.assertEqual(before[0].globals, ())
        after_def = next(snapshot for snapshot in before if snapshot.line == 3)
        self.assertEqual(after_def.globals, (("give_number", "<function give_number>"),))
        inside = next(snapshot for snapshot in before if snapshot.scope == "give_number")
        self.assertEqual(inside.globals, (("give_number", "<function give_number>"),))
        self.assertEqual(inside.locals, ())
        self.assertEqual(helper.variable_lines(inside), ["(no variables in this call)"])
        self.assertNotIn("result", dict(inside.globals))
        returned = next(snapshot for snapshot in view.seen if snapshot.status == "Returned")
        self.assertEqual(returned.result, "give_number returned 7")
        self.assertNotIn("result", dict(returned.globals))
        at_print = next(snapshot for snapshot in before if snapshot.line == 4)
        self.assertEqual(dict(at_print.globals)["result"], "7")
        self.assertEqual(dict(at_print.globals)["give_number"], "<function give_number>")

    def test_nested_python_function_callback_alias_rebind_delete_and_frozen_history(self):
        source = ("def outer(callback):\n    def inner():\n        return callback()\n"
                  "    alias=inner\n    return alias\ndef seed():\n    return 1\n"
                  "factory=outer(seed)\nold=factory\nfactory=7\ndel old\ndone=True\n")
        status, view = self.record_fixture(source)
        self.assertEqual(status, 0)
        before = [snapshot for snapshot in view.seen if snapshot.status == "Before line"]
        entry = next(snapshot for snapshot in before if snapshot.line == 2)
        self.assertEqual(entry.locals, (("callback", "<function seed>"),))
        self.assertEqual(helper.variable_lines(entry), ["Parameters", "  callback → seed (function)"])
        nested = next(snapshot for snapshot in before if snapshot.line == 5)
        self.assertEqual(dict(nested.locals)["inner"], "<function inner>")
        self.assertEqual(dict(nested.locals)["alias"], "<function inner>")
        self.assertFalse(any(snapshot.scope in ("seed", "inner") for snapshot in view.seen))
        original = next(snapshot for snapshot in before if snapshot.line == 10)
        self.assertEqual(dict(original.globals)["factory"], "<function inner>")
        reassigned = next(snapshot for snapshot in before if snapshot.line == 11)
        self.assertEqual(dict(reassigned.globals)["factory"], "7")
        self.assertEqual(dict(reassigned.globals)["old"], "<function inner>")
        after_delete = next(snapshot for snapshot in before if snapshot.line == 12)
        self.assertNotIn("old", dict(after_delete.globals))
        view.session.position = view.session.history.index(original)
        self.assertEqual(dict(view.session.current.globals)["factory"], "<function inner>")
        self.assertEqual(dict(view.session.current.globals)["old"], "<function inner>")

    @unittest.skipUnless(os.name == "posix", "PTY uses POSIX")
    def test_companion_python_function_binding_and_back_before_definition(self):
        script = self.fixture("def give_number(box_weights):\n    return box_weights[0]\nresult=give_number([7, 2])\nprint(result)\n")
        main = Terminal(script)
        memory = None
        try:
            main.wait_step(0, 1)
            memory = Terminal(script, memory=True, runtime=main.runtime)
            memory.wait_for("(no variables)")
            main.send("\n")
            after_def = memory.wait_for("Functions\n  give_number")
            self.assertNotIn("result = 7", after_def)
            main.send("\n")
            inside = memory.wait_for("Parameters\n  box_weights = [7, 2]")
            self.assertIn("Inside give_number()", inside)
            self.assertNotIn("Functions outside this call", inside)
            self.assertNotRegex(inside, r"(?m)^  give_number$")
            self.assertNotIn("<function give_number>", inside)
            self.assertNotIn("(no variables)", inside)
            self.assertNotIn("result = 7", inside)
            main.send("\n")
            memory.wait_for("give_number returned 7")
            main.send("\n")
            memory.wait_for("result = 7")
            main.send("bbbb")
            initial = memory.wait_for("(no variables)")
            self.assertIn("Step 0/5 | Line 1", initial)
            self.assertNotIn("<function give_number>", initial)
            main.send("q")
            self.assertEqual(main.wait_exit(), 0)
            memory.wait_for("Waiting for a lesson")
            memory.send("q")
            self.assertEqual(memory.wait_exit(), 0)
            memory.assert_restored(self)
            main.assert_restored(self)
        finally:
            if memory is not None:
                memory.close()
            main.close()

    def test_preview_kinds_grouping_spacing_and_frozen_rebinding(self):
        source = "x=(items[0], mapping['cat'], tup[0], text[0], mapping['nest'][0])\n"
        namespace = {"items": [3], "mapping": {"cat": 7, "nest": (8,9)}, "tup": (4,), "text": "ab"}
        session = helper.Session("fixture.py", source)
        first = session.capture(namespace, self.preview_frame(namespace))
        kinds = dict(first.preview_kinds)
        self.assertEqual(kinds["items[0]"], "List preview")
        self.assertEqual(kinds["mapping['cat']"], "Dictionary preview")
        self.assertEqual(kinds["tup[0]"], "Tuple preview")
        self.assertEqual(kinds["text[0]"], "String preview")
        self.assertEqual(kinds["mapping['nest'][0]"], "Tuple preview")
        self.assertEqual(kinds["mapping['nest']"], "Dictionary preview")
        lines = helper.variable_lines(first)
        for heading in ("List preview", "Dictionary preview", "Tuple preview", "String preview"):
            self.assertEqual(lines[lines.index(heading) - 1], "")
        namespace["items"] = {0: "changed"}
        second = session.capture(namespace, self.preview_frame(namespace))
        self.assertEqual(dict(second.preview_kinds)["items[0]"], "Dictionary preview")
        session.move(-1)
        self.assertIs(session.current, first)
        self.assertEqual(dict(session.current.preview_kinds)["items[0]"], "List preview")
        self.assertEqual(dict(session.current.previews)["items[0]"], "3")
        unknown = helper.Session("fixture.py", "x=missing[0]\n")
        snapshot = unknown.capture({}, self.preview_frame({}))
        self.assertEqual(snapshot.preview_kinds, (("missing[0]", "Indexed values"),))

    def test_dictionary_previews_literal_variable_integer_missing_and_frozen(self):
        namespace = {"dictionary": {"cat": "chat", "dog": "chien", 0: "zero"}, "word": "dog",
                     "school_class": {"Ada": [3,2]}, "name": "Ada"}
        source = "x=(dictionary['cat'], dictionary[word], dictionary[0], dictionary['missing'], school_class[name][1])\n"
        session = helper.Session("fixture.py", source)
        before = session.capture(namespace, self.preview_frame(namespace))
        values = dict(before.previews)
        self.assertEqual(values["dictionary['cat']"], "'chat'")
        self.assertEqual(values["dictionary[word]"], "'chien'")
        self.assertEqual(values["dictionary[0]"], "'zero'")
        self.assertEqual(values["dictionary['missing']"], "<missing key>")
        self.assertEqual(values["school_class[name][1]"], "2")
        namespace["dictionary"]["cat"] = "changed"
        namespace["school_class"]["Ada"][1] = 9
        session.capture(namespace, self.preview_frame(namespace))
        session.move(-1)
        self.assertIs(session.current, before)
        self.assertEqual(dict(session.current.previews)["school_class[name][1]"], "2")
        spaced = helper.Session("fixture.py", "x=dictionary['a  b']\n")
        namespace = {"dictionary": {"a  b": 7}}
        self.assertEqual(spaced.capture(namespace, self.preview_frame(namespace)).previews,
                         (("dictionary['a  b']", "7"),))

    def test_dictionary_previews_reject_custom_keys_hash_equality_and_subclasses(self):
        calls = []
        class Collision:
            def __hash__(self):
                calls.append("hash")
                return hash("cat")
            def __eq__(self, other):
                calls.append("eq")
                raise AssertionError("Preview invoked equality")
        class CustomDict(dict):
            def __getitem__(self, key):
                raise AssertionError("Preview indexed subclass")
        class CustomString(str): pass
        key = Collision()
        unsafe = {key: 42}
        calls.clear()
        namespace = {"unsafe": unsafe, "safe": {"cat": 3}, "key": key,
                     "custom": CustomDict(cat=2), "subkey": CustomString("cat"),
                     "mixed": {"cat": 3, CustomString("dog"): 4},
                     "large": {n: n for n in range(helper.MAX_DICT_KEYS + 1)}}
        source = "x=(unsafe['cat'], safe[key], custom['cat'], safe[subkey], mixed['cat'], large[0])\n"
        session = helper.Session("fixture.py", source)
        snapshot = session.capture(namespace, self.preview_frame(namespace))
        self.assertEqual(snapshot.previews, (("large[0]", "<dictionary preview limit>"),))
        self.assertEqual(calls, [])

    def test_slice_previews_bounds_steps_types_and_limits(self):
        namespace = {"arr": [0,1,2,3,4,5], "tup": (0,1,2,3), "word": "abcd", "start": 2, "step": 2}
        source = "x=(arr[:], arr[1:3], arr[:-1], arr[start:], arr[::step], tup[1:3], word[1:3], arr[3:1])\n"
        session = helper.Session("fixture.py", source)
        values = dict(session.capture(namespace, self.preview_frame(namespace)).previews)
        self.assertEqual(values, {"arr[:]": "[0, 1, 2, 3, 4, 5]", "arr[1:3]": "[1, 2]",
                                 "arr[:-1]": "[0, 1, 2, 3, 4]", "arr[start:]": "[2, 3, 4, 5]",
                                 "arr[::step]": "[0, 2, 4]", "tup[1:3]": "(1, 2)",
                                 "word[1:3]": "'bc'", "arr[3:1]": "[]"})
        namespace["large"] = list(range(helper.MAX_SLICE_ITEMS + 1))
        session = helper.Session("fixture.py", "x=(arr[99:200], arr[::-1], arr[::0], large[:])\n")
        values = dict(session.capture(namespace, self.preview_frame(namespace)).previews)
        self.assertEqual(values["arr[99:200]"], "[]")
        self.assertEqual(values["arr[::-1]"], "[5, 4, 3, 2, 1, 0]")
        self.assertEqual(values["arr[::0]"], "<slice step is zero>")
        self.assertEqual(values["large[:]"], "<slice preview limit: 101 items>")

    def test_slices_never_invoke_custom_index_or_step_comparison(self):
        calls = []
        class Index:
            def __index__(self):
                calls.append("index")
                raise AssertionError("Custom index invoked")
            def __eq__(self, other):
                calls.append("eq")
                raise AssertionError("Custom comparison invoked")
        index = Index()
        namespace = {"arr": [0,1,2], "index": index, "custom_slice": slice(None, None, index)}
        session = helper.Session("fixture.py", "x=(arr[index:], arr[:index], arr[::index], arr[custom_slice])\n")
        self.assertEqual(session.capture(namespace, self.preview_frame(namespace)).previews, ())
        self.assertEqual(calls, [])

    def test_recursive_returns_preserve_every_value_locals_and_frozen_history(self):
        source = ("events=[]\ndef factorial(n):\n    events.append(n)\n    if n == 1:\n"
                  "        return 1\n    return n * factorial(n-1)\nanswer=factorial(4)\n")
        status, view = self.record_fixture(source)
        self.assertEqual(status, 0)
        returns = [snapshot for snapshot in view.seen if snapshot.status == "Returned"]
        self.assertEqual([snapshot.result for snapshot in returns],
                         ["factorial returned 1", "factorial returned 2", "factorial returned 6", "factorial returned 24"])
        self.assertEqual([dict(snapshot.locals)["n"] for snapshot in returns], ["1", "2", "3", "4"])
        self.assertTrue(all(snapshot.scope == "factorial" and not snapshot.previews for snapshot in returns))
        self.assertEqual(dict(view.session.current.globals)["events"], "[4, 3, 2, 1]")
        self.assertEqual(dict(view.session.current.globals)["answer"], "24")
        for snapshot in reversed(returns):
            view.session.position = view.session.history.index(snapshot)
            self.assertEqual(view.session.current, snapshot)
        self.assertEqual(returns[0].result, "factorial returned 1")
        status, view = self.record_fixture("def fail():\n    raise ValueError('bad')\nfail()\n")
        self.assertEqual(status, 1)
        self.assertFalse(any(snapshot.status == "Returned" for snapshot in view.seen))
        status, view = self.record_fixture("def items():\n    yield 1\nx=list(items())\n")
        self.assertEqual(status, 0)
        self.assertFalse(any(snapshot.status == "Returned" for snapshot in view.seen))

    @unittest.skipUnless(os.name == "posix", "PTY uses POSIX")
    def test_terminal_recursive_return_navigation(self):
        source = "def fact(n):\n    if n == 1:\n        return 1\n    return n*fact(n-1)\nanswer=fact(4)\nprint('once')\n"
        terminal = Terminal(self.fixture(source))
        try:
            terminal.wait_for("Variables")
            terminal.send("\n" * 10)
            first = terminal.wait_for("fact returned 1")
            self.assertIn("n = 1", first)
            self.assertIn("Returned", first)
            terminal.send("b")
            historical = terminal.wait_for("History")
            self.assertNotIn("fact returned 1", historical)
            terminal.send("\n")
            terminal.wait_for("fact returned 1")
            terminal.send("\n")
            terminal.wait_for("fact returned 2")
            terminal.send("b")
            terminal.wait_for("fact returned 1")
            terminal.send("\n")
            terminal.wait_for("fact returned 2")
            terminal.send("r")
            completed = terminal.wait_for("Completed")
            self.assertIn("answer = 24", completed)
            # The source also contains 'once'; inspect only the output pane.
            right = "\n".join(line.split("│", 1)[-1] for line in completed.splitlines() if "│" in line)
            self.assertEqual(right.count("once"), 1)
            terminal.send("q")
            self.assertEqual(terminal.wait_exit(), 0)
            terminal.assert_restored(self)
        finally:
            terminal.close()

    @unittest.skipUnless(os.name == "posix", "PTY uses POSIX")
    def test_terminal_current_line_index_values_and_history(self):
        terminal = Terminal(self.fixture("prices=[3,2,1]\ni=0\nif prices[i] > prices[i + 1]:\n    prices[i],prices[i+1]=prices[i+1],prices[i]\nx=prices[i]\n"))
        try:
            initial = terminal.wait_step(0, 1)
            self.assertIn("(no variables)", initial)
            self.assertNotIn("prices = <not assigned>", initial)
            terminal.send("\n")
            first_assignment = terminal.wait_step(1, 2)
            self.assertIn("prices = [3, 2, 1]", first_assignment)
            self.assertNotIn("i = <not assigned>", first_assignment)
            terminal.send("\n")
            before = terminal.wait_for("prices[i + 1] = 2")
            self.assertIn("List preview", before)
            left_rows = [line.split("│", 1)[0].rstrip() for line in before.splitlines()]
            group_row = next(index for index, line in enumerate(left_rows) if line == "List preview")
            self.assertEqual(left_rows[group_row - 1], "")
            self.assertIn("prices[i] = 3", before)
            self.assertNotIn("Variables (global)", before)
            terminal.send("\n")
            terminal.wait_for("prices[i+1] = 2")
            terminal.send("\n")
            terminal.wait_for("prices[i] = 2")
            terminal.send("b")
            terminal.wait_for("prices[i] = 3")
            terminal.send("q")
            self.assertEqual(terminal.wait_exit(), 0)
            terminal.assert_restored(self)
        finally:
            terminal.close()

    @unittest.skipUnless(os.name == "posix", "PTY uses POSIX")
    def test_terminal_panes_history_joined_output_and_cleanup(self):
        for rows, columns in ((16, 110), (30, 120), (12, 70)):
            script = self.fixture("first=input('First: ')\nsecond=input('Second: ')\nfor letter in first+second:\n    print(letter,end='')\n")
            terminal = Terminal(script, rows, columns)
            try:
                initial = terminal.wait_step(0, 1)
                self.assertIn("(no variables)", initial)
                self.assertIn("Program input/output", initial)
                self.assertNotIn("second =", initial)
                terminal.send("\n")
                terminal.wait_for("Input: Enter submit")
                terminal.send("505x\x7f0\n")
                terminal.wait_for("first = '5050'")
                terminal.send("b")
                historical = terminal.wait_for("Step 0/Input needed | Line 1 | Next line: 2")
                self.assertIn("(no variables)", historical)
                self.assertNotIn("First: 5050", historical)
                terminal.send("\n")
                terminal.wait_for("first = '5050'")
                terminal.send("\n")
                terminal.wait_for("Second:")
                terminal.send("5050\n")
                if columns < 78:
                    terminal.wait_step(2, 3)
                    terminal.send("\x1b[6~")  # PgDn reveals the lower variable rows.
                terminal.wait_for("second = '5050'")
                terminal.send("r")
                completed = terminal.wait_for("Completed")
                self.assertIn("50505050", completed)
                self.assertEqual(completed.count("First: 5050"), 1)
                self.assertEqual(completed.count("Second: 5050"), 1)
                self.assertNotIn("[PROGRAM", completed)
                self.assertNotRegex(completed, r"(?m)^>\s+\d")
                terminal.send("q")
                self.assertEqual(terminal.wait_exit(), 0)
                terminal.assert_restored(self)
            finally:
                terminal.close()

    @unittest.skipUnless(os.name == "posix", "PTY uses POSIX")
    def test_terminal_resize_stacks_panes(self):
        import fcntl
        import struct
        terminal = Terminal(self.fixture("value=1\n"))
        try:
            terminal.wait_step(0, 1)
            terminal.raw = b""
            terminal.rows, terminal.columns = 12, 70
            fcntl.ioctl(terminal.slave, terminal.termios.TIOCSWINSZ, struct.pack("HHHH", 12, 70, 0, 0))
            terminal.process.send_signal(signal.SIGWINCH)
            screen = terminal.wait_for("Program input/output")
            self.assertNotIn("│", screen)
            self.assertIn("(no variables)", screen)
            self.assertNotIn("value = <not assigned>", screen)
            terminal.send("q")
            self.assertEqual(terminal.wait_exit(), 0)
            terminal.assert_restored(self)
        finally:
            terminal.close()

    @unittest.skipUnless(os.name == "posix", "PTY uses POSIX")
    def test_terminal_q_r_b_input_and_ctrl_c_restoration(self):
        for value in ("q", "r", "b"):
            terminal = Terminal(self.fixture("value=input('Data: ')\nprint('received:',value)\n"))
            try:
                terminal.wait_step(0, 1)
                terminal.send("r")
                terminal.wait_for("Input: Enter submit")
                terminal.send(value + "\n")
                terminal.wait_step(1, 2)
                terminal.send("r")
                terminal.wait_for("received: " + value)
                terminal.wait_for("Completed")
                terminal.send("q")
                self.assertEqual(terminal.wait_exit(), 0)
                terminal.assert_restored(self)
            finally:
                terminal.close()
        for at_input in (False, True):
            terminal = Terminal(self.fixture("value=input('Data: ')\n"))
            try:
                terminal.wait_step(0, 1)
                if at_input:
                    terminal.send("\n")
                    terminal.wait_for("Input: Enter submit")
                terminal.process.send_signal(signal.SIGINT)
                self.assertEqual(terminal.wait_exit(), 130)
                terminal.assert_restored(self)
            finally:
                terminal.close()


if __name__ == "__main__":
    unittest.main()
