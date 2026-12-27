import unittest
from types import SimpleNamespace
from unittest import mock

from plugins import findwrongs
from turbopy import PythonText


class EditorStub:
    def __init__(self, path, source="value = 1"):
        self.path = path
        self.source = source
        self.removed_tags = []
        self.highlighted_source = []
        self.read_count = 0
        self._updating = False
        self.app = SimpleNamespace(editor=self)
        self.pages = {path: self}

    def _path_of(self, editor):
        return self.path if editor is self else None

    def is_python_file(self):
        return PythonText.is_python_file(self)

    def get(self, *_args):
        self.read_count += 1
        return self.source

    def tag_remove(self, tag, *_args):
        self.removed_tags.append(tag)

    def _highlight_source(self, source):
        self.highlighted_source.append(source)

    def _schedule_line_numbers(self):
        pass

    def winfo_exists(self):
        return True


class EditorFileTypeTests(unittest.TestCase):
    def test_python_extensions_enable_python_highlighting(self):
        for path in ("module.py", "module.pyw", "module.pyi"):
            with self.subTest(path=path):
                editor = EditorStub(path)

                self.assertTrue(PythonText.is_python_file(editor))
                PythonText.highlight(editor)

                self.assertEqual(editor.highlighted_source, [editor.source])

    def test_non_python_files_skip_python_highlighting(self):
        for path in ("notes.md", "readme.txt", "page.html"):
            with self.subTest(path=path):
                editor = EditorStub(path)

                self.assertFalse(PythonText.is_python_file(editor))
                PythonText.highlight(editor)

                self.assertEqual(editor.highlighted_source, [])
                self.assertIn("keyword", editor.removed_tags)

    def test_non_python_files_skip_diagnostics_and_clear_old_marks(self):
        editor = EditorStub("notes.md")
        app = SimpleNamespace(
            editor=editor,
            analysis_panel=None,
            project_path=None,
        )
        editor.app = app
        api = SimpleNamespace(_app=app, status=mock.Mock())
        previous_api = findwrongs._api
        findwrongs._api = api
        findwrongs._jobs.clear()
        findwrongs._last_errors.clear()
        findwrongs._tree_error_lines.clear()
        try:
            findwrongs._check(editor)
        finally:
            findwrongs._api = previous_api

        self.assertEqual(editor.read_count, 0)
        self.assertIn(findwrongs._LINE_TAG, editor.removed_tags)
        self.assertIn(findwrongs._ERROR_TAG, editor.removed_tags)
        api.status.assert_not_called()


if __name__ == "__main__":
    unittest.main()
