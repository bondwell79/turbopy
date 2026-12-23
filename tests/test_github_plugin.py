import os
import subprocess
import tempfile
import unittest
from unittest import mock

from plugins import github


class GithubPluginTests(unittest.TestCase):
    def test_parse_status_categorizes_files(self):
        items = github._parse_status(
            "## main...origin/main\n"
            " M src/app.py\n"
            "A  staged.py\n"
            "?? new file.txt\n"
            "UU conflict.py\n"
            "DD deleted-conflict.py\n"
            "R  old.py -> renamed.py\n")

        self.assertEqual(items, [
            ("Modificado", "src/app.py"),
            ("Preparado", "staged.py"),
            ("Sin seguimiento", "new file.txt"),
            ("Conflicto", "conflict.py"),
            ("Conflicto", "deleted-conflict.py"),
            ("Preparado", "renamed.py"),
        ])

    def test_github_url_accepts_supported_remote_forms(self):
        self.assertEqual(
            github._github_url("git@github.com:owner/project.git"),
            "https://github.com/owner/project")
        self.assertEqual(
            github._github_url("https://github.com/owner/project.git"),
            "https://github.com/owner/project")
        self.assertEqual(
            github._github_url("ssh://git@github.com/owner/project.git"),
            "https://github.com/owner/project")

    def test_github_url_rejects_non_github_remote(self):
        self.assertIsNone(github._github_url("https://example.com/owner/project.git"))
        self.assertIsNone(github._github_url("git@gitlab.com:owner/project.git"))

    def test_load_snapshot_recognizes_folder_without_git_repository(self):
        with tempfile.TemporaryDirectory() as directory:
            with mock.patch.object(
                    github, "_git",
                    side_effect=github.GitCommandError("fatal: not a git repository")):
                snapshot = github._load_snapshot(directory)

        self.assertFalse(snapshot["is_repo"])
        self.assertEqual(snapshot["root"], os.path.abspath(directory))

    def test_publish_initializes_fresh_project_before_creating_github_repo(self):
        with tempfile.TemporaryDirectory() as directory:
            def fake_git(repo, *args):
                if args == ("rev-parse", "--show-toplevel"):
                    raise github.GitCommandError("fatal: not a git repository")
                if args == ("remote", "get-url", "origin"):
                    raise github.GitCommandError("No such remote: origin")
                if args == ("rev-parse", "--verify", "HEAD"):
                    raise github.GitCommandError("fatal: Needed a single revision")
                if args == ("status", "--porcelain"):
                    return "?? app.py"
                return ""

            with mock.patch.object(github, "_git", side_effect=fake_git) as git:
                with mock.patch.object(github, "_gh", return_value="created") as gh:
                    result = github._publish_project(directory, "owner/project", True)

        self.assertEqual(result, "created")
        git.assert_any_call(directory, "init", "--initial-branch=main")
        git.assert_any_call(directory, "add", "--all")
        git.assert_any_call(directory, "commit", "-m", "Initial commit")
        gh.assert_any_call(directory, "auth", "status")
        gh.assert_any_call(
            directory, "repo", "create", "owner/project", "--source", directory,
            "--remote", "origin", "--private", "--push")

    def test_repository_name_rejects_option_and_shell_metacharacters(self):
        for name in ("--help", "owner/project;echo", "owner/", "owner/../outside"):
            with self.subTest(name=name):
                with self.assertRaises(github.GitCommandError):
                    github._validate_repository_name(name)

    def test_clone_url_accepts_https_and_ssh_github_urls(self):
        self.assertEqual(
            github._repository_name_from_url("https://github.com/owner/project.git"),
            "project")
        self.assertEqual(
            github._repository_name_from_url("git@github.com:owner/project.git"),
            "project")
        self.assertEqual(
            github._repository_name_from_url("ssh://git@github.com/owner/project"),
            "project")

    def test_clone_url_rejects_other_hosts_and_embedded_credentials(self):
        for remote in (
                "https://example.com/owner/project.git",
                "https://user:token@github.com/owner/project.git",
                "https://github.com/owner/../outside.git"):
            with self.subTest(remote=remote):
                with self.assertRaises(github.GitCommandError):
                    github._repository_name_from_url(remote)

    def test_clone_uses_a_new_folder_and_returns_its_path(self):
        with tempfile.TemporaryDirectory() as parent:
            destination = os.path.join(parent, "project")
            with mock.patch.object(github, "_git", return_value="") as git:
                result = github._clone_repository(
                    "https://github.com/owner/project.git", parent)

        self.assertEqual(result, destination)
        git.assert_called_once_with(
            parent, "clone", "--", "https://github.com/owner/project.git",
            destination, timeout=600)

    def test_clone_does_not_overwrite_an_existing_folder(self):
        with tempfile.TemporaryDirectory() as parent:
            destination = os.path.join(parent, "project")
            os.mkdir(destination)
            with mock.patch.object(github, "_git") as git:
                with self.assertRaises(github.GitCommandError):
                    github._clone_repository(
                        "https://github.com/owner/project.git", parent)

        git.assert_not_called()

    def test_git_and_gh_run_without_shell_or_console_window(self):
        completed = subprocess.CompletedProcess([], 0, stdout="", stderr="")
        with mock.patch.object(
                github.subprocess, "run", side_effect=[completed, completed]) as run:
            github._git(".", "status")
            github._gh(".", "auth", "status")

        expected_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self.assertEqual(run.call_args_list[0].args[0], ["git", "status"])
        self.assertEqual(run.call_args_list[1].args[0], ["gh", "auth", "status"])
        for call in run.call_args_list:
            self.assertFalse(call.kwargs["shell"])
            self.assertEqual(call.kwargs["creationflags"], expected_flags)


if __name__ == "__main__":
    unittest.main()
