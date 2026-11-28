#!/usr/bin/env python3
"""Small trusted-file teaching stepper, with a stable terminal view."""

import ast
import bdb
import builtins
from dataclasses import dataclass, replace
from inspect import CO_ASYNC_GENERATOR, CO_COROUTINE, CO_GENERATOR, CO_OPTIMIZED, CO_VARARGS, CO_VARKEYWORDS
import os
from pathlib import Path
import sys
import textwrap
import time
import tokenize
import traceback
import types

import step_companion

MAX_ITEMS = 6
MAX_NAMES = 40
MAX_VALUE = 180
MAX_HISTORY = 300
MAX_TRANSCRIPT = 32768
MAX_PREVIEWS = 8
MAX_DICT_KEYS = 256
MAX_SLICE_ITEMS = 100
BUILTIN_LEN = builtins.len
TYPE_NAME = type.__dict__["__name__"].__get__
TYPE_MODULE = type.__dict__["__module__"].__get__
OBJECT_PREVIEW_MODULES = {
    "Response": "requests.models",
    "BeautifulSoup": "bs4",
    "Tag": "bs4.element",
    "ResultSet": "bs4.element",
}
TAG_PREVIEW_LIMIT = 32
TAG_ATTRIBUTE_ESCAPES = {"&": "&amp;", '"': "&quot;", "<": "&lt;", ">": "&gt;"}
MAX_OBJECT_FIELDS = 48


def loaded_class(module_name, class_name):
    module = sys.modules.get(module_name)
    if type(module) is types.ModuleType:
        return module.__dict__.get(class_name)
    return None


def preview_field(fields, name):
    """Read a bounded set of stored fields without hashing or comparing custom keys."""
    if issubclass(type(fields), dict):
        try:
            for index, (key, value) in enumerate(dict.items(fields)):
                if index >= MAX_OBJECT_FIELDS:
                    break
                if type(key) is str and key == name:
                    return value
        except RuntimeError:
            return None  # The dictionary changed during iteration.
    return None


def stored_field(value, owner, name):
    """Read the library's instance dictionary through its original descriptor."""
    if type(owner) is not type or not issubclass(type(value), owner):
        return None
    descriptor = owner.__dict__.get("__dict__")
    if type(descriptor) is types.GetSetDescriptorType and descriptor.__objclass__ is owner:
        return preview_field(descriptor.__get__(value), name)
    return None


def tag_class_preview(classes):
    more = False
    if issubclass(type(classes), list):
        words = list.__getitem__(classes, slice(0, 4))
        if any(type(word) is not str for word in words):
            return ""
        more = list.__len__(classes) > len(words)
        classes = " ".join(word[:TAG_PREVIEW_LIMIT + 1] for word in words)
    if type(classes) is not str or not classes:
        return ""

    parts = []
    remaining = TAG_PREVIEW_LIMIT
    for character in classes[:TAG_PREVIEW_LIMIT]:
        if character.isprintable():
            escaped = TAG_ATTRIBUTE_ESCAPES.get(character, character)
        else:
            escaped = ascii(character)[1:-1]
        if len(escaped) > remaining:
            more = True
            break
        parts.append(escaped)
        remaining -= len(escaped)
    if more or len(classes) > TAG_PREVIEW_LIMIT:
        parts.append("...")
    return ' class="' + "".join(parts) + '"'


def object_preview(value, kind, name):
    """Only inspect exact classes exported by optional libraries already in use."""
    if type(kind) is not type or type(name) is not str:
        return None
    module_name = OBJECT_PREVIEW_MODULES.get(name)
    if module_name is None:
        return None
    declared_module = TYPE_MODULE(kind)
    if type(declared_module) is not str or declared_module != module_name:
        return None
    if kind is not loaded_class(module_name, name):
        return None

    if name == "Response":
        status = stored_field(value, kind, "status_code")
        if type(status) is int and 100 <= status <= 999:
            return f"Response (HTTP {status})"
        return None
    if name == "ResultSet":
        if issubclass(kind, list):
            count = list.__len__(value)
            return f"ResultSet ({count} {'match' if count == 1 else 'matches'})"
        return None

    owner = loaded_class("bs4.element", "PageElement")
    if name == "BeautifulSoup":
        xml = stored_field(value, owner, "is_xml")
        if type(xml) is bool:
            return f"BeautifulSoup (parsed {'XML' if xml else 'HTML'} document)"
        return None

    tag = stored_field(value, owner, "name")
    if type(tag) is not str or not tag:
        return None
    sample = tag[:TAG_PREVIEW_LIMIT]
    if not sample.isprintable() or any(char in " <>/=\"'`" for char in sample):
        return None
    if len(tag) > TAG_PREVIEW_LIMIT:
        sample += "..."
    attrs = stored_field(value, owner, "attrs")
    classes = tag_class_preview(preview_field(attrs, "class"))
    return f"Tag (<{sample}{classes}>)"


def format_value(value, depth=0, seen=None):
    """Freeze a bounded value preview without calling custom repr or properties."""
    kind = type(value)
    if value is None or kind is bool or kind is float or kind is complex:
        return repr(value)
    if kind is int:
        return repr(value) if value.bit_length() <= 1024 else "<int: %s bits>" % value.bit_length()
    if kind is str or kind is bytes or kind is bytearray:
        sample = value[:100]
        result = repr(sample)
        return result + (" ... (%s total)" % len(value) if len(value) > 100 else "")
    if kind is list or kind is tuple or kind is dict or kind is set or kind is frozenset:
        if depth >= 3:
            return "<%s: %s items>" % (kind.__name__, len(value))
        seen = set() if seen is None else seen
        if id(value) in seen:
            return "<cycle>"
        seen.add(id(value))
        try:
            parts = []
            iterator = iter(value.items()) if kind is dict else iter(value)
            for index, item in enumerate(iterator):
                if index >= MAX_ITEMS:
                    parts.append("...")
                    break
                if kind is dict:
                    key, member = item
                    parts.append("%s: %s" % (format_value(key, depth + 1, seen),
                                             format_value(member, depth + 1, seen)))
                else:
                    parts.append(format_value(item, depth + 1, seen))
            if kind is dict:
                result = "{" + ", ".join(parts) + "}"
            elif kind is list:
                result = "[" + ", ".join(parts) + "]"
            elif kind is tuple:
                result = "(" + ", ".join(parts) + ("," if len(value) == 1 else "") + ")"
            else:
                result = ("set()" if not value else "{" + ", ".join(parts) + "}")
                if kind is frozenset:
                    result = "frozenset(" + result + ")"
            return result if len(result) <= MAX_VALUE else result[:MAX_VALUE] + "..."
        finally:
            seen.remove(id(value))
    if kind is types.FunctionType:
        return "<function %s>" % value.__name__
    if kind is types.ModuleType:
        name = value.__dict__.get("__name__", "?")
        return "<module %s>" % (name if type(name) is str else "?")
    # Read the name through type to bypass a custom metaclass override.
    name = TYPE_NAME(kind)
    preview = object_preview(value, kind, name)
    if preview is not None:
        return preview
    label = str.__getitem__(name, slice(0, 64))
    if not label.isprintable():
        label = repr(label)[1:-1]
    if str.__len__(name) > 64 or len(label) > 64:
        label = label[:64] + "..."
    return "<%s object>" % label



def data_values(namespace):
    values = {}
    for name, value in namespace.items():
        if type(name) is not str or name.startswith("__"):
            continue
        kind = type(value)
        if (kind is types.ModuleType or kind is types.BuiltinFunctionType or
                kind is types.MethodType or issubclass(kind, type)):
            continue
        values[name] = format_value(value)
    result = sorted(values.items())
    if len(result) > MAX_NAMES:
        result = result[:MAX_NAMES] + [("...", "<%s additional names omitted>" % (len(result) - MAX_NAMES))]
    return tuple(result)



class UnavailablePreview(Exception):
    pass


class UnsupportedPreview(Exception):
    pass


def supported_expression(node, depth=0):
    """A deliberately small syntax whitelist, not a Python evaluator."""
    if depth > 8:
        return False
    if isinstance(node, ast.Name):
        return True
    if isinstance(node, ast.Constant):
        return type(node.value) in (int, str)
    if isinstance(node, ast.Call):
        return (isinstance(node.func, ast.Name) and node.func.id == "len" and
                len(node.args) == 1 and not node.keywords and
                supported_expression(node.args[0], depth + 1))
    if isinstance(node, ast.Slice):
        return all(bound is None or supported_expression(bound, depth + 1)
                   for bound in (node.lower, node.upper, node.step))
    if isinstance(node, ast.Subscript):
        return supported_expression(node.value, depth + 1) and supported_expression(node.slice, depth + 1)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        return supported_expression(node.operand, depth + 1)
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub)):
        return supported_expression(node.left, depth + 1) and supported_expression(node.right, depth + 1)
    return False


def indexed_expressions(tree, source):
    """Index approved previews by their own span, never a parent statement."""
    result = {}
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Subscript, ast.Call)) or not supported_expression(node):
            continue
        key = ast.unparse(node)  # Syntax only, also deduplicates spacing/store context.
        segment = ast.get_source_segment(source, node).strip()
        label = (key if "\n" in segment else segment)[:120]
        for line in range(node.lineno, node.end_lineno + 1):
            entries = result.setdefault(line, [])
            if len(entries) < MAX_PREVIEWS and all(entry[0] != key for entry in entries):
                entries.append((key, label, node))
    return result


def line_previews(expressions, frame):
    if frame is None or not expressions:
        return (), ()
    namespace, local = frame.f_globals, frame.f_locals
    optimized = bool(frame.f_code.co_flags & CO_OPTIMIZED)
    if type(local) is not dict and not optimized:
        return (), ()  # A custom class namespace may implement arbitrary lookups.
    declared_local = frame.f_code.co_varnames + frame.f_code.co_cellvars + frame.f_code.co_freevars

    def integer(value):
        if type(value) is not int:
            raise UnsupportedPreview
        if value.bit_length() > 1024:
            raise UnavailablePreview("index too large")
        return value

    def safe_key(value):
        return ((type(value) is str and len(value) <= 4096) or
                (type(value) is int and value.bit_length() <= 1024))

    preview_node, preview_kind = None, "Indexed values"

    def resolve(node):
        nonlocal preview_kind
        if isinstance(node, ast.Name):
            if node.id in local:
                return local[node.id]
            if optimized and node.id in declared_local:
                raise UnavailablePreview("not assigned")
            if node.id in namespace:
                return namespace[node.id]
            if node.id == "len" and type(frame.f_builtins) is dict and "len" in frame.f_builtins:
                return frame.f_builtins["len"]
            raise UnavailablePreview("not assigned")
        if isinstance(node, ast.Call):
            if node is preview_node:
                preview_kind = "Length preview"
            if resolve(node.func) is not BUILTIN_LEN:
                raise UnsupportedPreview
            argument = resolve(node.args[0])
            if type(argument) not in (list, tuple, str, dict, set, frozenset, bytes, bytearray, range):
                raise UnsupportedPreview
            try:
                return BUILTIN_LEN(argument)
            except OverflowError:
                raise UnavailablePreview("length too large") from None
        if isinstance(node, ast.Constant):
            return node.value if type(node.value) is str else integer(node.value)
        if isinstance(node, ast.UnaryOp):
            value = integer(resolve(node.operand))
            return value if isinstance(node.op, ast.UAdd) else -value
        if isinstance(node, ast.BinOp):
            left, right = integer(resolve(node.left)), integer(resolve(node.right))
            return integer(left + right if isinstance(node.op, ast.Add) else left - right)
        if isinstance(node, ast.Slice):
            bounds = [None if bound is None else integer(resolve(bound))
                      for bound in (node.lower, node.upper, node.step)]
            return slice(*bounds)
        if isinstance(node, ast.Subscript):
            container = resolve(node.value)
            if type(container) not in (list, tuple, str, dict):
                raise UnsupportedPreview
            if node is preview_node:
                preview_kind = {list: "List preview", tuple: "Tuple preview",
                                str: "String preview", dict: "Dictionary preview"}[type(container)]
            index = resolve(node.slice)
            if type(container) is dict:
                if not safe_key(index):
                    raise UnsupportedPreview
                if len(container) > MAX_DICT_KEYS:
                    raise UnavailablePreview("dictionary preview limit")
                # A safe lookup key alone is insufficient: a colliding custom
                # stored key could run __eq__. Inspect every key first.
                if not all(safe_key(key) for key in container):
                    raise UnsupportedPreview
                try:
                    return container[index]
                except KeyError:
                    raise UnavailablePreview("missing key") from None
            if type(index) is slice:
                for bound in (index.start, index.stop, index.step):
                    if bound is not None:
                        integer(bound)
                if index.step == 0:
                    raise UnavailablePreview("slice step is zero")
                count = len(range(*index.indices(len(container))))
                if count > MAX_SLICE_ITEMS:
                    raise UnavailablePreview("slice preview limit: %s items" % count)
                return container[index]
            index = integer(index)
            if not -len(container) <= index < len(container):
                raise UnavailablePreview("out of range")
            return container[index]
        raise UnsupportedPreview

    result, kinds = [], []
    for _, label, node in expressions:
        preview_node, preview_kind = node, "Indexed values"
        try:
            value = format_value(resolve(node))
        except UnsupportedPreview:
            continue
        except UnavailablePreview as exc:
            value = "<%s>" % exc
        result.append((label, value))
        kinds.append((label, preview_kind))
    return tuple(result), tuple(kinds)


@dataclass(frozen=True)
class Snapshot:
    number: int
    line: object
    scope: str
    globals: tuple
    locals: tuple
    transcript: str
    status: str
    result: str = ""
    output_omitted: bool = False
    previews: tuple = ()
    preview_kinds: tuple = ()
    parameters: tuple = ()


class Session:
    def __init__(self, filename, source):
        self.filename = filename
        self.source = source.splitlines()
        tree = ast.parse(source)
        self.expressions = indexed_expressions(tree, source)
        self.history = []
        self.position = 0
        self.count = 0
        self.transcript = ""
        self.output_omitted = False
        self.running = False
        self.recording = True
        self.barrier = "Recording"
        self.review_start = 1
        self.finished = False
        self.result = ""
        self.variable_offset = 0
        self.source_offset = 0

    @property
    def current(self):
        return self.history[self.position]

    def write(self, text):
        self.transcript += text
        if len(self.transcript) > MAX_TRANSCRIPT:
            self.transcript = self.transcript[-MAX_TRANSCRIPT:]
            self.output_omitted = True

    def capture(self, namespace, frame=None, status="Before line"):
        self.count += 1
        line = frame.f_lineno if frame is not None else None
        local_scope = frame is not None and frame.f_locals is not frame.f_globals
        local_values = data_values(frame.f_locals) if local_scope else ()
        parameters = ()
        if local_scope and isinstance(frame.f_code, types.CodeType) and frame.f_code.co_flags & CO_OPTIMIZED:
            code = frame.f_code
            count = code.co_argcount + code.co_kwonlyargcount
            count += bool(code.co_flags & CO_VARARGS) + bool(code.co_flags & CO_VARKEYWORDS)
            visible_names = dict(local_values)
            parameters = tuple(name for name in code.co_varnames[:count] if name in visible_names)
        previews, kinds = (line_previews(self.expressions.get(line, ()), frame)
                           if status == "Before line" else ((), ()))
        snapshot = Snapshot(
            self.count, line, frame.f_code.co_name if local_scope else "global",
            data_values(namespace),
            local_values,
            self.transcript, status, self.result, self.output_omitted,
            previews, kinds, parameters,
        )
        self.result = ""
        self.history.append(snapshot)
        if len(self.history) > MAX_HISTORY:
            del self.history[0]
        self.position = len(self.history) - 1
        self.variable_offset = 0
        return snapshot

    def halt(self, namespace, status):
        """End an incomplete run without inventing another execution step."""
        if not self.history:
            self.capture(namespace, status=status)
        else:
            self.history[-1] = replace(self.history[-1], line=None, status=status,
                                       transcript=self.transcript, globals=data_values(namespace),
                                       previews=(), preview_kinds=())
            self.position = len(self.history) - 1
        self.running = False
        self.recording = False
        self.barrier = status

    def move(self, amount):
        self.position = max(0, min(len(self.history) - 1, self.position + amount))
        self.variable_offset = 0


def variable_lines(snapshot):
    lines = []
    groups = []
    if snapshot.scope != "global":
        local_values = dict(snapshot.locals)
        parameters = []
        for name in snapshot.parameters:
            if name in local_values:
                bindings, functions = split_bindings(((name, local_values[name]),))
                parameters.extend(bindings or [functions[0] + " (function)"])
        bindings, functions = split_bindings(
            (name, value) for name, value in snapshot.locals if name not in snapshot.parameters
        )
        if not (parameters or bindings or functions or snapshot.result):
            lines.append("(no variables in this call)")
        groups.append(("Parameters", parameters))
        groups.append(("Local variables", bindings))
        groups.append(("Functions in this call", functions))
        bindings, _ = split_bindings(snapshot.globals)
        groups.append(("Variables outside this function", bindings))
    else:
        bindings, functions = split_bindings(snapshot.globals)
        lines.extend(bindings)
        groups.append(("Functions", functions))
    if snapshot.result:
        lines.append(snapshot.result)
    for heading, values in groups:
        if values:
            if lines:
                lines.append("")
            lines.append(heading)
            lines.extend("  " + value for value in values)
    if snapshot.previews:
        kinds = dict(snapshot.preview_kinds)
        groups = {}
        for label, value in snapshot.previews:
            groups.setdefault(kinds.get(label, "Indexed values"), []).append((label, value))
        for heading, values in groups.items():
            if lines:
                lines.append("")
            lines.append(heading)
            lines.extend("  %s = %s" % pair for pair in values)
    return lines or ["(no variables)"]


def split_bindings(bindings):
    variables, functions = [], []
    for name, value in bindings:
        if value.startswith("<function ") and value.endswith(">"):
            function_name = value[len("<function "):-1]
            functions.append(name if name == function_name else f"{name} → {function_name}")
        else:
            variables.append(f"{name} = {value}")
    return variables, functions


def step_counter(snapshot, session=None):
    if session is None:
        return "Step %s" % (snapshot.number - 1)
    total = session.count - 1 if session.finished else ("Input needed" if session.barrier == "Input needed" else "Pending")
    return "Step %s/%s" % (snapshot.number - 1, total)


def step_label(session, snapshot):
    label = step_counter(snapshot, session)
    if snapshot.line is not None:
        label += " | Line %s" % snapshot.line
        if snapshot.status == "Returned":
            label += "  Returned"
    else:
        label += " | " + snapshot.status
    index = snapshot.number - session.history[0].number
    if 0 <= index < len(session.history) - 1:
        successor = session.history[index + 1]
        if successor.line is not None:
            label += " | Next line: %s" % successor.line
            if successor.status == "Returned":
                label += " (return)"
        elif session.finished:
            label += " | Next line: End"
        if not session.recording:
            label += "  History"
    elif session.barrier == "Input needed":
        label += " | Next line: Input needed"
    if session.recording:
        label += "  Recording"
    elif session.barrier == "Pending" and not session.finished:
        label += "  Pending"
    return label


def paint_memory(session, snapshot, left_height, left_width, put):
    data = variable_lines(snapshot)
    capacity = max(1, left_height - 7)
    offset = min(session.variable_offset, max(0, len(data) - 1))
    shown = data[offset:offset + capacity]
    heading = "Variables" if snapshot.scope == "global" else f"Inside {snapshot.scope}()"
    if len(data) > capacity:
        heading += " %s-%s/%s" % (offset + 1, offset + len(shown), len(data))
    put(0, 0, heading, left_width)
    for y, text in enumerate(shown, 1):
        put(y, 0, text, left_width)
    # Exactly two blank rows between variable values and the source heading.
    source_y = len(shown) + 3
    available = max(0, left_height - source_y - 1)
    first = getattr(session, "source_first", 1)
    horizontal = getattr(session, "source_offset", 0)
    selected = snapshot.line - first if snapshot.line is not None else None
    if selected is not None and 0 <= selected < len(session.source) and available:
        if getattr(session, "wrap_source", False):
            put(source_y, 0, "Source: " + Path(session.filename).name + "  (W unwrap)", left_width)
            paint_wrapped_source(session.source, first, selected, available, left_width,
                                 source_y + 1, put)
            return
        start = max(0, selected - available // 2)
        start = min(start, max(0, len(session.source) - available))
        visible = session.source[start:start + available]
        clipped = horizontal > 0 or any(len(source.expandtabs(4)) + 6 > left_width for source in visible)
        heading = "Source [ ] scroll: " if clipped else "Source: "
        put(source_y, 0, heading + Path(session.filename).name, left_width)
        for offset, source in enumerate(visible):
            number = first + start + offset
            prefix = "%s %3s " % (">" if number == snapshot.line else " ", number)
            put(source_y + 1 + offset, 0, prefix + source.expandtabs(4)[horizontal:], left_width)
    else:
        put(source_y, 0, "Source: " + Path(session.filename).name, left_width)
        if available:
            put(source_y + 1, 0, snapshot.status, left_width)


def paint_wrapped_source(source, first, selected, height, width, y, put):
    digits = max(3, len(str(first + len(source) - 1)))
    body_width = max(1, width - digits - 3)

    def line_rows(index, limit):
        number = first + index
        body = source[index].expandtabs(4)
        result = []
        for start in range(0, max(1, min(len(body), limit * body_width)), body_width):
            if start:
                mark = ">>" if index == selected else "·"
            else:
                mark = ">" if index == selected else ""
            result.append(f"{mark:<2}{number:>{digits}} {body[start:start + body_width]}")
        return result

    before = []
    budget = height // 2
    for index in range(selected - 1, max(-1, selected - budget - 1), -1):
        block = line_rows(index, budget + 1)
        if len(block) > budget:
            # Show only complete preceding lines. Keep room for the selected line.
            break
        before[0:0] = block
        budget -= len(block)
    rows = before
    for index in range(selected, min(len(source), selected + height)):
        rows.extend(line_rows(index, height - len(rows)))
        if len(rows) >= height:
            break
    for offset, row in enumerate(rows):
        put(y + offset, 0, row, width)


def layout(session, rows, columns, preview=None, input_cursor=None, output_only=False):
    """Build the visible screen. Drawing has no execution or history effects."""
    snapshot = session.current if preview is None else preview
    rows, columns = max(1, rows), max(1, columns)
    screen = [" " * columns for _ in range(rows)]
    def put(y, x, text, width):
        if 0 <= y < rows and 0 <= x < columns:
            text = str(text).replace("\t", "    ")[:max(0, min(width, columns - x))]
            screen[y] = screen[y][:x] + text + screen[y][x + len(text):]
    if input_cursor is not None:
        footer = "Input: Enter submit · Backspace edit · Ctrl+C stop"
    else:
        # Keep each key next to its description when the footer wraps.
        footer = "←/B\u00a0Back  →/Enter\u00a0Next  R\u00a0Skip  Q\u00a0Quit"
        if not output_only:
            footer = step_label(session, snapshot) + "  " + footer + "  Pg↑↓ Vars"
            if session.history[0].number > 1:
                footer += "  Oldest %s" % (session.history[0].number - 1)
    footer_rows = textwrap.wrap(footer, width=max(1, columns - 1))[:max(1, rows - 2)]
    footer_start = rows - len(footer_rows)
    stacked = columns < 78
    if output_only:
        left_width = 0
        left_height = 0
        output_y, output_x, output_h, output_w = 0, 0, footer_start, max(1, columns - 1)
    elif stacked:
        left_width = columns
        left_height = min(max(0, footer_start - 2), max(4, (footer_start - 1) * 2 // 3))
        output_y, output_x, output_h, output_w = left_height, 0, footer_start - left_height, max(1, columns - 1)
    else:
        left_width = min(columns - 27, max(34, columns * 72 // 100))
        left_height = footer_start
        output_y, output_x, output_h, output_w = 0, left_width + 3, footer_start, columns - left_width - 4
        for y in range(footer_start):
            put(y, left_width + 1, "│", 1)
    if not output_only and left_height >= 2:
        paint_memory(session, snapshot, left_height, left_width, put)
    title = textwrap.wrap("Program input/output", width=output_w)
    if snapshot.output_omitted:
        title.extend(textwrap.wrap("Earlier output omitted", width=output_w))
    title = title[:max(0, output_h - 1)]
    for offset, line in enumerate(title):
        put(output_y + offset, output_x, line, output_w)
    body_y = output_y + len(title)
    body_h = max(0, output_h - len(title))
    text = snapshot.transcript.replace("\r\n", "\n").replace("\r", "").expandtabs(4)
    wrapped = []
    for line in text.split("\n"):
        wrapped.extend([line[index:index + max(1, output_w)] for index in range(0, len(line), max(1, output_w))] or [""])
    visible_start = max(0, len(wrapped) - body_h)
    cursor_line, cursor_column = len(wrapped) - 1, len(wrapped[-1])
    if input_cursor is not None:
        prefix = snapshot.transcript[:input_cursor].replace("\r\n", "\n").replace("\r", "").expandtabs(4)
        prefix_lines = []
        for line in prefix.split("\n"):
            prefix_lines.extend([line[index:index + max(1, output_w)] for index in range(0, len(line), max(1, output_w))] or [""])
        cursor_line, cursor_column = len(prefix_lines) - 1, len(prefix_lines[-1])
        visible_start = min(visible_start, cursor_line)
    for offset, line in enumerate(wrapped[visible_start:visible_start + body_h]):
        put(body_y + offset, output_x, line, output_w)
    for offset, line in enumerate(footer_rows):
        put(footer_start + offset, 0, line.replace("\u00a0", " "), columns)
    cursor = (max(0, min(footer_start - 1, body_y + cursor_line - visible_start)),
              min(output_x + max(0, output_w - 1), output_x + cursor_column))
    return screen, cursor


class PlainView:
    """Deterministic pipe fallback; real terminals use the pane view."""
    def __init__(self, stdout, stdin):
        self.stdout, self.stdin = stdout, stdin
        self.shown_transcript = ""

    def record(self, session):
        return None

    def emit_transcript(self, text):
        if text.startswith(self.shown_transcript):
            self.stdout.write(text[len(self.shown_transcript):])
            self.shown_transcript = text
        self.stdout.flush()

    def render(self, session, force=False):
        snapshot = session.current
        self.stdout.write("\n[%s] %s:%s (%s)\n" % (step_label(session, snapshot),
                                                       session.filename, snapshot.line or "done", snapshot.scope))
        self.stdout.write("\n".join(variable_lines(snapshot)) + "\n")
        if snapshot.line is not None:
            self.stdout.write("> " + session.source[snapshot.line - 1] + "\n")
        self.emit_transcript(snapshot.transcript)

    def pause(self, session):
        while True:
            self.render(session)
            if session.finished and session.position == len(session.history) - 1:
                return "done"
            self.stdout.write("[STEP COMMAND] Enter/Next, B/Back, R/Run, Q/Quit > ")
            self.stdout.flush()
            command = self.stdin.readline()
            if command == "" or command.strip().lower() == "q":
                return "quit"
            command = command.strip().lower()
            if command == "b":
                session.move(-1)
            elif command == "r":
                session.position = len(session.history) - 1
                if not session.finished:
                    return "run"
            elif command in ("", "n"):
                if session.position < len(session.history) - 1:
                    session.move(1)
                else:
                    return "run" if command == "r" else "next"

    def write(self, session, text):
        return None

    def read_input(self, session, prompt):
        session.write(prompt)
        self.emit_transcript(session.transcript)
        answer = self.stdin.readline()
        if not answer:
            raise EOFError("EOF when reading a line")
        session.write(answer)
        self.emit_transcript(session.transcript)
        return answer.rstrip("\r\n")

    def finish(self, session):
        self.pause(session)


class TerminalView:
    def __init__(self, screen):
        import curses
        self.curses = curses
        self.screen = screen
        self.last_draw = 0
        self.pending_keys = []
        self.publisher = None
        self.screen.timeout(100)
        self.screen.keypad(True)
        curses.curs_set(0)

    def bind(self, session):
        try:
            self.publisher = step_companion.Publisher(session.filename, session.source)
        except (OSError, ValueError):
            self.publisher = None

    def close(self):
        if self.publisher is not None:
            self.publisher.close()

    def render(self, session, force=False, preview=None, editing=False, input_cursor=None):
        now = time.monotonic()
        if not force and now - self.last_draw < 0.04:
            return
        self.last_draw = now
        rows, columns = self.screen.getmaxyx()
        selected = session.current if preview is None else preview
        attached = False
        if self.publisher is not None:
            try:
                label = step_label(session, selected)
                if session.history[0].number > 1:
                    label += "  Oldest %s" % (session.history[0].number - 1)
                self.publisher.publish(selected, label)
                attached = self.publisher.attached()
            except (OSError, ValueError):
                pass
        lines, cursor = layout(session, rows, columns, preview, input_cursor, output_only=attached)
        self.screen.erase()
        for y, text in enumerate(lines):
            try:
                self.screen.addnstr(y, 0, text, max(0, columns - 1))
            except self.curses.error:
                pass  # A resize or the bottom-right cell can race a redraw.
        if editing:
            try:
                self.screen.move(*cursor)
            except self.curses.error:
                pass
        self.screen.refresh()

    def record(self, session):
        index = max(0, session.review_start - session.history[0].number)
        self.render(session, preview=session.history[min(index, len(session.history) - 1)])
        self.screen.nodelay(True)
        try:
            key = self.screen.get_wch()
            if key in ("q", "Q", "\x1b"):
                return "quit"
            self.pending_keys.append(key)
        except self.curses.error:
            pass
        finally:
            self.screen.timeout(100)
        return None

    def pause(self, session):
        while True:
            self.render(session, force=True)
            try:
                key = self.pending_keys.pop(0) if self.pending_keys else self.screen.get_wch()
            except self.curses.error:
                continue
            if key in ("q", "Q", "\x1b"):
                return "quit"
            if key in ("[", "]", self.curses.KEY_HOME, self.curses.KEY_END):
                if key == self.curses.KEY_HOME:
                    session.source_offset = 0
                elif key == self.curses.KEY_END:
                    line = session.current.line
                    session.source_offset = max(0, len(session.source[line - 1]) - 20) if line else 0
                else:
                    session.source_offset = max(0, session.source_offset + (12 if key == "]" else -12))
            elif key in (self.curses.KEY_PPAGE, self.curses.KEY_NPAGE):
                change = -3 if key == self.curses.KEY_PPAGE else 3
                session.variable_offset = max(0, min(len(variable_lines(session.current)) - 1, session.variable_offset + change))
            elif key in (self.curses.KEY_LEFT, "b", "B"):
                session.move(-1)
            elif key in ("r", "R"):
                session.position = len(session.history) - 1
                if not session.finished:
                    return "run"
            elif key in (self.curses.KEY_RIGHT, "\n", "\r", "n", "N"):
                if session.position < len(session.history) - 1:
                    session.move(1)
                elif not session.finished:
                    return "run" if key in ("r", "R") else "next"

    def write(self, session, text):
        if session.history and not session.recording:
            self.render(session, preview=replace(session.current, transcript=session.transcript))

    def read_input(self, session, prompt):
        session.write(prompt)
        buffer = []
        position = 0
        self.curses.curs_set(1)
        try:
            while True:
                preview = replace(session.current, transcript=session.transcript + "".join(buffer))
                self.render(session, force=True, preview=preview, editing=True,
                            input_cursor=len(session.transcript) + position)
                try:
                    key = self.pending_keys.pop(0) if self.pending_keys else self.screen.get_wch()
                except self.curses.error:
                    continue
                if key in ("\n", "\r") or (key == "\x04" and buffer):
                    answer = "".join(buffer)
                    session.write(answer + "\n")
                    return answer
                if key == "\x04":
                    raise EOFError("EOF when reading a line")
                if key in (self.curses.KEY_BACKSPACE, "\x7f", "\b"):
                    if position:
                        del buffer[position - 1]
                        position -= 1
                elif key == self.curses.KEY_DC:
                    if position < len(buffer):
                        del buffer[position]
                elif key == self.curses.KEY_LEFT:
                    position = max(0, position - 1)
                elif key == self.curses.KEY_RIGHT:
                    position = min(len(buffer), position + 1)
                elif key == self.curses.KEY_HOME:
                    position = 0
                elif key == self.curses.KEY_END:
                    position = len(buffer)
                elif isinstance(key, str) and key.isprintable():
                    buffer.insert(position, key)
                    position += 1
        finally:
            self.curses.curs_set(0)

    def finish(self, session):
        session.running = False
        self.pause(session)


class ProgramStream:
    def __init__(self, original, session, view):
        self.original, self.session, self.view = original, session, view

    def write(self, text):
        if not isinstance(text, str):
            raise TypeError("write() argument must be str")
        self.session.write(text)
        self.view.write(self.session, text)
        return len(text)

    def flush(self):
        return None

    def __getattr__(self, name):
        return getattr(self.original, name)


class LessonStepper(bdb.Bdb):
    def __init__(self, session, view):
        super().__init__()
        self.session, self.view = session, view
        self.requested_quit = False
        self.exception_frames = set()

    def trace_dispatch(self, frame, event, arg):
        if frame.f_code.co_filename != self.session.filename:
            return None
        if self.requested_quit:
            if event == "line":
                raise bdb.BdbQuit
            return self.trace_dispatch
        return super().trace_dispatch(frame, event, arg)

    def quit(self):
        self.requested_quit = True
        self.quitting = True
        raise bdb.BdbQuit

    def review_segment(self, barrier):
        self.session.barrier = barrier
        self.session.recording = False
        self.session.running = False
        self.session.position = max(0, self.session.review_start - self.session.history[0].number)
        self.session.position = min(self.session.position, len(self.session.history) - 1)
        if self.view.pause(self.session) == "quit":
            self.quit()
        self.session.review_start = self.session.count + 1
        self.session.recording = True
        self.session.barrier = "Recording"

    def make_room(self):
        if (len(self.session.history) >= MAX_HISTORY and
                self.session.history[0].number >= self.session.review_start):
            self.review_segment("Pending")

    def record_frame(self, frame, status="Before line"):
        self.make_room()
        self.session.capture(frame.f_globals, frame, status=status)
        if self.view.record(self.session) == "quit":
            self.quit()
        self.set_step()

    def user_line(self, frame):
        self.exception_frames.discard(id(frame))
        self.record_frame(frame)

    def user_exception(self, frame, exc_info):
        self.exception_frames.add(id(frame))

    def user_return(self, frame, value):
        flags = frame.f_code.co_flags
        ordinary_function = flags & CO_OPTIMIZED and not flags & (CO_GENERATOR | CO_COROUTINE | CO_ASYNC_GENERATOR)
        if ordinary_function and id(frame) not in self.exception_frames:
            self.session.result = "%s returned %s" % (frame.f_code.co_name, format_value(value))
            self.record_frame(frame, status="Returned")
        self.exception_frames.discard(id(frame))


def run_lesson(script, arguments=(), view=None):
    path = Path(os.path.abspath(script))
    if path.suffix != ".py" or not path.is_file():
        raise ValueError("Select an existing local .py file.")
    with tokenize.open(str(path)) as source_file:
        source = source_file.read()
    code = compile(source, str(path), "exec")
    session = Session(str(path), source)
    view = PlainView(sys.stdout, sys.stdin) if view is None else view
    if hasattr(view, "bind"):
        view.bind(session)
    stepper = LessonStepper(session, view)
    module = types.ModuleType("__main__")
    module.__file__, module.__package__, module.__spec__, module.__cached__ = str(path), None, None, None
    namespace = module.__dict__
    previous_stdout, previous_stderr = sys.stdout, sys.stderr
    previous_argv, previous_path = sys.argv, sys.path
    previous_main = sys.modules.get("__main__")
    previous_trace, previous_input = sys.gettrace(), builtins.input
    status, outcome, error = 0, "Completed", None

    def program_input(prompt="", /):
        if session.count >= session.review_start:
            stepper.review_segment("Input needed")
        session.barrier, session.recording = "Input needed", False
        try:
            return view.read_input(session, str(prompt))
        finally:
            session.barrier, session.recording = "Recording", True

    try:
        sys.argv = [script] + list(arguments)
        sys.path = [str(path.parent)] + previous_path[1:]
        sys.modules["__main__"] = module
        builtins.input = program_input
        sys.stdout = ProgramStream(previous_stdout, session, view)
        sys.stderr = ProgramStream(previous_stderr, session, view)
        stepper.reset()
        sys.settrace(stepper.trace_dispatch)
        exec(code, namespace, namespace)
    except bdb.BdbQuit as exc:
        if stepper.requested_quit:
            outcome = "Stopped"
        else:
            status, outcome, error = 1, "Error", exc
    except KeyboardInterrupt:
        status, outcome = 130, "Interrupted"
    except SystemExit as exc:
        status = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
        outcome = "Exited (%s)" % status
        if exc.code is not None and not isinstance(exc.code, int):
            message = str(exc.code) + "\n"
            session.write(message)
            view.write(session, message)
    except BaseException as exc:
        status, outcome, error = 1, "Error: " + type(exc).__name__, exc
    finally:
        sys.settrace(previous_trace)
        builtins.input = previous_input
        sys.stdout, sys.stderr = previous_stdout, previous_stderr
        sys.argv, sys.path = previous_argv, previous_path
        if previous_main is None:
            sys.modules.pop("__main__", None)
        else:
            sys.modules["__main__"] = previous_main
    if error is not None:
        tb = error.__traceback__
        while tb is not None and tb.tb_frame.f_code.co_filename != str(path):
            tb = tb.tb_next
        message = "".join(traceback.format_exception(type(error), error, tb))
        session.write(message)
        view.write(session, message)
    if outcome in ("Stopped", "Interrupted"):
        session.recording = False
        session.halt(namespace, outcome)
    else:
        try:
            stepper.make_room()
        except bdb.BdbQuit:
            return status
        session.finished = True
        session.recording = False
        session.barrier = outcome
        session.capture(namespace, status=outcome)
        session.position = max(0, session.review_start - session.history[0].number)
        session.position = min(session.position, len(session.history) - 1)
    if outcome not in ("Stopped", "Interrupted"):
        try:
            view.finish(session)
        except KeyboardInterrupt:
            return 130
    elif isinstance(view, PlainView):
        view.render(session)
    return status


def memory_view(screen):
    """Read-only memory/source companion; execution stays in the main terminal."""
    import curses
    reader = step_companion.Reader()
    screen.keypad(True)
    screen.timeout(100)
    curses.curs_set(0)
    variable_offset = horizontal = 0
    wrap_source = False
    bound = None
    try:
        while True:
            state = reader.poll()
            if reader.session != bound:
                bound = reader.session
                variable_offset = horizontal = 0
            rows, columns = screen.getmaxyx()
            screen.erase()
            def put(y, x, text, width):
                if 0 <= y < rows and 0 <= x < columns:
                    try:
                        screen.addnstr(y, x, str(text), max(0, min(width, columns - x - 1)))
                    except curses.error:
                        pass
            snapshot = None
            if state is None:
                put(0, 0, "Memory view", columns)
                put(2, 0, "Waiting for a lesson", columns)
                put(rows - 1, 0, "Q Close", columns)
            else:
                data = state["snapshot"]
                snapshot = Snapshot(data["number"], data["line"], data["scope"],
                                    tuple(map(tuple, data["globals"])), tuple(map(tuple, data["locals"])),
                                    "", data["status"], data["result"], False,
                                    tuple(map(tuple, data["previews"])), tuple(map(tuple, data["preview_kinds"])),
                                    tuple(data.get("parameters", ())))
                session = types.SimpleNamespace(filename=state["filename"], source=state["source"],
                                                source_first=state["source_first"], source_offset=horizontal,
                                                variable_offset=variable_offset, wrap_source=wrap_source)
                identity = "Memory: " + Path(state["filename"]).name
                put(0, 0, identity, columns)
                def panel_put(y, x, text, width):
                    put(y + 1, x, text, width)
                footer = state["label"] + ("  W Unwrap" if wrap_source else "  W Wrap") + "  Q Close"
                if state["notice"]:
                    footer = state["notice"] + "  " + footer
                footer_rows = textwrap.wrap(footer, width=max(1, columns - 1))[:max(1, rows - 2)]
                paint_memory(session, snapshot, rows - len(footer_rows) - 1, columns - 1, panel_put)
                for offset, line in enumerate(footer_rows, rows - len(footer_rows)):
                    put(offset, 0, line, columns)
            screen.refresh()
            try:
                key = screen.get_wch()
            except curses.error:
                continue
            if key in ("q", "Q", "\x1b"):
                return 0
            if key in ("w", "W"):
                wrap_source = not wrap_source
                horizontal = 0
            if key in (curses.KEY_LEFT, "[", curses.KEY_RIGHT, "]"):
                wrap_source = False
                horizontal = max(0, horizontal + (12 if key in (curses.KEY_RIGHT, "]") else -12))
            elif key == curses.KEY_HOME:
                horizontal = 0
            elif key == curses.KEY_END and snapshot is not None:
                wrap_source = False
                index = snapshot.line - state["source_first"] if snapshot.line is not None else 0
                source = state["source"]
                horizontal = max(0, len(source[index].expandtabs(4)) - max(10, columns - 8)) if 0 <= index < len(source) else 0
            elif key in (curses.KEY_UP, curses.KEY_PPAGE):
                variable_offset = max(0, variable_offset - (3 if key == curses.KEY_PPAGE else 1))
            elif key in (curses.KEY_DOWN, curses.KEY_NPAGE) and snapshot is not None:
                variable_offset = min(max(0, len(variable_lines(snapshot)) - 1), variable_offset + (3 if key == curses.KEY_NPAGE else 1))
    finally:
        reader.close()


def main(argv=None):
    arguments = sys.argv[1:] if argv is None else argv
    if not arguments or arguments[0] in ("-h", "--help"):
        print("Usage: python3 -u step_lesson.py TRUSTED_FILE.py [script arguments...]")
        print("Enter/Right: next; Left/B: back; R: run; Q/Esc: quit. Run from the lesson's folder.")
        return 0 if arguments else 2
    try:
        if sys.stdin.isatty() and sys.stdout.isatty() and os.environ.get("TERM", "") != "dumb":
            import curses
            import termios
            descriptor = sys.stdin.fileno()
            original_terminal = termios.tcgetattr(descriptor)
            try:
                def interactive(screen):
                    if arguments[0] == "--memory-view":
                        return memory_view(screen)
                    view = TerminalView(screen)
                    try:
                        return run_lesson(arguments[0], arguments[1:], view)
                    finally:
                        view.close()
                return curses.wrapper(interactive)
            finally:
                # Preserve the caller's terminal modes on every exit path.
                termios.tcsetattr(descriptor, termios.TCSANOW, original_terminal)
        if arguments[0] == "--memory-view":
            print("Memory view needs an interactive terminal.", file=sys.stderr)
            return 2
        return run_lesson(arguments[0], arguments[1:])
    except KeyboardInterrupt:
        return 130
    except SyntaxError as exc:
        print("".join(traceback.format_exception_only(type(exc), exc)).rstrip(), file=sys.stderr)
        return 1
    except (OSError, UnicodeError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
