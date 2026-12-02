import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from app.plugins.codex_assistant import cli
from app.plugins.codex_assistant.app_server import AppServerClient


class WindowsCodexShutdownTests(unittest.IsolatedAsyncioTestCase):
    async def test_app_server_closes_stdin_before_waiting_for_exit(self) -> None:
        stdin = Mock()

        async def wait_for_exit():
            stdin.close.assert_called_once_with()
            return 0

        proc = SimpleNamespace(stdin=stdin, wait=AsyncMock(side_effect=wait_for_exit))
        client = AppServerClient()
        client._windows = True
        client._proc = proc

        with patch("app.plugins.codex_assistant.app_server.stop_codex_process", new_callable=AsyncMock) as force_stop:
            await client.stop()

        force_stop.assert_not_awaited()
        self.assertIsNone(client._proc)

    async def test_app_server_forces_shutdown_if_eof_does_not_stop_it(self) -> None:
        proc = SimpleNamespace(stdin=Mock(), wait=AsyncMock(side_effect=asyncio.TimeoutError))
        client = AppServerClient()
        client._windows = True
        client._proc = proc

        with patch("app.plugins.codex_assistant.app_server.stop_codex_process", new_callable=AsyncMock) as force_stop:
            await client.stop()

        proc.stdin.close.assert_called_once_with()
        force_stop.assert_awaited_once_with(proc)

    async def test_taskkill_failure_allows_pending_process_exit(self) -> None:
        proc = SimpleNamespace(pid=42, returncode=None, wait=AsyncMock(return_value=0))
        killer = SimpleNamespace(returncode=1, wait=AsyncMock(return_value=1))
        with (
            patch.object(cli, "os", SimpleNamespace(name="nt")),
            patch.object(asyncio, "create_subprocess_exec", AsyncMock(return_value=killer)) as spawn,
        ):
            await cli.stop_codex_process(proc)

        self.assertEqual(spawn.await_args.args, ("taskkill.exe", "/PID", "42", "/T", "/F"))
        proc.wait.assert_awaited_once()

    async def test_taskkill_failure_is_reported_when_process_does_not_exit(self) -> None:
        proc = SimpleNamespace(pid=42, returncode=None, wait=AsyncMock(side_effect=asyncio.TimeoutError))
        killer = SimpleNamespace(returncode=1, wait=AsyncMock(return_value=1))
        with (
            patch.object(cli, "os", SimpleNamespace(name="nt")),
            patch.object(asyncio, "create_subprocess_exec", AsyncMock(return_value=killer)),
            self.assertRaisesRegex(RuntimeError, "Codex 프로세스를 종료하지 못했습니다"),
        ):
            await cli.stop_codex_process(proc)
