"""codex app-server 프로세스 관리 + JSON-RPC 클라이언트.

codex 는 `codex app-server` 로 실행하면 JSON-RPC 2.0 프로토콜을 stdio 로 노출한다.
이 프로토콜은 공식 VSCode 확장이 사용하는 것과 동일하며, `item/agentMessage/delta` 같은
토큰 단위 스트리밍 이벤트를 제공한다.

싱글턴 프로세스로 관리하며 여러 챗 세션(thread)이 하나의 프로세스를 공유한다.
- 지연 시작: 첫 요청 시 프로세스 스폰
- 자동 재시작: 프로세스 종료 시 다음 요청에서 재시작 (미구현: 필요 시 확장)
- 종료: 플러그인 uninstall 또는 앱 종료 시 stop()

프로토콜 참고:
  codex app-server generate-json-schema --out <dir>
"""
from __future__ import annotations

import asyncio
from collections import deque
import inspect
import json
import logging
import ntpath
import re
import uuid
from typing import Any, Callable

from .cli import WindowsShellNotFoundError, codex_app_server_launch, is_windows_store_powershell, stop_codex_process

log = logging.getLogger("plugins.codex_assistant.app_server")

Listener = Callable[[str, dict], None]
DynamicToolHandler = Callable[[Any], Any]


class AppServerError(RuntimeError):
    def __init__(
        self, message: str, *, rpc_code: int | None = None, shell_spawn_error: int | str | None = None
    ) -> None:
        super().__init__(message)
        self.rpc_code = rpc_code
        self.shell_spawn_error = shell_spawn_error


_WINDOWS_CREATE_PROCESS = re.compile(
    r"\bCreateProcess(?:AsUser)?W failed\s*:\s*(\d+)\b", re.IGNORECASE
)
_SPAWN_EPERM = re.compile(r"\bspawn\s+EPERM\b", re.IGNORECASE)


def windows_shell_spawn_error(message: object) -> int | str | None:
    """Extract the process-creation code without retaining the command or cwd."""
    if not isinstance(message, str):
        return None
    match = _WINDOWS_CREATE_PROCESS.search(message)
    if match:
        return int(match[1])
    return "EPERM" if _SPAWN_EPERM.search(message) else None


def windows_shell_spawn_message(code: int | str) -> str:
    if code == "EPERM":
        return (
            "Windows에서 명령에 필요한 프로세스를 시작할 권한이 거부되었습니다 (EPERM). "
            "Twill을 완전히 종료한 뒤 다시 실행해 보세요. 문제가 계속되면 진단 로그를 확인하세요."
        )
    cause = "액세스가 거부되어 " if code == 5 else ""
    error = f" (오류 {code})" if code != "unknown" else ""
    return (
        f"Windows에서 {cause}셸 프로세스를 시작하지 못했습니다{error}. "
        "Twill을 완전히 종료한 뒤 다시 실행해 보세요. "
        "문제가 계속되면 진단 로그에서 PowerShell 경로와 Windows 오류 코드를 확인하세요."
    )


def command_shell_spawn_error(item: dict) -> int | str | None:
    """Recognize Codex's launch-failure item, which can share the failed status of an exit."""
    exit_code = item.get("exitCode", item.get("exit_code"))
    if item.get("status") != "failed" or item.get("processId") or exit_code not in (None, -1):
        return None
    output = item.get("aggregatedOutput")
    if not isinstance(output, str):
        return None
    if output.lstrip().lower().startswith("failed to create unified exec process:"):
        return windows_shell_spawn_error(output) or "unknown"
    if output.lstrip().lower().startswith("createprocess"):
        return windows_shell_spawn_error(output)
    return None


def _app_server_command(binary: str) -> tuple[str, str]:
    """Return the Codex app-server command.

    Stdio is the app-server's default transport. Recent CLI versions expose a
    ``--stdio`` alias, but older supported versions reject that flag, so the bare
    command is the most broadly compatible form.
    """
    return binary, "app-server"


# Both current and legacy command/file approval requests need an explicit answer.
_APPROVAL_METHODS = {
    "item/commandExecution/requestApproval", "execCommandApproval",
    "item/fileChange/requestApproval", "applyPatchApproval",
}


# stdout 파이프의 한 줄 최대 크기. asyncio 기본값(64KB)은 codex 가 큰 도구 출력(예: rg --files -uu
# 전체 목록)을 하나의 JSON-RPC 라인으로 내려보내면 초과해서 read loop 가 ValueError 로 죽고,
# 진행 중이던 턴이 응답 없이 영원히 매달리는 사고가 실제로 발생했다 (2026-07-12).
_STREAM_LIMIT = 16 * 1024 * 1024  # 16MB


class AppServerClient:
    def __init__(self) -> None:
        self._proc: asyncio.subprocess.Process | None = None
        self._reader_task: asyncio.Task | None = None
        self._stderr_task: asyncio.Task | None = None
        self._stderr_tail: deque[str] = deque(maxlen=20)
        self._next_id = 1
        self._pending: dict[int, asyncio.Future] = {}
        self._listeners: set[Listener] = set()
        self._dynamic_tool_handlers: dict[str, DynamicToolHandler] = {}
        self._start_lock = asyncio.Lock()
        self._initialized = False
        self.maintenance_reason: str | None = None
        self.shell_context = ""
        self._windows = False
        self._shell_path = ""
        self._shell_version = ""
        self._codex_version = ""
        self._approval_policies: dict[str, str] = {}
        self._approvals: dict[str, dict] = {}
        self._server_tasks: set[asyncio.Task] = set()

    # ─────────────────────────────────────────────────────────
    # 프로세스 라이프사이클
    # ─────────────────────────────────────────────────────────
    @property
    def uses_windows_shell(self) -> bool:
        return self._windows

    async def ensure_started(self) -> None:
        if self.maintenance_reason:
            raise AppServerError(self.maintenance_reason)
        if self._proc and self._proc.returncode is None and self._initialized:
            return
        async with self._start_lock:
            if self.maintenance_reason:
                raise AppServerError(self.maintenance_reason)
            if self._proc and self._proc.returncode is None and self._initialized:
                return
            try:
                options = await self._spawn()
                await self._handshake(options)
            except (Exception, asyncio.CancelledError):
                if self._proc:
                    try:
                        await self._stop()
                    except Exception as exc:
                        log.warning("Codex app-server startup cleanup failed (%s)", type(exc).__name__)
                raise

    async def _spawn(self) -> dict:
        # read loop 사망 후 재시작하는 경우, 이전 프로세스가 살아있으면 고아로 남지 않게 정리
        if self._proc and self._proc.returncode is None:
            log.warning("terminating stale app-server (pid=%s) before respawn", self._proc.pid)
            await self._stop()
        self.shell_context = self._shell_path = self._shell_version = self._codex_version = ""
        try:
            command, options, shell = await asyncio.to_thread(codex_app_server_launch)
        except WindowsShellNotFoundError as exc:
            self._log_windows_failure("shell_discovery")
            raise AppServerError(str(exc)) from None
        self._windows = shell is not None
        self._shell_path = shell or ""
        proc = await self._start_process(
            "app_server_spawn",
            *command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=_STREAM_LIMIT,
            **options,
        )
        self._proc = proc
        self._next_id = 1
        self._pending.clear()
        self._stderr_tail.clear()
        self._reader_task = asyncio.create_task(self._read_loop(proc))
        self._stderr_task = asyncio.create_task(self._drain_stderr(proc))
        log.info("codex app-server started (pid=%s)", proc.pid)
        return options

    async def _start_process(self, stage: str, *command: str, **options: Any) -> asyncio.subprocess.Process:
        try:
            return await asyncio.create_subprocess_exec(*command, **options)
        except OSError as exc:
            if not self._windows:
                raise
            code = getattr(exc, "winerror", None) or exc.errno or "unknown"
            self._log_windows_failure(stage, error_code=code)
            if stage == "shell_probe_spawn":
                raise AppServerError(windows_shell_spawn_message(code), shell_spawn_error=code) from None
            raise AppServerError(
                f"Windows에서 Codex 실행 서버를 시작하지 못했습니다 (오류 {code}). "
                "Twill을 다시 실행해 보세요. 문제가 계속되면 Codex 진단 로그를 확인하세요."
            ) from None

    async def _handshake(self, options: dict) -> None:
        result = await self._request(
            "initialize",
            {
                "clientInfo": {"name": "note-app", "version": "0.1.0"},
                "capabilities": {"experimentalApi": True},
            },
            timeout=15,
        )
        await self.notify("initialized", {})
        if self._windows:
            match = re.match(r"[^/\s]+/(\d+\.\d+\.\d+(?:-[\w.]+)?)\b", str(result.get("userAgent") or ""))
            self._codex_version = match[1] if match else "unknown"
            await self._inspect_windows_shell(options)
        self._initialized = True
        log.info("codex app-server initialized")

    async def _inspect_windows_shell(self, options: dict) -> None:
        try:
            info = await self._request("environment/info", {"environmentId": "local"}, timeout=10)
        except AppServerError as exc:
            if exc.rpc_code != -32601:
                self._log_windows_failure("shell_discovery", error_code=exc.rpc_code)
                raise AppServerError("Codex가 사용할 PowerShell 경로를 확인하지 못했습니다. Twill을 다시 실행해 보세요.") from None
        else:
            shell = info.get("shell")
            path = shell.get("path") if isinstance(shell, dict) else None
            if (not isinstance(path, str) or not ntpath.isabs(path)
                    or ntpath.basename(path).lower() not in {"pwsh.exe", "powershell.exe"}):
                self._log_windows_failure("shell_discovery")
                raise AppServerError("Codex가 PowerShell을 선택하지 못했습니다. Twill을 다시 실행해 보세요.")
            self._shell_path = path
            if await asyncio.to_thread(is_windows_store_powershell, self._shell_path):
                self._log_windows_failure("shell_discovery")
                raise AppServerError(
                    "Codex가 샌드박스에서 시작할 수 없는 Microsoft Store PowerShell을 선택했습니다. "
                    "Twill을 완전히 종료한 뒤 다시 실행해 보세요. 문제가 계속되면 진단 로그를 확인하세요."
                )
        proc = await self._start_process(
            "shell_probe_spawn", self._shell_path, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command",
            "$PSVersionTable.PSVersion.ToString()",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            **options,
        )
        try:
            output, _ = await asyncio.wait_for(proc.communicate(), timeout=10)
        except (asyncio.TimeoutError, asyncio.CancelledError) as exc:
            await stop_codex_process(proc)
            if isinstance(exc, asyncio.CancelledError):
                raise
            self._log_windows_failure("shell_probe_timeout")
            raise AppServerError("PowerShell 버전 확인 시간이 초과되었습니다. Twill을 다시 실행해 보세요.") from None
        version = output.decode("ascii", errors="replace").strip()
        if proc.returncode != 0 or not re.fullmatch(r"\d+(?:\.\d+){1,3}(?:-[\w.]+)?", version):
            self._log_windows_failure("shell_probe_exit", exit_code=proc.returncode)
            raise AppServerError("PowerShell 버전을 확인하지 못했습니다. 진단 로그에서 PowerShell 경로를 확인하세요.")
        self._shell_version = version
        self.shell_context = (
            f"\nThe Windows shell used by the command tool is {self._shell_path} (PowerShell {version}). "
            "Write commands for this shell. For UTF-8 input piped to native programs, set "
            "$OutputEncoding to [System.Text.UTF8Encoding]::new($false). "
            "When UTF-8 console output is needed, set [Console]::OutputEncoding to the same encoding. "
            "When reading or writing UTF-8 text files, specify the encoding explicitly."
        )
        if version.startswith("5."):
            self.shell_context += (
                " PowerShell 5.1 does not support && or ||. "
                "Use separate lines for unconditional commands. For conditional commands, "
                "check $? or the native program's $LASTEXITCODE immediately after it runs."
            )
        log.info("Codex Windows shell selected: path=%s powershell=%s codex=%s", self._shell_path, version, self._codex_version)

    def _log_windows_failure(
        self, stage: str, *, error_code: int | str | None = None, exit_code: int | None = None,
        thread_id: str | None = None,
    ) -> None:
        log.warning(
            "Codex Windows execution failed: stage=%s shell=%s powershell=%s codex=%s windows_error=%s exit_code=%s thread=%s",
            stage, self._shell_path, self._shell_version, self._codex_version, error_code, exit_code, thread_id,
        )

    async def _read_windows_sandbox_mode(self, cwd: str | None) -> str:
        # config/read reports the configured implementation, which can differ from
        # the backend selected by Codex at runtime. The thread reports its policy.
        configured_mode = "unknown"
        try:
            config_result = await self._request("config/read", {"cwd": cwd, "includeLayers": False}, timeout=3)
        except (AppServerError, OSError):
            pass
        else:
            config = config_result.get("config")
            windows = config.get("windows") if isinstance(config, dict) else None
            mode = windows.get("sandbox") if isinstance(windows, dict) else None
            if mode in ("unelevated", "elevated", "mxc"):
                configured_mode = mode
        return configured_mode

    async def stop(self) -> None:
        async with self._start_lock:
            await self._stop()

    async def _stop(self) -> None:
        proc = self._proc
        if proc and self._windows and proc.stdin:
            # A stdio app-server shuts down after EOF. Let it release its own
            # sandbox children before resorting to taskkill on Windows.
            proc.stdin.close()
            try:
                await asyncio.wait_for(proc.wait(), timeout=3)
            except asyncio.TimeoutError:
                await stop_codex_process(proc)
        elif proc:
            await stop_codex_process(proc)
        tasks = [task for task in (self._reader_task, self._stderr_task) if task] + list(self._server_tasks)
        for task in self._server_tasks:
            task.cancel()
        self._approvals.clear()
        self._approval_policies.clear()
        if self._reader_task:
            self._reader_task.cancel()
        if self._stderr_task:
            self._stderr_task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._proc = None
        self._reader_task = None
        self._stderr_task = None
        self._initialized = False
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(AppServerError("app-server 프로세스가 종료됨"))
        self._pending.clear()

    # ─────────────────────────────────────────────────────────
    # JSON-RPC 요청/알림
    # ─────────────────────────────────────────────────────────
    async def request(self, method: str, params: dict | None = None, timeout: float = 30) -> dict:
        if method != "initialize":
            await self.ensure_started()
        if method in {"thread/start", "thread/resume"} and self.shell_context:
            params = {
                **(params or {}),
                "developerInstructions": str((params or {}).get("developerInstructions") or "") + self.shell_context,
            }
            # Collect the optional diagnostics before creating or resuming the
            # thread so a diagnostic request cannot invalidate a successful reply.
            configured_mode = await self._read_windows_sandbox_mode(params.get("cwd"))
            result = await self._request(method, params, timeout)
            policy = result.get("sandbox")
            thread = result.get("thread")
            log.info(
                "Codex Windows thread sandbox: policy=%s configured_implementation=%s thread=%s",
                policy.get("type") if isinstance(policy, dict) else None,
                configured_mode,
                thread.get("id") if isinstance(thread, dict) else None,
            )
            return result
        return await self._request(method, params, timeout)

    async def _request(self, method: str, params: dict | None = None, timeout: float = 30) -> dict:
        if not self._proc or not self._proc.stdin:
            raise AppServerError("app-server 프로세스가 실행 중이 아닙니다")
        msg_id = self._next_id
        self._next_id += 1
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[msg_id] = fut
        payload = {"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params or {}}
        try:
            self._proc.stdin.write((json.dumps(payload) + "\n").encode())
            await self._proc.stdin.drain()
            return await asyncio.wait_for(fut, timeout=timeout)
        except asyncio.TimeoutError:
            raise AppServerError(f"{method} 요청 시간 초과 ({timeout}s)")
        finally:
            if self._pending.get(msg_id) is fut:
                self._pending.pop(msg_id)

    async def notify(self, method: str, params: dict | None = None) -> None:
        if not self._proc or not self._proc.stdin:
            raise AppServerError("app-server 프로세스가 실행 중이 아닙니다")
        payload = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        self._proc.stdin.write((json.dumps(payload) + "\n").encode())
        await self._proc.stdin.drain()

    def register_dynamic_tool(self, name: str, handler: DynamicToolHandler) -> None:
        """thread/start에 노출한 동적 도구의 앱 측 실행기를 등록한다."""
        self._dynamic_tool_handlers[name] = handler

    def set_approval_policy(self, thread_id: str, policy: str) -> None:
        self._approval_policies[thread_id] = policy

    def pending_approvals(self) -> list[dict]:
        return [{k: v for k, v in item.items() if k != "future"} for item in self._approvals.values()]

    def resolve_approval(self, request_id: str, decision: str) -> bool:
        item = self._approvals.get(request_id)
        if not item or item["future"].done():
            return False
        item["future"].set_result({"decision": decision})
        return True

    def clear_approvals(self, thread_id: str) -> None:
        for item in list(self._approvals.values()):
            if item["thread_id"] == thread_id and not item["future"].done():
                item["future"].set_result({"decision": "cancel"})

    async def _respond_to_server_request(
        self,
        msg_id: Any,
        method: str,
        params: dict[str, Any],
    ) -> None:
        """codex 가 보낸 승인/입력 요청(request)에 응답. 응답이 없으면 codex 가 무기한 대기한다."""
        process = self._proc
        if method == "item/tool/call":
            tool_name = str(params.get("tool") or "")
            handler = self._dynamic_tool_handlers.get(tool_name)
            if handler is None:
                result = {
                    "success": False,
                    "contentItems": [
                        {"type": "inputText", "text": f"등록되지 않은 앱 도구입니다: {tool_name}"}
                    ],
                }
            else:
                try:
                    output = (handler(params.get("arguments")) if inspect.iscoroutinefunction(handler)
                              else await asyncio.to_thread(handler, params.get("arguments")))
                    if inspect.isawaitable(output):
                        output = await output
                    text = output if isinstance(output, str) else json.dumps(output, ensure_ascii=False)
                    result = {
                        "success": True,
                        "contentItems": [{"type": "inputText", "text": text}],
                    }
                except Exception as exc:  # noqa: BLE001
                    log.exception("dynamic tool '%s' failed", tool_name)
                    result = {
                        "success": False,
                        "contentItems": [{"type": "inputText", "text": str(exc)}],
                    }
        else:
            if method in _APPROVAL_METHODS:
                thread_id = str(params.get("threadId") or params.get("conversationId") or "")
                if self._approval_policies.get(thread_id) == "never":
                    result = {"decision": "decline"}
                elif thread_id in self._approval_policies:
                    request_id = uuid.uuid4().hex
                    future = asyncio.get_running_loop().create_future()
                    self._approvals[request_id] = {
                        "id": request_id, "thread_id": thread_id, "method": method,
                        "reason": str(params.get("reason") or ""),
                        "command": str(params.get("command") or ""),
                        "cwd": str(params.get("cwd") or ""),
                        "details": {key: params[key] for key in ("commandActions", "changes", "grantRoot", "additionalPermissions", "networkApprovalContext") if params.get(key) is not None},
                        "future": future,
                    }
                    try:
                        result = await future
                    finally:
                        self._approvals.pop(request_id, None)
                else:
                    result = {"decision": "decline"}
            else:
                result = None
        if not self._proc or self._proc is not process or not self._proc.stdin:
            return
        if result is None:
            log.warning("unsupported server request: %s", method)
            payload = {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32601, "message": f"Twill does not support {method}"}}
        else:
            if method in {"execCommandApproval", "applyPatchApproval"}:
                result = {"decision": {"accept": "approved", "decline": "denied", "cancel": "abort"}[result["decision"]]}
            payload = {"jsonrpc": "2.0", "id": msg_id, "result": result}
        try:
            self._proc.stdin.write((json.dumps(payload) + "\n").encode())
            await self._proc.stdin.drain()
        except Exception:  # noqa: BLE001
            log.exception("failed to respond to server request '%s'", method)

    # ─────────────────────────────────────────────────────────
    # 알림 구독
    # ─────────────────────────────────────────────────────────
    def subscribe(self, listener: Listener) -> Callable[[], None]:
        self._listeners.add(listener)

        def unsubscribe() -> None:
            self._listeners.discard(listener)

        return unsubscribe

    # ─────────────────────────────────────────────────────────
    # 내부 리더
    # ─────────────────────────────────────────────────────────
    async def _drain_stderr(self, proc: asyncio.subprocess.Process) -> None:
        """stderr가 가득 차 app-server가 멈추는 일을 막고, 종료 원인을 남긴다."""
        assert proc.stderr
        try:
            async for line in proc.stderr:
                text = line.decode(errors="replace").strip()
                if text and proc is self._proc:
                    if self._windows:
                        code = windows_shell_spawn_error(text)
                        if code is not None:
                            self._log_windows_failure("process_spawn", error_code=code)
                    else:
                        self._stderr_tail.append(text)
                        log.debug("app-server stderr: %s", text)
        except asyncio.CancelledError:
            pass
        except Exception:  # noqa: BLE001
            log.exception("app-server stderr reader crashed")

    async def _read_loop(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stdout
        try:
            async for line in proc.stdout:
                text = line.decode(errors="ignore").strip()
                if not text:
                    continue
                try:
                    msg = json.loads(text)
                except json.JSONDecodeError:
                    if self._windows:
                        log.debug("non-JSON app-server stdout (length=%s)", len(text))
                    else:
                        log.debug("non-JSON stdout: %s", text[:120])
                    continue
                if not isinstance(msg, dict):
                    continue
                if "id" in msg and ("result" in msg or "error" in msg):
                    fut = self._pending.pop(msg["id"], None)
                    if fut and not fut.done():
                        if "error" in msg:
                            err = msg["error"]
                            message = str(err.get("message") or "RPC error") if isinstance(err, dict) else str(err)
                            rpc_code = err.get("code") if isinstance(err, dict) else None
                            spawn_error = windows_shell_spawn_error(message) if self._windows else None
                            if spawn_error is not None:
                                self._log_windows_failure("process_spawn", error_code=spawn_error)
                                message = windows_shell_spawn_message(spawn_error)
                            fut.set_exception(AppServerError(message, rpc_code=rpc_code, shell_spawn_error=spawn_error))
                        else:
                            fut.set_result(msg.get("result") or {})
                    continue
                method = msg.get("method")
                if not method:
                    continue
                params = msg.get("params") or {}
                if "id" in msg:
                    # 서버(codex)가 클라이언트에게 보낸 request (승인/입력 요청 등).
                    # JSON-RPC notification 은 id 가 없으므로 이 분기로 들어오지 않음.
                    task = asyncio.create_task(self._respond_to_server_request(msg["id"], method, params))
                    self._server_tasks.add(task)
                    task.add_done_callback(self._server_tasks.discard)
                    continue
                if method in {"turn/completed", "thread/closed"}:
                    self.clear_approvals(str(params.get("threadId") or ""))
                if self._windows:
                    params = self._diagnose_windows_notification(method, params)
                for listener in list(self._listeners):
                    try:
                        listener(method, params)
                    except Exception:  # noqa: BLE001
                        log.exception("listener error")
        except asyncio.CancelledError:
            pass
        except Exception:  # noqa: BLE001
            log.exception("app-server read loop crashed")
        finally:
            # 새 프로세스가 이미 떠 있으면 이전 reader가 새 요청·리스너까지 종료시키면 안 된다.
            if proc is not self._proc:
                return
            if proc.returncode is None:
                try:
                    await asyncio.wait_for(proc.wait(), timeout=0.2)
                except asyncio.TimeoutError:
                    pass
            detail = (
                f"종료 코드 {proc.returncode}"
                if proc.returncode is not None
                else "표준 출력 스트림이 예기치 않게 닫힘"
            )
            if self._stderr_tail:
                log.error("codex app-server 연결 종료 (%s): %s", detail, self._stderr_tail[-1])
            else:
                log.error("codex app-server 연결 종료 (%s)", detail)
            # 프로세스 종료 시 대기 중인 future 모두 실패 처리
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(AppServerError(f"app-server 프로세스가 종료됨 ({detail})"))
            self._pending.clear()
            self._initialized = False
            for task in self._server_tasks:
                task.cancel()
            self._approvals.clear()
            self._approval_policies.clear()
            # 진행 중인 턴 구독자들에게 연결 단절을 알림 — 이게 없으면 run_turn 이
            # turn/completed 를 기다리며 영원히 매달린다 (13:00 실행 33분 고착의 직접 원인).
            for listener in list(self._listeners):
                try:
                    listener("__connection_lost__", {"detail": detail})
                except Exception:  # noqa: BLE001
                    log.exception("listener disconnect notify error")

    def _diagnose_windows_notification(self, method: str, params: dict) -> dict:
        thread_id = params.get("threadId")
        if method == "item/completed":
            item = params.get("item")
            if isinstance(item, dict) and item.get("type") in {"commandExecution", "command_execution"}:
                spawn_error = command_shell_spawn_error(item)
                exit_code = item.get("exitCode", item.get("exit_code"))
                if spawn_error is not None:
                    self._log_windows_failure("shell_spawn", error_code=spawn_error, thread_id=thread_id)
                    return {
                        **params,
                        "_windows_shell_spawn_error": spawn_error,
                        "item": {**item, "aggregatedOutput": windows_shell_spawn_message(spawn_error)},
                    }
                if isinstance(exit_code, int) and exit_code != 0:
                    self._log_windows_failure("command_exit", exit_code=exit_code, thread_id=thread_id)
        error_container = params.get("turn") if method == "turn/completed" else params if method == "error" else None
        error = error_container.get("error") if isinstance(error_container, dict) else None
        spawn_error = windows_shell_spawn_error(error.get("message")) if isinstance(error, dict) else None
        if spawn_error is not None:
            self._log_windows_failure("process_spawn", error_code=spawn_error, thread_id=thread_id)
            redacted = {
                **error_container,
                "error": {"message": windows_shell_spawn_message(spawn_error), "_windows_shell_spawn_error": spawn_error},
            }
            return {**params, "turn": redacted} if method == "turn/completed" else redacted
        return params


client = AppServerClient()
