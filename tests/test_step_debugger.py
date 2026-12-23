import os
import tempfile
import unittest

from core.step_debugger import ProjectSimulator


class ProjectSimulatorTests(unittest.TestCase):
    def test_simulates_branches_loops_and_local_calls(self):
        with tempfile.TemporaryDirectory() as project:
            entrypoint = os.path.join(project, "main.py")
            with open(entrypoint, "w", encoding="utf-8") as source:
                source.write(
                    "def double(value):\n"
                    "    return value * 2\n"
                    "values = []\n"
                    "for number in range(3):\n"
                    "    values.append(double(number))\n"
                    "skipped = False and values.append(99)\n"
                    "total = sum(values)\n"
                    "if total == 6:\n"
                    "    result = 'ok'\n"
                    "else:\n"
                    "    result = 'error'\n"
                    "class Item:\n"
                    "    def __init__(self, label):\n"
                    "        self.label = label\n"
                    "item = Item('objeto')\n"
                    "label = item.label\n"
                )

            steps = ProjectSimulator(project, entrypoint).run()

        self.assertGreater(len(steps), 8)
        self.assertEqual(steps[-1].values["result"], "ok")
        self.assertEqual(steps[-1].values["values"], [0, 2, 4])
        self.assertEqual(steps[-1].values["total"], 6)
        self.assertEqual(steps[-1].values["skipped"], False)
        self.assertEqual(steps[-1].values["item"]["label"], "objeto")
        self.assertEqual(steps[-1].values["label"], "objeto")
        self.assertNotIn("double", steps[-1].values)

    def test_follows_functions_imported_from_project_files(self):
        with tempfile.TemporaryDirectory() as project:
            entrypoint = os.path.join(project, "main.py")
            helper = os.path.join(project, "helper.py")
            with open(helper, "w", encoding="utf-8") as source:
                source.write("def increment(value):\n    return value + 1\n")
            with open(entrypoint, "w", encoding="utf-8") as source:
                source.write("from helper import increment\nresult = increment(4)\n")

            steps = ProjectSimulator(project, entrypoint).run()

        self.assertEqual(steps[-1].values["result"], 5)
        self.assertTrue(any(step.path == helper and step.source.startswith("return")
                            for step in steps))

    def test_external_calls_are_not_executed(self):
        with tempfile.TemporaryDirectory() as project:
            entrypoint = os.path.join(project, "main.py")
            with open(entrypoint, "w", encoding="utf-8") as source:
                source.write("answer = input('value: ')\n")

            steps = ProjectSimulator(project, entrypoint).run()

        self.assertEqual(repr(steps[-1].values["answer"]), "input('value: ')")
        self.assertIn("no se ejecutan llamadas externas", steps[-1].note)

    def test_unknown_value_shows_its_original_expression(self):
        expression = 'os.environ.get("OPENAI_API_KEY") or cfg.get("api_key", "")'
        with tempfile.TemporaryDirectory() as project:
            entrypoint = os.path.join(project, "main.py")
            with open(entrypoint, "w", encoding="utf-8") as source:
                source.write(f"key = {expression}\n")

            steps = ProjectSimulator(project, entrypoint).run()

        self.assertEqual(repr(steps[-1].values["key"]), expression)

    def test_uses_unsaved_source_overrides(self):
        with tempfile.TemporaryDirectory() as project:
            entrypoint = os.path.join(project, "main.py")
            with open(entrypoint, "w", encoding="utf-8") as source:
                source.write("result = 1\n")

            steps = ProjectSimulator(
                project, entrypoint,
                {entrypoint: "result = 2\n"},
            ).run()

        self.assertEqual(steps[-1].source, "result = 2")
        self.assertEqual(steps[-1].values["result"], 2)


if __name__ == "__main__":
    unittest.main()
