import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.plugins.codex_assistant.app_server import AppServerClient, AppServerError
from app.plugins.codex_assistant.codex_engine import _classify


class WindowsShellContextTests(unittest.IsolatedAsyncioTestCase):
    async def test_codex_reported_shell_guides_new_and_resumed_threads(self):
        client = AppServerClient()
        client._windows = True
        client._shell_path = r"C:\Program Files\PowerShell\7\pwsh.exe"
        actual_shell = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
        proc = SimpleNamespace(communicate=AsyncMock(return_value=(b"5.1.26100.9444\r\n", None)), returncode=0)
        responses = {
            "initialize": {"userAgent": "twill/0.159.3 (Windows)"},
            "environment/info": {"shell": {"name": "powershell", "path": actual_shell}},
            "config/read": {"config": {"windows": {"sandbox": "unelevated"}}},
            "thread/start": {"thread": {"id": "new"}, "sandbox": {"type": "workspaceWrite"}},
            "thread/resume": {"thread": {"id": "existing"}, "sandbox": {"type": "workspaceWrite"}},
        }
        rpc = AsyncMock(side_effect=lambda method, *args, **kwargs: responses[method])
        params = {"developerInstructions": "Keep existing instructions.", "cwd": r"C:\프로젝트 폴더"}
        with (
            patch.object(client, "_request", rpc),
            patch.object(client, "notify", AsyncMock()),
            patch.object(client, "ensure_started", AsyncMock()),
            patch.object(client, "_start_process", AsyncMock(return_value=proc)) as spawn,
            self.assertLogs("plugins.codex_assistant.app_server", level="INFO") as logs,
        ):
            await client._handshake({})
            for method in ("thread/start", "thread/resume"):
                await client.request(method, params)
                sent = rpc.await_args.args[1]["developerInstructions"]
                self.assertTrue(sent.startswith(params["developerInstructions"]))
                self.assertIn(actual_shell, sent)
                self.assertIn("5.1.26100.9444", sent)
                self.assertIn("&& or ||", sent)
                self.assertIn("$LASTEXITCODE", sent)

        self.assertEqual(spawn.await_args.args[1], actual_shell)
        self.assertIn("codex=0.159.3", "\n".join(logs.output))
        self.assertIn("policy=workspaceWrite configured_implementation=unelevated", "\n".join(logs.output))

    async def test_older_codex_probes_launch_selected_shell(self):
        client = AppServerClient()
        client._shell_path = r"C:\PowerShell\7\pwsh.exe"
        proc = SimpleNamespace(communicate=AsyncMock(return_value=(b"7.6.6\r\n", None)), returncode=0)
        with (
            patch.object(client, "_request", AsyncMock(side_effect=AppServerError("Method not found", rpc_code=-32601))),
            patch.object(client, "_start_process", AsyncMock(return_value=proc)) as spawn,
        ):
            await client._inspect_windows_shell({})
        self.assertEqual(spawn.await_args.args[1], client._shell_path)
        self.assertIn("PowerShell 7.6.6", client.shell_context)
        self.assertNotIn("&& or ||", client.shell_context)


class WindowsExecutionFailureTests(unittest.TestCase):
    def test_shell_launch_failure_omits_sensitive_diagnostics_and_reports_windows_code(self):
        client = AppServerClient()
        params = {
            "threadId": "thread",
            "item": {
                "type": "commandExecution",
                "id": "command",
                "status": "failed",
                "processId": None,
                "exitCode": -1,
                "aggregatedOutput": "Failed to create unified exec process: CreateProcessAsUserW failed: 5 | cmd=secret",
            },
        }
        with self.assertLogs("plugins.codex_assistant.app_server", level="WARNING") as logs:
            diagnosed = client._diagnose_windows_notification("item/completed", params)
        event = _classify("item/completed", diagnosed, windows=True)
        self.assertFalse(event["success"])
        self.assertEqual(event["stage"], "shell_spawn")
        self.assertEqual(event["windows_error"], 5)
        self.assertIn("액세스가 거부", event["text"])
        self.assertIn("stage=shell_spawn", "\n".join(logs.output))
        self.assertNotIn("secret", str(event) + str(diagnosed) + "\n".join(logs.output))

    def test_executed_command_can_report_its_own_spawn_eperm(self):
        client = AppServerClient()
        params = {
            "item": {
                "type": "commandExecution",
                "status": "failed",
                "exitCode": 1,
                "aggregatedOutput": "Error: spawn EPERM",
            },
        }
        with self.assertLogs("plugins.codex_assistant.app_server", level="WARNING") as logs:
            diagnosed = client._diagnose_windows_notification("item/completed", params)
        event = _classify("item/completed", diagnosed, windows=True)
        self.assertFalse(event["success"])
        self.assertEqual(event["exit_code"], 1)
        self.assertNotIn("windows_error", event)
        self.assertIn("stage=command_exit", "\n".join(logs.output))

    def test_unattributed_eperm_does_not_blame_powershell(self):
        client = AppServerClient()
        with self.assertLogs("plugins.codex_assistant.app_server", level="WARNING"):
            diagnosed = client._diagnose_windows_notification("error", {"error": {"message": "spawn EPERM secret"}})
        event = _classify("error", diagnosed, windows=True)
        self.assertEqual(event["stage"], "process_spawn")
        self.assertEqual(event["windows_error"], "EPERM")
        self.assertIn("명령에 필요한 프로세스", event["message"])
        self.assertNotIn("secret", event["message"])
