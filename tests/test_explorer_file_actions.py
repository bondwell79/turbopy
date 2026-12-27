import os
import tempfile
import unittest
from unittest import mock

from turbopy import AnalysisPanel


class FakeEditor:
    def __init__(self):
        self.pages = {}


class FakeApp:
    def __init__(self, project_path):
        self.project_path = project_path
        self.editor = FakeEditor()
        self.root = None
        self.refresh_count = 0

    def refresh_analysis(self):
        self.refresh_count += 1


def make_panel(app, item_path, kind="directory", clipboard_path=None):
    panel = AnalysisPanel.__new__(AnalysisPanel)
    panel.app = app
    panel._file_context_item = "target"
    panel._file_nodes = {"target": (kind, item_path)}
    panel._file_clipboard_path = clipboard_path
    return panel


class ExplorerFileActionTests(unittest.TestCase):
    def test_pastes_file_with_copy_suffix(self):
        with tempfile.TemporaryDirectory() as directory:
            source = os.path.join(directory, "notes.txt")
            with open(source, "w", encoding="utf-8") as source_file:
                source_file.write("hello")
            app = FakeApp(directory)
            panel = make_panel(app, directory, clipboard_path=source)

            panel._paste_context_file()

            copied = os.path.join(directory, "notes - copia.txt")
            with open(copied, encoding="utf-8") as copied_file:
                self.assertEqual(copied_file.read(), "hello")
            self.assertEqual(app.refresh_count, 1)

    def test_does_not_paste_directory_into_itself(self):
        with tempfile.TemporaryDirectory() as directory:
            source = os.path.join(directory, "folder")
            destination = os.path.join(source, "nested")
            os.makedirs(destination)
            app = FakeApp(directory)
            panel = make_panel(app, destination, clipboard_path=source)

            panel._paste_context_file()

            self.assertEqual(os.listdir(destination), [])
            self.assertEqual(app.refresh_count, 0)

    def test_pastes_directory_and_its_contents(self):
        with tempfile.TemporaryDirectory() as directory:
            source = os.path.join(directory, "folder")
            os.mkdir(source)
            source_path = os.path.join(source, "notes.txt")
            with open(source_path, "w", encoding="utf-8") as source_file:
                source_file.write("hello")
            app = FakeApp(directory)
            panel = make_panel(app, directory, clipboard_path=source)

            panel._paste_context_file()

            copied = os.path.join(directory, "folder - copia", "notes.txt")
            with open(copied, encoding="utf-8") as copied_file:
                self.assertEqual(copied_file.read(), "hello")
            self.assertEqual(app.refresh_count, 1)

    def test_delete_requires_confirmation_and_refreshes_project(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "notes.txt")
            with open(path, "w", encoding="utf-8") as source_file:
                source_file.write("hello")
            app = FakeApp(directory)
            panel = make_panel(app, path, kind="file")

            with mock.patch("turbopy.messagebox.askyesno", return_value=True):
                panel._delete_context_file()

            self.assertFalse(os.path.exists(path))
            self.assertEqual(app.refresh_count, 1)

    def test_delete_preserves_file_with_unsaved_editor_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "notes.txt")
            with open(path, "w", encoding="utf-8") as source_file:
                source_file.write("hello")
            app = FakeApp(directory)
            dirty_editor = type("DirtyEditor", (), {"_dirty": True})()
            app.editor.pages[path] = dirty_editor
            panel = make_panel(app, path, kind="file")

            with (mock.patch("turbopy.messagebox.askyesno", return_value=True),
                  mock.patch("turbopy.messagebox.showerror") as showerror):
                panel._delete_context_file()

            self.assertTrue(os.path.exists(path))
            self.assertEqual(app.refresh_count, 0)
            showerror.assert_called_once()


if __name__ == "__main__":
    unittest.main()
