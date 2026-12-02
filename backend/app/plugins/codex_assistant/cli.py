"""Resolve Codex npm launchers without invoking a command shell on Windows."""
import json
import ntpath
import os
from pathlib import Path
import shutil
import signal
import sys


_CODEX_PWSH_FALLBACK = r"C:\Program Files\PowerShell\7\pwsh.exe"
_WINDOWS_POWERSHELL = r"System32\WindowsPowerShell\v1.0\powershell.exe"


class WindowsShellNotFoundError(FileNotFoundError):
    pass


def codex_process_options() -> dict:
    env = dict(os.environ)
    env.pop("TWILL_DESKTOP_SHUTDOWN_TOKEN", None)
    env.pop("TWILL_DESKTOP_PARENT_PIPE", None)
    if os.name == "nt" and getattr(sys, "frozen", False):
        bundled = ntpath.normcase(ntpath.normpath(sys._MEIPASS))
        for key in list(env):
            if key.lower() == "path":
                entries = []
                for entry in _split_windows_path(env[key]):
                    directory = ntpath.normcase(ntpath.normpath(entry.replace('"', "")))
                    if directory != bundled and not directory.startswith(bundled + "\\"):
                        entries.append(entry)
                env[key] = ";".join(entries)
    return {"env": env, **({"creationflags": 0x08000200} if os.name == "nt" else {"start_new_session": True})}


def _windows_env_key(env: dict[str, str], name: str) -> str:
    return next((key for key in env if key.upper() == name), name)


def _is_store_powershell_path(path: str) -> bool:
    parts = ntpath.normcase(ntpath.normpath(path)).split("\\")
    if parts[-1] not in {"pwsh.exe", "powershell.exe"}:
        return False
    if parts[-3:-1] == ["microsoft", "windowsapps"]:
        return True
    return any(
        parent == "windowsapps"
        and package.split("_", 1)[0] in {"microsoft.powershell", "microsoft.powershellpreview"}
        for parent, package in zip(parts, parts[1:])
    )


def is_windows_store_powershell(path: str) -> bool:
    return _is_store_powershell_path(path) or _is_store_powershell_path(ntpath.realpath(path))


def _windows_shim_shadows_shell(entries: list[str], extensions: list[str], is_file) -> bool:
    """Match Codex's PATH and PATHEXT ordering for the PowerShell command names."""
    directories = [entry.replace('"', "") for entry in entries]
    for executable in ("pwsh", "powershell"):
        first_match = next((
            extension
            for directory in directories
            for extension in extensions
            if is_file(ntpath.join(directory, executable + extension))
        ), None)
        if first_match is not None:
            return first_match.lower() != ".exe"
        if executable == "pwsh" and is_file(_CODEX_PWSH_FALLBACK):
            return False
    return False


def _windows_shell_environment(env: dict[str, str], is_file=None) -> tuple[dict[str, str], str]:
    """Filter only incompatible PowerShell entries during Codex shell discovery.

    The original PATH is restored for commands via shell_environment_policy, so
    unrelated WindowsApps aliases remain available inside the selected shell.
    """
    if is_file is None:
        is_file = os.path.isfile
    result = dict(env)
    path_key = _windows_env_key(env, "PATH")
    # A quoted Windows PATH entry can contain the delimiter itself.
    entries = _split_windows_path(env[path_key]) if path_key in env else []
    discovery_entries = []
    pwsh = None
    legacy_shell = None
    for entry in entries:
        directory = entry.replace('"', "")
        modern = ntpath.join(directory, "pwsh.exe")
        legacy = ntpath.join(directory, "powershell.exe")
        modern_exists = is_file(modern)
        legacy_exists = is_file(legacy)
        # Codex's Windows lookup can see the alias reparse point even when
        # following it fails. Match its presence without executing the alias.
        if any(
            (exists or (os.path.lexists(candidate) and not os.path.isdir(candidate)))
            and is_windows_store_powershell(candidate)
            for candidate, exists in ((modern, modern_exists), (legacy, legacy_exists))
        ):
            continue
        # Blank entries are harmless unless they resolve a shell in the app's
        # working directory. Relative shell paths would also change with cwd.
        if not ntpath.isabs(directory) and (modern_exists or legacy_exists):
            continue
        discovery_entries.append(entry)
        if modern_exists and pwsh is None:
            pwsh = modern
        if legacy_exists and legacy_shell is None:
            legacy_shell = legacy

    # Codex checks this installation even when it is missing from PATH.
    shell = pwsh or (_CODEX_PWSH_FALLBACK if is_file(_CODEX_PWSH_FALLBACK) else None)
    if shell is None:
        program_files = env.get(_windows_env_key(env, "PROGRAMFILES"), r"C:\Program Files")
        installed_pwsh = ntpath.join(program_files, r"PowerShell\7\pwsh.exe")
        if is_file(installed_pwsh):
            shell = installed_pwsh
            discovery_entries.insert(0, f'"{ntpath.dirname(shell)}"')
    if shell is None:
        windir = (
            env.get(_windows_env_key(env, "SYSTEMROOT"))
            or env.get(_windows_env_key(env, "WINDIR"))
            or r"C:\Windows"
        )
        shell = ntpath.join(windir, _WINDOWS_POWERSHELL)
        if not is_file(shell):
            raise WindowsShellNotFoundError(
                "실행 가능한 PowerShell을 찾을 수 없습니다. Windows 기본 PowerShell 경로를 확인하세요."
            )
        default_legacy = ntpath.join(r"C:\Windows", _WINDOWS_POWERSHELL)
        if ntpath.normcase(ntpath.normpath(legacy_shell or default_legacy)) != ntpath.normcase(ntpath.normpath(shell)):
            discovery_entries.insert(0, f'"{ntpath.dirname(shell)}"')

    if discovery_entries != entries:
        result[path_key] = ";".join(discovery_entries)
    extensions_key = _windows_env_key(env, "PATHEXT")
    extensions = [extension for extension in env.get(extensions_key, "").split(";") if extension.startswith(".")]
    if any(extension.lower() != ".exe" for extension in extensions) and _windows_shim_shadows_shell(
        discovery_entries, extensions, is_file
    ):
        # Keep a valid .exe visible even when a shim in the same directory
        # precedes it in PATHEXT. Commands still receive the original PATHEXT.
        result[extensions_key] = ".EXE"
    return result, shell


def _split_windows_path(path: str) -> list[str]:
    entries = []
    start = 0
    quoted = False
    for index, char in enumerate(path):
        if char == '"':
            quoted = not quoted
        elif char == ";" and not quoted:
            entries.append(path[start:index])
            start = index + 1
    entries.append(path[start:])
    return entries


def codex_app_server_launch() -> tuple[list[str], dict, str | None]:
    options = codex_process_options()
    args = ["app-server"]
    shell = None
    if os.name == "nt":
        original = options["env"]
        options["env"], shell = _windows_shell_environment(original)
        for name in ("PATH", "PATHEXT"):
            key = _windows_env_key(original, name)
            if options["env"].get(key) != original.get(key):
                # Restore the user's command lookup, including unrelated aliases
                # and scripts, after Codex has discovered the shell executable.
                value = json.dumps(original.get(key, ""), ensure_ascii=False).replace("\x7f", r"\u007f")
                args += ["-c", f"shell_environment_policy.set.{name}={value}"]
    return codex_command(*args), options, shell


def codex_command(*args: str) -> list[str]:
    from .codex_cli import codex_binary

    binary = codex_binary()
    if not binary:
        raise FileNotFoundError("codex CLI가 설치되어 있지 않습니다")
    return command_for_binary(binary, *args)


def command_for_binary(binary: str, *args: str) -> list[str]:
    if os.name == "nt" and Path(binary).suffix.lower() in {".cmd", ".bat"}:
        launcher = Path(binary).parent / "node_modules" / "@openai" / "codex" / "bin" / "codex.js"
        sibling_node = Path(binary).parent / "node.exe"
        node = str(sibling_node) if sibling_node.is_file() else shutil.which("node")
        if not node or not launcher.is_file():
            raise FileNotFoundError("Codex의 Node.js 실행 경로를 찾을 수 없습니다")
        return [node, str(launcher), *args]
    return [binary, *args]


async def stop_codex_process(proc, timeout: float = 3) -> None:
    """Windows npm launches a Node parent and Rust child; terminate both."""
    import asyncio

    if os.name == 'nt':
        if proc.returncode is not None:
            return
        killer = await asyncio.create_subprocess_exec(
            'taskkill.exe', '/PID', str(proc.pid), '/T', '/F',
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            creationflags=0x08000000,
        )
        try:
            await asyncio.wait_for(killer.wait(), timeout=10)
        except asyncio.TimeoutError:
            killer.kill()
            await killer.wait()
            raise
        try:
            # taskkill can report that the PID is gone before asyncio observes exit.
            await asyncio.wait_for(proc.wait(), timeout=timeout)
        except asyncio.TimeoutError as exc:
            if killer.returncode != 0:
                raise RuntimeError('Codex 프로세스를 종료하지 못했습니다.') from exc
            raise
        return
    # Every managed Codex command starts a new session. Reap that session even
    # if the npm parent has exited while its Rust child still owns a pipe.
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        await asyncio.wait_for(proc.wait(), timeout=timeout)
    except asyncio.TimeoutError:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        await asyncio.wait_for(proc.wait(), timeout=timeout)
