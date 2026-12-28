import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from core.python_runtime import PythonRuntime
from plugins import llms


class AgentToolTests(unittest.TestCase):
    def test_empty_agent_messages_do_not_finish_before_final_text(self):
        panel = llms.AgentChatPanel.__new__(llms.AgentChatPanel)
        panel.events = queue.Queue()
        session = {"cancel": threading.Event(), "number": 1}
        history = [
            {"role": "system", "content": "system"},
            {"role": "user", "content": "completa la tarea"},
        ]
        settings = {**llms._DEFAULTS, "max_context_tokens": 8192}
        responses = [
            {"content": ""},
            {"content": "   "},
            {"content": "Tarea completada."},
        ]

        with patch.object(llms, "_request_agent_completion",
                          side_effect=responses) as request:
            panel._agent_worker(session, history, [], settings)

        events = []
        while not panel.events.empty():
            events.append(panel.events.get_nowait())
        messages = [event["content"] for event in events
                    if event["type"] == "model_message"]
        self.assertEqual(request.call_count, 3)
        self.assertEqual(messages, ["Tarea completada."])
        self.assertEqual(events[-1], {"type": "done", "number": 1})

    def test_agent_has_one_final_turn_after_configured_tool_call_limit(self):
        tool_limit = 13
        panel = llms.AgentChatPanel.__new__(llms.AgentChatPanel)
        panel.events = queue.Queue()
        panel._dispatch_tool = Mock(return_value="OK")
        session = {"cancel": threading.Event(), "number": 1}
        history = [
            {"role": "system", "content": "system"},
            {"role": "user", "content": "continúa hasta terminar"},
        ]
        tool_response = {
            "content": "",
            "tool_calls": [{
                "id": "call_tool",
                "type": "function",
                "function": {"name": "test_tool", "arguments": "{}"},
            }],
        }
        responses = [dict(tool_response) for _ in range(tool_limit)]
        responses.append({"content": "Tarea completada."})
        settings = {
            **llms._DEFAULTS,
            "max_tool_calls": tool_limit,
            "max_context_tokens": 8192,
        }

        with patch.object(llms, "_log_chat_traffic"):
            with patch.object(llms, "_request_agent_completion",
                              side_effect=responses) as request:
                panel._agent_worker(session, history, [], settings)

        events = []
        while not panel.events.empty():
            events.append(panel.events.get_nowait())
        self.assertEqual(request.call_count, tool_limit + 1)
        self.assertEqual(panel._dispatch_tool.call_count, tool_limit)
        self.assertFalse(any(event["type"] == "error" for event in events))
        self.assertIn(
            {"type": "model_message", "content": "Tarea completada."}, events)

    def test_ten_identical_tool_requests_inject_loop_warning(self):
        panel = llms.AgentChatPanel.__new__(llms.AgentChatPanel)
        panel.events = queue.Queue()
        panel._dispatch_tool = Mock(return_value="OK")
        session = {"cancel": threading.Event(), "number": 1}
        history = [
            {"role": "system", "content": "system"},
            {"role": "user", "content": "inspecciona este proyecto"},
        ]
        request_histories = []

        def fake_completion(messages, _tools, _settings, _cancel_event=None):
            request_histories.append(json.loads(json.dumps(messages)))
            if len(request_histories) == 11:
                return {"content": "Tarea completada."}
            return {
                "content": "",
                "tool_calls": [{
                    "id": f"call_{len(request_histories)}",
                    "type": "function",
                    "function": {
                        "name": "read_file",
                        "arguments": '{"path":"same.py"}',
                    },
                }],
            }

        settings = {
            **llms._DEFAULTS,
            "max_tool_calls": 12,
            "max_context_tokens": 8192,
        }
        with patch.object(llms, "_log_chat_traffic"):
            with patch.object(llms, "_request_agent_completion",
                              side_effect=fake_completion):
                panel._agent_worker(session, history, [], settings)

        warning = "Has entrado en un bucle de razonamiento, intenta cambiar tus acciones para evitarlo"
        self.assertIn(
            {"role": "user", "content": warning}, request_histories[10])
        warning_events = []
        while not panel.events.empty():
            event = panel.events.get_nowait()
            if event["type"] == "loop_warning":
                warning_events.append(event["content"])
        self.assertEqual(warning_events, [warning])
        self.assertEqual(panel._dispatch_tool.call_count, 10)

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
                json.dump({"timeout": 45, "max_tool_calls": 90,
                           "max_context_tokens": 8192}, settings_file)
            with patch.object(llms, "_settings_path", return_value=settings_path):
                loaded = llms._load_settings()
                self.assertEqual(loaded["timeout"], 45)
                self.assertEqual(loaded["max_tool_calls"], 90)
                self.assertEqual(loaded["max_context_tokens"], 8192)

                with open(settings_path, "w", encoding="utf-8") as settings_file:
                    json.dump({"timeout": 900, "max_tool_calls": 2000,
                               "max_context_tokens": 500000}, settings_file)
                loaded = llms._load_settings()
                self.assertEqual(loaded["timeout"], 600)
                self.assertEqual(loaded["max_tool_calls"], 1024)
                self.assertEqual(loaded["max_context_tokens"], 262144)

                with open(settings_path, "w", encoding="utf-8") as settings_file:
                    json.dump({"timeout": "invalid", "max_tool_calls": "invalid",
                               "max_context_tokens": "invalid"}, settings_file)
                loaded = llms._load_settings()
                self.assertEqual(loaded["timeout"], 120)
                self.assertEqual(loaded["max_tool_calls"], 64)
                self.assertEqual(loaded["max_context_tokens"], 32768)

    def test_skip_authorization_setting_loads_only_boolean_values(self):
        with tempfile.TemporaryDirectory() as directory:
            settings_path = os.path.join(directory, "llms.json")
            with open(settings_path, "w", encoding="utf-8") as settings_file:
                json.dump({"skip_authorization": True}, settings_file)
            with patch.object(llms, "_settings_path", return_value=settings_path):
                self.assertTrue(llms._load_settings()["skip_authorization"])

                with open(settings_path, "w", encoding="utf-8") as settings_file:
                    json.dump({"skip_authorization": "true"}, settings_file)
                self.assertFalse(llms._load_settings()["skip_authorization"])

    def test_write_mode_defaults_to_global_and_rejects_unknown_values(self):
        self.assertEqual(llms._configured_write_mode({}), "global")
        for mode in llms._WRITE_MODES:
            self.assertEqual(llms._configured_write_mode({"write_mode": mode}), mode)
        self.assertEqual(
            llms._configured_write_mode({"write_mode": "invalid"}), "global")

    def test_tool_call_limit_uses_configured_value_and_default(self):
        self.assertEqual(llms._configured_tool_call_limit({}), 64)
        self.assertEqual(llms._configured_tool_call_limit({"max_tool_calls": 128}), 128)
        self.assertEqual(llms._configured_tool_call_limit({"max_tool_calls": 2048}), 1024)
        self.assertEqual(llms._configured_tool_call_limit({"max_tool_calls": 0}), 1)

    def test_context_limit_uses_configured_value_and_default(self):
        self.assertEqual(llms._configured_context_limit({}), 32768)
        self.assertEqual(llms._configured_context_limit({"max_context_tokens": 8192}), 8192)
        self.assertEqual(llms._configured_context_limit({"max_context_tokens": 500}), 1024)

    def test_context_purge_keeps_system_tools_and_recent_user_turn(self):
        system = {"role": "system", "content": "custom system prompt"}
        tools = [{"type": "function", "function": {"name": "read_file"}}]
        history = [
            system,
            {"role": "user", "content": "old context " * 1400},
            {"role": "assistant", "content": "old response"},
            {"role": "user", "content": "current request"},
        ]
        original_tools = json.loads(json.dumps(tools))

        removed = llms._trim_agent_history(history, tools, 2048)

        self.assertEqual(removed, 2)
        self.assertEqual(history[0], system)
        self.assertEqual(history[-1]["content"], "current request")
        self.assertLessEqual(llms._estimate_context_tokens(history, tools), 2048 * 0.8)
        self.assertEqual(tools, original_tools)

    def test_context_purge_removes_complete_old_tool_cycles(self):
        tools = [{"type": "function", "function": {"name": "read_file"}}]
        history = [
            {"role": "system", "content": "system"},
            {"role": "user", "content": "inspect project"},
            {"role": "assistant", "content": "", "tool_calls": [{
                "id": "call_old", "type": "function",
                "function": {"name": "read_file", "arguments": "x" * 5000},
            }]},
            {"role": "tool", "tool_call_id": "call_old", "content": "old result " * 500},
            {"role": "assistant", "content": "", "tool_calls": [{
                "id": "call_new", "type": "function",
                "function": {"name": "read_file", "arguments": "{}"},
            }]},
            {"role": "tool", "tool_call_id": "call_new", "content": "recent result"},
        ]

        removed = llms._trim_agent_history(history, tools, 2048)

        self.assertEqual(removed, 2)
        self.assertEqual([message.get("tool_call_id") for message in history
                          if message["role"] == "tool"], ["call_new"])
        self.assertEqual(history[0]["role"], "system")
        self.assertEqual(history[1]["role"], "user")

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

    def test_directory_walks_treat_windows_junctions_as_links(self):
        entry = SimpleNamespace(
            path="junction", is_symlink=lambda: False,
            stat=lambda **_kwargs: SimpleNamespace(st_file_attributes=0),
        )
        with patch.object(llms.os.path, "isjunction", return_value=True,
                          create=True):
            self.assertTrue(llms._is_link_entry(entry))

    def test_line_patch_inserts_and_replaces_requested_lines(self):
        source = "first\nsecond\nthird\n"
        self.assertEqual(
            llms._apply_line_patch(source, 1, "inserted"),
            "first\ninserted\nsecond\nthird\n",
        )
        self.assertEqual(
            llms._apply_line_patch(source, 1, "replacement", 1),
            "first\nreplacement\nthird\n",
        )
        self.assertEqual(
            llms._apply_line_patch(source, 2, "last", 1),
            "first\nsecond\nlast\n",
        )
        self.assertEqual(
            llms._apply_line_patch("first\nsecond", 2, "third"),
            "first\nsecond\nthird",
        )
        with self.assertRaises(ValueError):
            llms._apply_line_patch(source, 4, "invalid\n")

    def test_read_and_write_offsets_share_zero_based_line_indices(self):
        with tempfile.TemporaryDirectory() as project:
            path = os.path.join(project, "lines.txt")
            with open(path, "w", encoding="utf-8") as source:
                source.write("alpha\nbeta\ngamma\n")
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

            chunk = panel._execute_file_tool("read_file", {
                "path": "lines.txt", "offset": 1, "limit": 1,
            }, session)
            self.assertIn("offset solicitado (base 0): 1", chunk)
            self.assertIn("líneas mostradas (base 1): 2-2", chunk)
            self.assertIn("siguiente offset (base 0): 2", chunk)
            self.assertIn("2: beta", chunk)

            panel._execute_file_tool("write_file", {
                "path": "lines.txt", "offset": 1,
                "replace_lines": 1, "content": "BETA",
            }, session)
            with open(path, encoding="utf-8") as source:
                self.assertEqual(source.read(), "alpha\nBETA\ngamma\n")

            with self.assertRaisesRegex(ValueError, "supera el final"):
                panel._execute_file_tool("read_file", {
                    "path": "lines.txt", "offset": 5,
                }, session)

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

            indented = "def outer():\n    if True:\n        return 1\n"
            result = panel._execute_file_tool("write_file", {
                "path": "new_module.py", "offset": 0, "replace_lines": 0,
                "content": indented,
            }, session)

            with open(os.path.join(project, "new_module.py"), encoding="utf-8") as source:
                self.assertEqual(source.read(), indented)
            self.assertIn("Fichero guardado", result)
            panel._execute_file_tool("write_file", {
                "path": "generated/scripts/setup.py", "offset": 0,
                "replace_lines": 0, "content": "value = 2",
            }, session)
            nested_path = os.path.join(project, "generated", "scripts", "setup.py")
            with open(nested_path, encoding="utf-8") as source:
                self.assertEqual(source.read(), "value = 2")
            existing = os.path.join(project, "existing.py")
            with open(existing, "w", encoding="utf-8") as source:
                source.write("first = 1\nsecond = 2\nthird = 3\n")
            panel._execute_file_tool("write_file", {
                "path": "existing.py", "offset": 1,
                "replace_lines": 1, "content": "second = 20",
            }, session)
            with open(existing, encoding="utf-8") as source:
                self.assertEqual(source.read(),
                                 "first = 1\nsecond = 20\nthird = 3\n")
            with self.assertRaisesRegex(ValueError, "replace_lines"):
                panel._execute_file_tool("write_file", {
                    "path": "existing.py", "offset": 0, "content": "overwrite",
                }, session)
            with self.assertRaises(ValueError):
                panel._execute_file_tool("write_file", {
                    "path": "../outside.py", "offset": 0,
                    "replace_lines": 0, "content": "pass\n",
                }, session)

    def test_write_tool_description_matches_selected_permission(self):
        selection_tools = llms._agent_tools("selección")
        file_tools = llms._agent_tools("fichero")
        global_tools = llms._agent_tools("global")
        descriptions = {
            next(tool["function"]["description"] for tool in tools
                 if tool["function"]["name"] == "write_file")
            for tools in (selection_tools, file_tools, global_tools)
        }
        self.assertEqual(len(descriptions), 3)
        self.assertTrue(any("selección capturada" in item for item in descriptions))
        self.assertTrue(any("No crea ficheros" in item for item in descriptions))
        self.assertTrue(any("crear ficheros" in item for item in descriptions))
        self.assertTrue(all("conserva todos los espacios iniciales" in item
                            for item in descriptions))
        required = {
            mode: next(tool["function"]["parameters"]["required"]
                       for tool in llms._agent_tools(mode)
                       if tool["function"]["name"] == "write_file")
            for mode in ("selección", "fichero", "global")
        }
        self.assertEqual(required["selección"], ["path", "content"])
        self.assertIn("offset", required["fichero"])
        self.assertIn("replace_lines", required["global"])
        global_tool_map = {
            tool["function"]["name"]: tool["function"]
            for tool in global_tools
        }
        self.assertIn("base 0", global_tool_map["read_file"]["description"])
        self.assertIn("base 1", global_tool_map["read_file"]["description"])
        self.assertIn("resta 1", global_tool_map["write_file"]["description"])
        self.assertIn("replace_lines=1", global_tool_map["write_file"]["description"])

    def test_package_tools_are_available_in_every_agent_mode(self):
        for mode in ("selección", "fichero", "global"):
            tools = {tool["function"]["name"]: tool["function"]
                     for tool in llms._agent_tools(mode)}
            for name in ("instalar_libreria", "desinstalar_libreria"):
                self.assertIn(name, tools)
                self.assertEqual(tools[name]["parameters"]["required"], ["paquete"])
                self.assertIn("confirmación", tools[name]["description"])

    def test_package_tool_requires_confirmation_and_uses_turbopy_runtime(self):
        class ImmediateThread:
            def __init__(self, target, args, daemon):
                self.target = target
                self.args = args
                self.daemon = daemon

            def start(self):
                self.target(*self.args)

        panel = llms.AgentChatPanel.__new__(llms.AgentChatPanel)
        panel.app = SimpleNamespace(root=object(), python_executable="python.exe",
                                     libraries_dir="librerias")
        panel.skip_authorization = SimpleNamespace(get=lambda: False)
        panel._ensure_active_project = lambda _session: None
        session = {"cancel": threading.Event()}
        request = {
            "name": "instalar_libreria", "arguments": {"paquete": " requests "},
            "session": session, "event": threading.Event(), "result": None,
        }
        runtime = SimpleNamespace(
            ensure_installed=Mock(return_value="3.12"),
            install_package=Mock(side_effect=lambda package: f"pip instaló {package}"),
        )
        with patch.object(llms.messagebox, "askyesno", return_value=True) as confirm:
            with patch.object(llms.threading, "Thread", ImmediateThread):
                with patch.object(llms, "PythonRuntime", return_value=runtime) as runtime_factory:
                    panel._handle_tool_request(request)

        confirm.assert_called_once()
        runtime_factory.assert_called_once_with("python.exe", "librerias")
        self.assertTrue(request["event"].is_set())
        self.assertIn("Paquete instalado: requests", request["result"])
        self.assertIn("pip instaló requests", request["result"])
        runtime.ensure_installed.assert_called_once()
        runtime.install_package.assert_called_once_with("requests")

    def test_package_tool_cancellation_does_not_start_install(self):
        panel = llms.AgentChatPanel.__new__(llms.AgentChatPanel)
        panel.app = SimpleNamespace(root=object())
        panel.skip_authorization = SimpleNamespace(get=lambda: False)
        panel._ensure_active_project = lambda _session: None
        request = {
            "name": "desinstalar_libreria", "arguments": {"paquete": "requests"},
            "session": {"cancel": threading.Event()},
            "event": threading.Event(), "result": None,
        }
        with patch.object(llms.messagebox, "askyesno", return_value=False):
            with patch.object(llms.threading, "Thread") as thread:
                panel._handle_tool_request(request)

        thread.assert_not_called()
        self.assertTrue(request["event"].is_set())
        self.assertIn("cancelada", request["result"])

    def test_skip_authorization_bypasses_all_tool_confirmation_prompts(self):
        panel = llms.AgentChatPanel.__new__(llms.AgentChatPanel)
        panel.app = SimpleNamespace(root=object())
        panel.skip_authorization = Mock(return_value=True)

        with patch.object(llms.messagebox, "askyesno") as askyesno:
            for title in ("Confirmar cambio de librerías", "Guardar cambios",
                          "Confirmar ejecución"):
                self.assertTrue(panel._authorize_tool(title, "Confirmar acción"))

        askyesno.assert_not_called()

    def test_shutdown_persists_skip_authorization_choice(self):
        panel = SimpleNamespace(
            skip_authorization=SimpleNamespace(get=lambda: True),
            mode=SimpleNamespace(get=lambda: "fichero"),
            close=Mock())
        settings = dict(llms._DEFAULTS)
        api = SimpleNamespace(
            _app=SimpleNamespace(root=SimpleNamespace()), log=Mock())
        with tempfile.TemporaryDirectory() as directory:
            settings_path = os.path.join(directory, "llms.json")
            with patch.multiple(
                    llms,
                    _chat_panel=panel,
                    _settings=settings,
                    _clear_analysis_section=Mock(),
                    _clear_preview=Mock(),
                    _cancel_auto_jobs=Mock(),
                    _binding_id=None,
                    _modified_binding_id=None,
                    _analysis_binding_id=None,
                    _project_binding_id=None):
                with patch.object(
                        llms, "_settings_path", return_value=settings_path):
                    llms.shutdown(api)
            self.assertTrue(settings["skip_authorization"])
            self.assertEqual(settings["write_mode"], "fichero")
            with open(settings_path, encoding="utf-8") as settings_file:
                saved = json.load(settings_file)

        self.assertTrue(saved["skip_authorization"])
        self.assertEqual(saved["write_mode"], "fichero")
        panel.close.assert_called_once()

    def test_root_destroy_persists_skip_authorization_choice(self):
        root = object()
        panel = SimpleNamespace(
            skip_authorization=SimpleNamespace(get=lambda: True),
            mode=SimpleNamespace(get=lambda: "selección"))
        settings = dict(llms._DEFAULTS)
        api = SimpleNamespace(_app=SimpleNamespace(root=root))
        save_settings = Mock()
        with patch.object(llms, "_chat_panel", panel):
            with patch.object(llms, "_settings", settings):
                with patch.object(llms, "_api", api):
                    with patch.object(llms, "_save_settings", save_settings):
                        llms._on_root_destroy(SimpleNamespace(widget=root))

        self.assertTrue(settings["skip_authorization"])
        self.assertEqual(settings["write_mode"], "selección")
        save_settings.assert_called_once()

    def test_uninstall_package_tool_uses_turbopy_runtime(self):
        panel = llms.AgentChatPanel.__new__(llms.AgentChatPanel)
        panel.app = SimpleNamespace(python_executable="python.exe",
                                     libraries_dir="librerias")
        panel._ensure_active_project = lambda _session: None
        runtime = SimpleNamespace(
            ensure_installed=Mock(return_value="3.12"),
            uninstall_package=Mock(return_value="pip desinstaló requests"),
        )
        request = {
            "name": "desinstalar_libreria", "package": "requests",
            "session": {"cancel": threading.Event()},
            "event": threading.Event(), "result": None,
        }
        with patch.object(llms, "PythonRuntime", return_value=runtime) as runtime_factory:
            panel._run_package_tool(request)

        runtime_factory.assert_called_once_with("python.exe", "librerias")
        runtime.ensure_installed.assert_called_once()
        runtime.uninstall_package.assert_called_once_with("requests")
        self.assertIn("Paquete desinstalado: requests", request["result"])
        self.assertTrue(request["event"].is_set())

    def test_project_navigation_and_search_tools(self):
        with tempfile.TemporaryDirectory() as project:
            source_dir = os.path.join(project, "src")
            nested_dir = os.path.join(source_dir, "nested")
            os.makedirs(nested_dir)
            with open(os.path.join(project, "root.py"), "w", encoding="utf-8") as source:
                source.write("root = True\n")
            with open(os.path.join(source_dir, "main.py"), "w", encoding="utf-8") as source:
                source.write("API_TOKEN = 'needle-value'\n")
            with open(os.path.join(nested_dir, "helper.py"), "w", encoding="utf-8") as source:
                source.write("def helper():\n    return 'needle'\n")
            with open(os.path.join(project, "data.bin"), "wb") as source:
                source.write(b"\x00" * 4096 + b"needle in binary-like file\n")
            panel = llms.AgentChatPanel.__new__(llms.AgentChatPanel)

            listing = panel._execute_directory_tool(
                "list_directory", {"path": "src"}, project)
            tree = panel._execute_directory_tool(
                "directory_tree", {"max_depth": 3}, project)
            files = panel._execute_directory_tool(
                "search_files", {"pattern": "**/*.py"}, project)
            text = panel._execute_directory_tool(
                "search_text", {"query": "needle"}, project)

            self.assertIn("main.py", listing)
            self.assertIn("nested", tree)
            self.assertIn("root.py", files)
            self.assertIn("src/nested/helper.py", files.replace("\\", "/"))
            self.assertIn("src/main.py:1", text.replace("\\", "/"))
            self.assertIn("src/nested/helper.py:2", text.replace("\\", "/"))
            self.assertIn("data.bin:1", text.replace("\\", "/"))
            for name in ("list_directory", "directory_tree", "search_files", "search_text"):
                self.assertIn(name, {tool["function"]["name"]
                                     for tool in llms._agent_tools("global")})

            with self.assertRaises(ValueError):
                panel._execute_directory_tool(
                    "directory_tree", {"path": "../"}, project)

    def test_project_search_honors_cancellation(self):
        with tempfile.TemporaryDirectory() as project:
            cancel = threading.Event()
            cancel.set()
            file_iterator = llms._iter_project_files(
                project, project, cancel_event=cancel)
            with self.assertRaises(InterruptedError):
                next(file_iterator)

            panel = llms.AgentChatPanel.__new__(llms.AgentChatPanel)
            with self.assertRaises(InterruptedError):
                panel._execute_directory_tool(
                    "search_text", {"query": "anything"}, project, cancel)

    def test_clear_chat_removes_visible_messages_and_context(self):
        panel = llms.AgentChatPanel.__new__(llms.AgentChatPanel)
        panel.active = False
        panel.history = [{"role": "user", "content": "previous conversation"}]
        panel.output = Mock()

        panel.clear_chat()

        self.assertIsNone(panel.history)
        panel.output.configure.assert_any_call(state="normal")
        panel.output.delete.assert_called_once_with("1.0", "end")
        panel.output.configure.assert_any_call(state="disabled")

    def test_clear_chat_does_not_change_active_conversation(self):
        panel = llms.AgentChatPanel.__new__(llms.AgentChatPanel)
        panel.active = True
        panel.history = [{"role": "user", "content": "current conversation"}]
        panel.output = Mock()

        panel.clear_chat()

        self.assertEqual(panel.history[0]["content"], "current conversation")
        panel.output.delete.assert_not_called()

    def test_cancel_button_cancels_active_session_and_reports_request(self):
        panel = llms.AgentChatPanel.__new__(llms.AgentChatPanel)
        session = {"cancel": threading.Event()}
        panel.current_session = session
        panel._cancel_session = Mock()
        panel.cancel_button = Mock()
        panel._append_message = Mock()

        panel._cancel_current_request()

        self.assertTrue(session["discard_events"])
        panel._cancel_session.assert_called_once_with(
            session, "Solicitud cancelada por el usuario.")
        panel.cancel_button.configure.assert_called_once_with(state="disabled")
        panel._append_message.assert_called_once_with(
            "TurboPy", "Cancelación solicitada por el usuario.", "tool")

    def test_cancelled_llm_response_does_not_execute_its_tool_calls(self):
        panel = llms.AgentChatPanel.__new__(llms.AgentChatPanel)
        panel.events = queue.Queue()
        panel._dispatch_tool = Mock()
        cancel = threading.Event()
        session = {"cancel": cancel, "number": 1, "discard_events": True}
        history = [
            {"role": "system", "content": "system"},
            {"role": "user", "content": "haz el trabajo"},
        ]

        def cancel_before_response_returns(*_args):
            cancel.set()
            return {"tool_calls": [{
                "id": "call_1",
                "function": {"name": "write_file", "arguments": "{}"},
            }]}

        with patch.object(llms, "_request_agent_completion",
                          side_effect=cancel_before_response_returns):
            panel._agent_worker(session, history, [], llms._DEFAULTS)

        panel._dispatch_tool.assert_not_called()
        events = []
        while not panel.events.empty():
            events.append(panel.events.get_nowait())
        self.assertEqual(events, [{"type": "done", "number": 1}])

    def test_cancellable_completion_returns_without_waiting_for_network_reply(self):
        request_started = threading.Event()
        finish_request = threading.Event()
        cancel = threading.Event()
        result = []

        def blocked_request(*_args):
            request_started.set()
            finish_request.wait(5)
            return {"content": "respuesta tardía"}

        def run_request():
            try:
                llms._request_agent_completion_cancellable(
                    [], [], llms._DEFAULTS, cancel)
            except Exception as exc:
                result.append(exc)

        with patch.object(llms, "_request_agent_completion",
                          side_effect=blocked_request):
            worker = threading.Thread(target=run_request, daemon=True)
            worker.start()
            self.assertTrue(request_started.wait(1))
            cancel.set()
            worker.join(1)
            finish_request.set()

        self.assertFalse(worker.is_alive())
        self.assertIsInstance(result[0], InterruptedError)

    def test_project_change_cancels_active_session_and_clears_chat_context(self):
        panel = llms.AgentChatPanel.__new__(llms.AgentChatPanel)
        session = {"number": 1}
        panel.current_session = session
        panel.history = [{"role": "user", "content": "proyecto anterior"}]
        panel.output = Mock()
        panel._cancel_session = Mock()
        panel._update_project_state = Mock()

        panel._on_project_changed()

        self.assertTrue(session["discard_events"])
        panel._cancel_session.assert_called_once_with(
            session, "El proyecto cambió; solicitud cancelada.")
        self.assertIsNone(panel.history)
        panel.output.delete.assert_called_once_with("1.0", "end")
        panel._update_project_state.assert_called_once_with()

    def test_project_change_ignores_late_chat_events_but_finishes_session(self):
        panel = llms.AgentChatPanel.__new__(llms.AgentChatPanel)
        session = {"number": 1, "discard_events": True}
        panel.current_session = session
        panel.events = queue.Queue()
        panel.events.put({"type": "model_message", "content": "respuesta vieja"})
        panel.events.put({"type": "done", "number": 1})
        panel.closed = False
        panel._append_message = Mock()
        panel._finish_request = Mock()
        panel._schedule_poll = Mock()

        panel._poll_events()

        panel._append_message.assert_not_called()
        panel._finish_request.assert_called_once_with(session)

    def test_chat_requests_and_responses_are_logged_without_credentials(self):
        payload = {"choices": [{"message": {"content": "respuesta"}}]}

        class FakeResponse:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self):
                return json.dumps(payload).encode("utf-8")

        with tempfile.TemporaryDirectory() as directory:
            log_path = os.path.join(directory, "chat_turbopy_20261223.log")
            settings = {
                **llms._DEFAULTS,
                "endpoint": "https://example.test/v1/chat?token=url-secret",
                "api_key": "header-secret",
            }
            with patch.object(llms, "_chat_log_path", return_value=log_path):
                with patch.object(llms.urllib.request, "urlopen",
                                  return_value=FakeResponse()):
                    result = llms._request_agent_completion(
                        [{"role": "user", "content": "hola"}], [], settings)

            with open(log_path, encoding="utf-8") as log_file:
                records = [json.loads(line) for line in log_file]

        self.assertEqual(result["content"], "respuesta")
        self.assertEqual([item["direction"] for item in records], ["salida", "entrada"])
        self.assertEqual(records[0]["payload"]["body"]["messages"][0]["content"], "hola")
        self.assertEqual(records[0]["payload"]["endpoint"], "https://example.test/v1/chat")
        self.assertEqual(records[1]["payload"]["status"], 200)
        log_text = json.dumps(records, ensure_ascii=False)
        self.assertNotIn("header-secret", log_text)
        self.assertNotIn("url-secret", log_text)

    def test_chat_transport_failures_are_logged(self):
        with tempfile.TemporaryDirectory() as directory:
            log_path = os.path.join(directory, "chat_turbopy_20261223.log")
            with patch.object(llms, "_chat_log_path", return_value=log_path):
                with patch.object(llms.urllib.request, "urlopen",
                                  side_effect=TimeoutError("request timed out")) \
                        as urlopen:
                    with self.assertRaises(TimeoutError):
                        llms._request_agent_completion(
                            [{"role": "user", "content": "hola"}], [],
                            {**llms._DEFAULTS, "timeout": 1})
                    self.assertEqual(urlopen.call_count, 1)

            with open(log_path, encoding="utf-8") as log_file:
                records = [json.loads(line) for line in log_file]

        self.assertEqual([item["direction"] for item in records], ["salida", "error"])
        self.assertIn("request timed out", records[-1]["payload"]["error"])

    def test_chat_log_uses_daily_filename_in_turbopy_settings_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            settings_path = os.path.join(directory, "llms.json")
            with patch.object(llms, "_settings_path", return_value=settings_path):
                path = llms._chat_log_path()

        self.assertEqual(os.path.dirname(path), directory)
        self.assertRegex(os.path.basename(path), r"^chat_turbopy_\d{8}\.log$")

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

    def test_agent_request_retries_upstream_tool_format_and_token_errors(self):
        class FakeHTTPError(Exception):
            code = 400

            def __init__(self, body):
                super().__init__("upstream rejected request")
                self.body = body

            def read(self):
                return json.dumps(self.body).encode("utf-8")

        class FakeResponse:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self):
                return json.dumps({
                    "choices": [{"message": {"content": "reintento correcto"}}],
                }).encode("utf-8")

        settings = {**llms._DEFAULTS, "endpoint": "http://localhost/test"}
        for error in ("invalid_tool_call_format", "max_tokens"):
            with self.subTest(error=error):
                with patch.object(llms.time, "sleep") as sleep:
                    with patch.object(
                            llms.urllib.request, "urlopen",
                            side_effect=[
                                FakeHTTPError({"error": {"code": error}}),
                                FakeResponse(),
                            ]) as urlopen:
                        result = llms._request_agent_completion(
                            [{"role": "user", "content": "escribe código"}],
                            [], settings)

                self.assertEqual(result["content"], "reintento correcto")
                self.assertEqual(urlopen.call_count, 2)
                sleep.assert_called_once_with(2)

    def test_agent_request_allows_up_to_8192_response_tokens(self):
        payload = {"choices": [{"message": {"content": "ok"}}]}

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self):
                return json.dumps(payload).encode("utf-8")

        with patch.object(llms.urllib.request, "urlopen",
                          return_value=FakeResponse()) as urlopen:
            llms._request_agent_completion(
                [{"role": "user", "content": "hola"}], [], llms._DEFAULTS)

        sent_body = json.loads(urlopen.call_args.args[0].data.decode("utf-8"))
        self.assertEqual(sent_body["max_tokens"], 8192)

    def test_agent_request_retries_error_payloads_from_successful_http_response(self):
        class FakeResponse:
            status = 200

            def __init__(self, payload):
                self.payload = payload

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self):
                return json.dumps(self.payload).encode("utf-8")

        settings = {**llms._DEFAULTS, "endpoint": "http://localhost/test"}
        with patch.object(llms.time, "sleep") as sleep:
            with patch.object(
                    llms.urllib.request, "urlopen",
                    side_effect=[
                        FakeResponse({"error": {
                            "code": "invalid_tool_call_format"}}),
                        FakeResponse({"choices": [{
                            "message": {"content": "ok"}}]}),
                    ]) as urlopen:
                response = llms._request_agent_completion(
                    [{"role": "user", "content": "escribe código"}], [],
                    settings)

        self.assertEqual(response["content"], "ok")
        self.assertEqual(urlopen.call_count, 2)
        sleep.assert_called_once_with(2)

    def test_agent_request_allows_five_retries_with_two_second_pauses(self):
        class FakeHTTPError(Exception):
            code = 400

            def read(self):
                return b'{"error":{"code":"max_tokens"}}'

        class FakeResponse:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self):
                return b'{"choices":[{"message":{"content":"ok"}}]}'

        settings = {**llms._DEFAULTS, "endpoint": "http://localhost/test"}
        with patch.object(llms.time, "sleep") as sleep:
            with patch.object(
                    llms.urllib.request, "urlopen",
                    side_effect=[FakeHTTPError() for _ in range(5)]
                    + [FakeResponse()]) as urlopen:
                result = llms._request_agent_completion(
                    [{"role": "user", "content": "escribe código"}], [],
                    settings)

        self.assertEqual(result["content"], "ok")
        self.assertEqual(urlopen.call_count, 6)
        self.assertEqual([call.args for call in sleep.call_args_list], [(2,)] * 5)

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

    def test_runtime_can_start_agent_script_without_console_window(self):
        with tempfile.TemporaryDirectory() as directory:
            executable = os.path.join(directory, "python.exe")
            script = os.path.join(directory, "script.py")
            for path in (executable, script):
                with open(path, "w", encoding="utf-8"):
                    pass
            runtime = PythonRuntime(executable, directory)

            with patch("core.python_runtime.subprocess.Popen") as popen:
                runtime.start_script(script, directory, hide_window=True)

            expected_flags = (getattr(subprocess, "CREATE_NO_WINDOW", 0)
                              if os.name == "nt" else 0)
            self.assertEqual(popen.call_args.kwargs["creationflags"], expected_flags)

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
