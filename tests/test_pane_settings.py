import json
import os
import tempfile
import unittest

from turbopy import TurboPyApp


class FakePanedWindow:
    def __init__(self, orient="horizontal", width=1000, height=800,
                 panes=("first", "second"), position=500, mapped=True):
        self.orient = orient
        self.width = width
        self.height = height
        self.pane_items = panes
        self.position = position
        self.mapped = mapped
        self.bindings = {}

    def bind(self, event, callback, add=None):
        self.bindings[event] = callback

    def panes(self):
        return self.pane_items

    def cget(self, option):
        if option == "orient":
            return self.orient
        raise KeyError(option)

    def winfo_width(self):
        return self.width

    def winfo_ismapped(self):
        return self.mapped

    def winfo_height(self):
        return self.height

    def sashpos(self, _index, new_position=None):
        if new_position is not None:
            self.position = new_position
        return self.position


class FakeRoot:
    def __init__(self):
        self.callbacks = []

    def after_idle(self, callback):
        self.callbacks.append(callback)


class FakeOrientation:
    def __init__(self, value):
        self.value = value

    def __str__(self):
        return self.value


class FakeClassicPanedWindow:
    def __init__(self, height=800, position=500):
        self.height = height
        self.position = position

    def cget(self, option):
        if option == "orient":
            return FakeOrientation("vertical")
        raise KeyError(option)

    def winfo_height(self):
        return self.height

    def winfo_ismapped(self):
        return True

    def panes(self):
        return ("editor", "chat")

    def sash_coord(self, _index):
        return (0, self.position)

    def sash_place(self, _index, _x, y):
        self.position = y


class PaneSettingsTests(unittest.TestCase):
    def test_loads_valid_ratios_and_defaults_invalid_values(self):
        with tempfile.TemporaryDirectory() as directory:
            settings_path = os.path.join(directory, "settings.json")
            with open(settings_path, "w", encoding="utf-8") as settings_file:
                json.dump({
                    "pane_ratios": {
                        "editor_analysis": 32.5,
                        "editor_chat": "invalid",
                        "explorer_detail": 120,
                    },
                }, settings_file)

            app = TurboPyApp.__new__(TurboPyApp)
            app.settings_path = settings_path
            app.legacy_settings_path = os.path.join(directory, "legacy.json")

            settings = app._load_settings()

        self.assertEqual(settings["pane_ratios"], {
            "editor_analysis": 32.5,
            "editor_chat": round(100 * 5 / 7, 2),
            "explorer_detail": 60.0,
        })

    def test_restores_and_captures_split_percentage(self):
        pane = FakePanedWindow(width=1000, position=500)
        app = TurboPyApp.__new__(TurboPyApp)
        app.settings = {"pane_ratios": {"editor_analysis": 35.0}}
        app._pane_splits = {
            "editor_analysis": {
                "widget": pane,
                "default": 100 * 5 / 7,
                "pending": True,
                "initialized": False,
            },
        }

        app._restore_pane_split("editor_analysis")

        self.assertEqual(pane.position, 350)
        self.assertTrue(app._pane_splits["editor_analysis"]["initialized"])

        app._capture_pane_ratios()

        self.assertEqual(app.settings["pane_ratios"]["editor_analysis"], 35.0)

    def test_keeps_saved_ratio_when_panel_is_not_present(self):
        pane = FakePanedWindow(panes=("editor",))
        app = TurboPyApp.__new__(TurboPyApp)
        app.settings = {"pane_ratios": {"editor_chat": 42.0}}
        app._pane_splits = {
            "editor_chat": {
                "widget": pane,
                "default": 100 * 5 / 7,
                "pending": False,
                "initialized": False,
            },
        }

        app._capture_pane_ratios()

        self.assertEqual(app.settings["pane_ratios"]["editor_chat"], 42.0)

    def test_horizontal_ratio_uses_width_with_tk_orientation_value(self):
        pane = FakePanedWindow(width=1000, height=800, position=500)
        pane.cget = lambda _option: FakeOrientation("horizontal")
        app = TurboPyApp.__new__(TurboPyApp)
        app.settings = {"pane_ratios": {"editor_analysis": 35.0}}
        app._pane_splits = {
            "editor_analysis": {
                "widget": pane,
                "default": 100 * 5 / 7,
                "pending": True,
                "initialized": False,
            },
        }

        app._restore_pane_split("editor_analysis")
        self.assertEqual(pane.position, 350)

        app._capture_pane_ratios()

        self.assertEqual(app.settings["pane_ratios"]["editor_analysis"], 35.0)

    def test_vertical_classic_paned_window_saves_and_restores_ratio(self):
        pane = FakeClassicPanedWindow(height=800, position=500)
        app = TurboPyApp.__new__(TurboPyApp)
        app.settings = {"pane_ratios": {"editor_chat": 25.0}}
        app._pane_splits = {
            "editor_chat": {
                "widget": pane,
                "default": 100 * 5 / 7,
                "pending": True,
                "initialized": False,
            },
        }

        app._restore_pane_split("editor_chat")
        self.assertEqual(pane.position, 200)

        app._capture_pane_ratios()

        self.assertEqual(app.settings["pane_ratios"]["editor_chat"], 25.0)

    def test_layout_change_reapplies_ratio_after_initialization(self):
        pane = FakePanedWindow(width=1000, position=900)
        root = FakeRoot()
        app = TurboPyApp.__new__(TurboPyApp)
        app.root = root
        app.settings = {"pane_ratios": {"editor_analysis": 35.0}}
        app._pane_splits = {}

        app._bind_pane_split(pane, "editor_analysis", 100 * 5 / 7)
        root.callbacks.pop(0)()
        self.assertEqual(pane.position, 350)

        pane.position = 900
        pane.bindings["<Configure>"](None)
        self.assertTrue(app._pane_splits["editor_analysis"]["pending"])
        root.callbacks.pop(0)()

        self.assertEqual(pane.position, 350)

    def test_defers_restoration_until_paned_window_is_mapped(self):
        pane = FakePanedWindow(width=1000, position=500, mapped=False)
        app = TurboPyApp.__new__(TurboPyApp)
        app.settings = {"pane_ratios": {"editor_analysis": 35.0}}
        app._pane_splits = {
            "editor_analysis": {
                "widget": pane,
                "default": 100 * 5 / 7,
                "pending": True,
                "initialized": False,
            },
        }

        app._restore_pane_split("editor_analysis")
        self.assertEqual(pane.position, 500)
        self.assertFalse(app._pane_splits["editor_analysis"]["initialized"])

        pane.mapped = True
        app._restore_pane_split("editor_analysis")

        self.assertEqual(pane.position, 350)


if __name__ == "__main__":
    unittest.main()
