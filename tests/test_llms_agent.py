import json
import os
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from plugins import llms


class AgentToolTests(unittest.TestCase):
    def test_project_paths_are_confined_to_root(self):
        with tempfile.TemporaryDirectory() as parent:
            project = os.path.join(parent, "project")
            os.mkdir(project)
            inside = os.path.join(project, "src", "main.py")
            os.mkdir(os.path.dirname(inside))
            with open(inside, "w", encoding="utf-8") as source:
                source.write("pass\n")

            self.assertEqual(
                llms._resolve_project_path(project, "src/main.py"),
                os.path.realpath(inside),
            )
            with self.assertRaises(ValueError):
                llms._resolve_project_path(project, "../outside.py")

    def test_timeout_setting_loads_and_is_clamped(self):
        with tempfile.TemporaryDirectory() as directory:
            settings_path = os.path.join(directory, "llms.json")
            with open(settings_path, "w", encoding="utf-8") as settings_file:
                json.dump({"timeout": 45}, settings_file)
            with patch.object(llms, "_settings_path", return_value=settings_path):
                self.assertEqual(llms._load_settings()["timeout"], 45)

                with open(settings_path, "w", encoding="utf-8") as settings_file:
                    json.dump({"timeout": 900}, settings_file)
                self.assertEqual(llms._load_settings()["timeout"], 600)

                with open(settings_path, "w", encoding="utf-8") as settings_file:
                    json.dump({"timeout": "invalid"}, settings_file)
                self.assertEqual(llms._load_settings()["timeout"], 120)

    def test_project_paths_reject_symlinks_outside_root(self):
        with tempfile.TemporaryDirectory() as parent:
            project = os.path.join(parent, "project")
            os.mkdir(project)
            outside = os.path.join(parent, "outside.py")
            with open(outside, "w", encoding="utf-8") as source:
                source.write("pass\n")
            link = os.path.join(project, "linked.py")
            try:
                os.symlink(outside, link)
            except (OSError, NotImplementedError):
                self.skipTest("El sistema no permite crear enlaces simbólicos")
            with self.assertRaises(ValueError):
                llms._resolve_project_path(project, "linked.py")

    def test_line_patch_inserts_and_replaces_requested_lines(self):
        source = "first\nsecond\nthird\n"
        self.assertEqual(
            llms._apply_line_patch(source, 1, "inserted\n"),
            "first\ninserted\nsecond\nthird\n",
        )
        self.assertEqual(
            llms._apply_line_patch(source, 1, "replacement\n", 2),
            "first\nreplacement\n",
        )
        with self.assertRaises(ValueError):
            llms._apply_line_patch(source, 4, "invalid\n")

    def test_write_permissions_follow_selected_mode(self):
        with tempfile.TemporaryDirectory() as project:
            opened = os.path.join(project, "open.py")
            other = os.path.join(project, "other.py")
            opened_key = os.path.normcase(os.path.realpath(opened))
            opened_files = {opened_key}

            llms._validate_write_permission("fichero", opened, opened_files)
            with self.assertRaises(PermissionError):
                llms._validate_write_permission("fichero", other, opened_files)
            llms._validate_write_permission("global", other, opened_files)
            llms._validate_write_permission(
                "selección", opened, opened_files, opened)
            with self.assertRaises(PermissionError):
                llms._validate_write_permission(
                    "selección", other, opened_files, opened)

    def test_global_write_tool_creates_only_inside_project(self):
        with tempfile.TemporaryDirectory() as project:
            app = SimpleNamespace(
                editor=SimpleNamespace(pages={}), refresh_analysis=lambda: None)
            panel = llms.AgentChatPanel.__new__(llms.AgentChatPanel)
            panel.app = app
            panel.api = SimpleNamespace(get_project_path=lambda: project)
            panel._editor_for_path = lambda _path: None
            session = {
                "project": project, "mode": "global", "open_files": set(),
                "selection": None,
            }

            result = panel._execute_file_tool("write_file", {
                "path": "new_module.py", "content": "value = 1\n",
            }, session)

            with open(os.path.join(project, "new_module.py"), encoding="utf-8") as source:
                self.assertEqual(source.read(), "value = 1\n")
            self.assertIn("Fichero guardado", result)
            with self.assertRaises(ValueError):
                panel._execute_file_tool("write_file", {
                    "path": "../outside.py", "content": "pass\n",
                }, session)

    def test_write_tool_description_matches_selected_permission(self):
        selection_tools = llms._agent_tools("selección")
        file_tools = llms._agent_tools("fichero")
        global_tools = llms._agent_tools("global")
        descriptions = {
            tools[1]["function"]["description"]
            for tools in (selection_tools, file_tools, global_tools)
        }
        self.assertEqual(len(descriptions), 3)
        self.assertTrue(any("selección capturada" in item for item in descriptions))
        self.assertTrue(any("No crea ficheros" in item for item in descriptions))
        self.assertTrue(any("crear ficheros" in item for item in descriptions))

    def test_completion_parses_function_tool_calls(self):
        payload = {
            "choices": [{"message": {
                "role": "assistant",
                "content": "Voy a leer el fichero.",
                "tool_calls": [{
                    "id": "call_1", "type": "function",
                    "function": {"name": "read_file",
                                 "arguments": '{"path":"main.py"}'},
                }],
            }}],
        }

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self):
                return json.dumps(payload).encode("utf-8")

        settings = {
            "model": "test-model", "endpoint": "http://localhost/test",
            "api_key": "", "timeout": 17,
        }
        with patch.object(llms.urllib.request, "urlopen",
                          return_value=FakeResponse()):
            response = llms._request_agent_completion(
                [{"role": "user", "content": "lee main.py"}],
                llms._agent_tools("global"), settings)

        self.assertEqual(response["content"], "Voy a leer el fichero.")
        self.assertEqual(response["tool_calls"][0]["function"]["name"],
                         "read_file")

    def test_configured_timeout_applies_to_every_model_request(self):
        payload = {"choices": [{"message": {"content": "ok"}}]}

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self):
                return json.dumps(payload).encode("utf-8")

        settings = {**llms._DEFAULTS, "timeout": 23}
        with patch.object(llms, "_settings", settings):
            with patch.object(llms.urllib.request, "urlopen",
                              return_value=FakeResponse()) as urlopen:
                llms._request_completion("print('ok')", 5)
                self.assertEqual(urlopen.call_args.kwargs["timeout"], 23)
                llms._request_analysis("print('ok')")
                self.assertEqual(urlopen.call_args.kwargs["timeout"], 23)
                llms._request_agent_completion(
                    [{"role": "user", "content": "hola"}],
                    llms._agent_tools("fichero"), settings)
                self.assertEqual(urlopen.call_args.kwargs["timeout"], 23)

    def test_normalizes_tool_calls_for_chat_completion_history(self):
        calls = llms._normalize_tool_calls([{
            "function": {"name": "read_file", "arguments": {"path": "a.py"}},
        }])
        self.assertTrue(calls[0]["id"].startswith("call_"))
        self.assertEqual(calls[0]["type"], "function")
        self.assertEqual(json.loads(calls[0]["function"]["arguments"]),
                         {"path": "a.py"})

    def test_py_compile_runs_isolated_without_site_initialization(self):
        command = llms._py_compile_command("python.exe", "source.py")
        self.assertEqual(command, [
            "python.exe", "-I", "-S", "-m", "py_compile", "source.py",
        ])

    def test_isolated_py_compile_does_not_load_project_sitecustomize(self):
        with tempfile.TemporaryDirectory() as parent:
            project = os.path.join(parent, "project")
            compile_dir = os.path.join(parent, "compile")
            os.mkdir(project)
            os.mkdir(compile_dir)
            marker = os.path.join(project, "sitecustomize-ran")
            sitecustomize = os.path.join(project, "sitecustomize.py")
            with open(sitecustomize, "w", encoding="utf-8") as source:
                source.write(
                    f"open({marker!r}, 'w', encoding='utf-8').write('ran')\n")
            source_path = os.path.join(compile_dir, "sample.py")
            with open(source_path, "w", encoding="utf-8") as source:
                source.write("value = 1\n")
            environment = os.environ.copy()
            environment["PYTHONPATH"] = project

            result = subprocess.run(
                llms._py_compile_command(sys.executable, source_path),
                cwd=project, env=environment, capture_output=True,
                text=True, timeout=30, check=False,
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(os.path.exists(marker))
            self.assertFalse(os.path.exists(os.path.join(project, "__pycache__")))

    def test_extracts_text_from_multimodal_message_content(self):
        self.assertEqual(llms._content_as_text([
            {"type": "text", "text": "uno"}, {"type": "image"},
            {"type": "text", "text": " dos"},
        ]), "uno dos")


if __name__ == "__main__":
    unittest.main()
