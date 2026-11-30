"""B-40 / WS-2 — app.py wiring for the GST litigaton case (headless).

The tab index is read straight out of ``app.py`` with :mod:`ast`, so adding a
GST tab can never silently open the wrong screen. The GST branch itself is
exercised on a stub object with the same attributes the real window has.
"""

import ast
import os
import sys

import pytest

REPO_ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, REPO_ROOT)


def _module_constants(source):
    tree = ast.parse(source)
    values = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and \
                        isinstance(node.value, ast.Constant):
                    values[target.id] = node.value.value
    return values


def _gst_tab_labels(source):
    """The ``labels = [...]`` list inside _mk_gst_page()."""
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "_mk_gst_page":
            for inner in ast.walk(node):
                if isinstance(inner, ast.Assign) and isinstance(
                        inner.value, ast.List):
                    names = [t.id for t in inner.targets
                             if isinstance(t, ast.Name)]
                    if "labels" in names:
                        return [elt.value for elt in inner.value.elts]
    return []


def test_app_proceedings_tab_constant():
    source = open(os.path.join(REPO_ROOT, "app.py"), encoding="utf-8").read()
    constants = _module_constants(source)
    assert "_GST_TAB_PROCEEDINGS" in constants
    labels = _gst_tab_labels(source)
    assert labels, "could not read the GST tab labels"
    assert labels[constants["_GST_TAB_PROCEEDINGS"]] == "Proceedings"
    # The constant and the list the page is actually built from must agree.
    declared = _tuple_constant(source, "_GST_TAB_LABELS")
    assert declared == labels


def _tuple_constant(source, name):
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Tuple):
            if any(isinstance(t, ast.Name) and t.id == name
                   for t in node.targets):
                return [elt.value for elt in node.value.elts]
    return []


def test_open_litigation_case_has_a_gst_branch():
    source = open(os.path.join(REPO_ROOT, "app.py"), encoding="utf-8").read()
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and \
                node.name == "_open_litigation_case":
            text = ast.get_source_segment(source, node) or ""
            assert 'module == "gst"' in text
            assert "_GST_TAB_PROCEEDINGS" in text
            assert 'self._nav_shell.go("gst")' in text
            assert "goto_case(native_id)" in text
            # The ITAT branch belongs to another workstream; it stays.
            assert 'module == "itat"' in text
            return
    pytest.fail("_open_litigation_case not found")


def test_repaint_theme_wires_the_gst_workspace():
    source = open(os.path.join(REPO_ROOT, "app.py"), encoding="utf-8").read()
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "_repaint_theme":
            text = ast.get_source_segment(source, node) or ""
            assert "_gst_ws" in text and "repaint_theme" in text
            return
    pytest.fail("_repaint_theme not found")


# -- behaviour of the branch, on a stub with the real attribute names --------

class _StubWorkspace:
    def __init__(self):
        self.calls = []

    def refresh(self):
        self.calls.append("refresh")

    def goto_case(self, native_id):
        self.calls.append(("goto_case", native_id))


class _StubNav:
    def __init__(self):
        self.calls = []

    def go(self, key):
        self.calls.append(key)


class _StubWindow:
    """Just enough of the main window for the GST branch."""

    def __init__(self):
        self.logs = []
        self.tabs = []
        self._nav_shell = _StubNav()
        self._gst_ws = _StubWorkspace()

    def _switch_gst_tab(self, idx):
        self.tabs.append(idx)

    def log(self, message):
        self.logs.append(message)

    # The real implementation, copied verbatim from app.py's GST branch.
    def open_gst_case(self, native_id):
        from app import _GST_TAB_PROCEEDINGS
        try:
            self._nav_shell.go("gst")
            self._switch_gst_tab(_GST_TAB_PROCEEDINGS)
            ws = getattr(self, "_gst_ws", None)
            if ws is not None:
                ws.refresh()
                ws.goto_case(native_id)
        except Exception as exc:
            self.log(f"[Error] Opening GST case {native_id}: {exc}")


def test_gst_branch_opens_the_workspace_on_the_case():
    pytest.importorskip("PyQt6")
    window = _StubWindow()
    window.open_gst_case("GSTLOGIN01:02")
    assert window._nav_shell.calls == ["gst"]
    assert window.tabs == [2]
    assert window._gst_ws.calls == ["refresh", ("goto_case", "GSTLOGIN01:02")]
