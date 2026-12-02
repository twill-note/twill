import tomllib
import unittest
from unittest.mock import patch

from app.plugins.codex_assistant.app_server import _app_server_command
from app.plugins.codex_assistant.cli import (
    _windows_shell_environment,
    codex_app_server_launch,
    codex_process_options,
)


class CodexAppServerProcessTests(unittest.TestCase):
    def test_app_server_uses_default_stdio_transport_for_version_compatibility(self) -> None:
        command = _app_server_command("codex")

        self.assertEqual(command, ("codex", "app-server"))
        self.assertNotIn("--stdio", command)


class WindowsShellTests(unittest.TestCase):
    def test_frozen_environment_preserves_git_ssh_and_removes_bundled_dll_paths(self):
        import sys
        env = {'Path': r'C:\Twill\_internal;C:\Git\cmd;C:\Twill\_internal\lib;C:\Windows\System32\OpenSSH',
               'SSH_AUTH_SOCK': 'agent-pipe', 'TWILL_DESKTOP_PARENT_PIPE': '1'}
        with patch('app.plugins.codex_assistant.cli.os.name', 'nt'), patch.dict('os.environ', env, clear=True), \
             patch.object(sys, 'frozen', True, create=True), patch.object(sys, '_MEIPASS', r'C:\Twill\_internal', create=True):
            result = {key.upper(): value for key, value in codex_process_options()['env'].items()}
        self.assertEqual(result['PATH'], r'C:\Git\cmd;C:\Windows\System32\OpenSSH')
        self.assertEqual(result['SSH_AUTH_SOCK'], 'agent-pipe')
        self.assertNotIn('TWILL_DESKTOP_PARENT_PIPE', result)

    def test_store_alias_uses_builtin_without_mutating_parent(self):
        alias = r"C:\Users\한 글\AppData\Local\Microsoft\WindowsApps"
        builtin = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
        env = {"Path": alias + r";C:\Git\bin;;C:\node", "SystemRoot": r"C:\Windows"}
        before = dict(env)
        child, selected = _windows_shell_environment(env, lambda path: path in {alias + r"\pwsh.exe", builtin})
        self.assertEqual(selected, builtin)
        self.assertNotIn(alias, child["Path"])
        self.assertIn(r"C:\Git\bin;;C:\node", child["Path"])
        self.assertEqual(env, before)

    def test_regular_shell_beats_store_and_other_package_is_allowed(self):
        store = r"C:\Program Files\WindowsApps\Microsoft.PowerShell_7.6_x64"
        regular = r"C:\Program Files\WindowsApps\Other.Package\PowerShell"
        env = {"PATH": store + ";" + regular}
        child, selected = _windows_shell_environment(
            env, lambda p: p in {store + r"\pwsh.exe", regular + r"\pwsh.exe"}
        )
        self.assertEqual(selected, regular + r"\pwsh.exe")
        self.assertNotIn(store, child["PATH"])

    def test_no_alias_does_not_remove_windowsapps(self):
        shell_dir = r"C:\PowerShell 7"
        env = {"PATH": shell_dir + r";C:\Users\me\AppData\Local\Microsoft\WindowsApps"}
        child, _ = _windows_shell_environment(env, lambda p: p == shell_dir + r"\pwsh.exe")
        self.assertEqual(child, env)

    def test_builtin_shell_without_alias_keeps_path_unchanged(self):
        builtin = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
        env = {"pAtH": r"C:\Git\bin;;C:\node"}
        child, selected = _windows_shell_environment(env, lambda p: p == builtin)

        self.assertEqual(selected, builtin)
        self.assertEqual(child, env)

    def test_codex_checks_standard_pwsh_installation_outside_path(self):
        pwsh = r"C:\Program Files\PowerShell\7\pwsh.exe"
        env = {"PATH": r"C:\Git\bin"}
        child, selected = _windows_shell_environment(env, lambda p: p == pwsh)

        self.assertEqual(selected, pwsh)
        self.assertEqual(child, env)

    def test_windows_on_another_drive_adds_builtin_to_child_path(self):
        builtin = r"D:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
        env = {"pAtH": r"C:\Git\bin", "WiNdIr": r"D:\Windows"}
        child, selected = _windows_shell_environment(env, lambda p: p == builtin)

        self.assertEqual(selected, builtin)
        self.assertEqual(child["pAtH"], r'"D:\Windows\System32\WindowsPowerShell\v1.0";C:\Git\bin')

    def test_store_preview_alias_visible_without_following_target(self):
        preview = r"C:\Users\한 글\AppData\Local\Microsoft\WindowsApps\Microsoft.PowerShellPreview_8wekyb3d8bbwe"
        builtin = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
        env = {"Path": f'"{preview}";;C:\\Python'}
        with patch("app.plugins.codex_assistant.cli.os.path.lexists", side_effect=lambda p: p == preview + r"\pwsh.exe"):
            child, selected = _windows_shell_environment(env, lambda p: p == builtin)

        self.assertEqual(selected, builtin)
        self.assertEqual(child["Path"], r";C:\Python")

    def test_app_server_ignores_earlier_shim_but_preserves_command_extensions(self):
        shim = r"C:\Python\Scripts\pwsh.cmd"
        native = r"C:\PowerShell 7\pwsh.exe"
        full_path = r"C:\Python\Scripts;C:\PowerShell 7;C:\Git\cmd;C:\Node"
        original = {"Path": full_path, "PathExt": ".COM;.EXE;.BAT;.CMD"}
        parent_env = dict(original)
        path_files = {shim.lower(), native.lower()}
        with (
            patch("app.plugins.codex_assistant.cli.os.name", "nt"),
            patch("app.plugins.codex_assistant.cli.os.environ", parent_env),
            patch("app.plugins.codex_assistant.cli.os.path.isfile", side_effect=lambda p: p.lower() in path_files),
            patch("app.plugins.codex_assistant.cli.codex_command", side_effect=lambda *args: ["codex", *args]),
        ):
            command, options, shell = codex_app_server_launch()

        self.assertEqual(shell, native)
        self.assertEqual(options["env"], {"Path": full_path, "PathExt": ".EXE"})
        self.assertEqual(parent_env, original)
        self.assertEqual(command[:3], ["codex", "app-server", "-c"])
        self.assertEqual(tomllib.loads(command[3])["shell_environment_policy"]["set"], {"PATHEXT": original["PathExt"]})

    def test_same_directory_shim_only_changes_discovery_if_extension_has_priority(self):
        directory = r"C:\PowerShell 7"
        native = directory + r"\pwsh.exe"
        existing_paths = {native, directory + r"\pwsh.bat"}
        for extensions, expected in ((".bat;.exe", ".EXE"), (".exe;.bat", ".exe;.bat")):
            with self.subTest(extensions=extensions):
                original = {"Path": directory, "PATHEXT": extensions}
                child, selected = _windows_shell_environment(original, existing_paths.__contains__)
                self.assertEqual(child, {"Path": directory, "PATHEXT": expected})
                self.assertEqual(selected, native)

    def test_builtin_shell_is_found_when_a_legacy_shim_would_shadow_it(self):
        shim = r"C:\Git\cmd\powershell.cmd"
        builtin = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
        original = {"Path": r"C:\Git\cmd", "PATHEXT": ".exe;.cmd"}
        child, shell = _windows_shell_environment(original, {shim, builtin}.__contains__)

        self.assertEqual(shell, builtin)
        self.assertEqual(child, {"Path": original["Path"], "PATHEXT": ".EXE"})

    def test_app_server_restores_full_path_for_commands_only_if_discovery_changed(self):
        alias = r"C:\Users\한 글\AppData\Local\Microsoft\WindowsApps"
        regular = r"C:\도구;PowerShell 📁\7"
        full_path = f'"{alias}";"{regular}";;C:\\Git\\cmd;C:\\Python;C:\\Node'
        original = {"pAtH": full_path, "SystemRoot": r"C:\Windows"}
        parent_env = dict(original)
        exe_paths = {alias + r"\pwsh.exe", regular + r"\pwsh.exe"}
        with (
            patch("app.plugins.codex_assistant.cli.os.name", "nt"),
            patch("app.plugins.codex_assistant.cli.os.environ", parent_env),
            patch("app.plugins.codex_assistant.cli.os.path.isfile", side_effect=lambda p: p in exe_paths),
            patch("app.plugins.codex_assistant.cli.codex_command", side_effect=lambda *args: ["codex", *args]),
        ):
            command, options, shell = codex_app_server_launch()
            other_options = codex_process_options()
            exe_paths.remove(alias + r"\pwsh.exe")
            unchanged_command, unchanged_options, _ = codex_app_server_launch()

        self.assertEqual(shell, regular + r"\pwsh.exe")
        self.assertEqual(options["env"]["pAtH"], full_path.split(";", 1)[1])
        self.assertEqual(parent_env, original)
        self.assertEqual(other_options["env"], original)
        self.assertEqual(command[:3], ["codex", "app-server", "-c"])
        self.assertEqual(tomllib.loads(command[3])["shell_environment_policy"]["set"]["PATH"], full_path)
        self.assertEqual(unchanged_command, ["codex", "app-server"])
        self.assertEqual(unchanged_options["env"], original)

    def test_non_windows_launch_does_not_change_environment(self):
        with patch("app.plugins.codex_assistant.cli.os.name", "posix"), patch("app.plugins.codex_assistant.cli.codex_command", side_effect=lambda *args: ["codex", *args]):
            command, options, shell = codex_app_server_launch()
        self.assertEqual(command, ["codex", "app-server"])
        self.assertIsNone(shell)
        self.assertTrue(options["start_new_session"])
