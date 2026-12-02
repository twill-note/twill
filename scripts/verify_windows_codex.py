"""Smoke-test the packaged Codex runtime with the Windows unelevated sandbox."""
from __future__ import annotations

import argparse
import asyncio
import base64
from contextlib import chdir
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch


async def verify_shell(
    workspace: Path, expected_shell: str | None, commands_to_check: list[str]
) -> tuple[Path, str]:
    from app.plugins.codex_assistant.app_server import AppServerClient

    client = AppServerClient()
    try:
        environment = await client.request("environment/info", {"environmentId": "local"})
        shell = Path(environment["shell"]["path"])
        directories = tuple(part.lower() for part in shell.parent.parts)
        if (not shell.is_absolute() or shell.name.lower() not in {"powershell.exe", "pwsh.exe"}
                or directories[-2:] == ("microsoft", "windowsapps")
                or any(
                    package.split("_", 1)[0] in {"microsoft.powershell", "microsoft.powershellpreview"}
                    for parent, package in zip(directories, directories[1:])
                    if parent == "windowsapps"
                )):
            raise RuntimeError(f"Codex selected an unexpected PowerShell executable: {shell}")
        if expected_shell and shell.name.lower() != expected_shell:
            raise RuntimeError(f"Expected {expected_shell}, but Codex selected {shell}.")

        checks = "".join(f"Get-Command {command} | Out-Null\n" for command in commands_to_check)
        probe = f"""$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$OutputEncoding = [Console]::OutputEncoding
$PSVersionTable.PSVersion.ToString()
{checks}git --version
if ($LASTEXITCODE -ne 0) {{ exit $LASTEXITCODE }}
git --no-optional-locks -c core.quotePath=false status --short
exit $LASTEXITCODE
"""
        encoded = base64.b64encode(probe.encode("utf-16-le")).decode("ascii")
        result = await client.request("command/exec", {
            "command": [str(shell), "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
            "cwd": str(workspace),
            # The named workspace profile resolves writable roots against this
            # request's cwd instead of the server's legacy policy projection.
            "permissionProfile": ":workspace",
            "timeoutMs": 20_000,
        })
        lines = result["stdout"].splitlines()
        if (result["exitCode"] != 0 or len(lines) < 3 or not lines[1].startswith("git version ")
                or '?? "한글 파일.txt"' not in lines):
            raise RuntimeError(
                f"PowerShell sandbox probe returned exit code {result['exitCode']} "
                "or did not produce the expected PowerShell version, Git version, and Korean filename."
            )
        if shell.name.lower() == "powershell.exe" and not lines[0].startswith("5.1."):
            raise RuntimeError(f"Expected Windows PowerShell 5.1, got {lines[0]} from {shell}.")
        return shell, lines[0]
    finally:
        failure = sys.exception()
        try:
            await client.stop()
        except Exception as cleanup_error:
            if failure is None:
                raise
            failure.add_note(f"Codex app-server cleanup also failed ({type(cleanup_error).__name__}).")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path, help="Path to the packaged codex.exe")
    parser.add_argument("--expected-shell", choices=("powershell.exe", "pwsh.exe"))
    parser.add_argument(
        "--use-host-path", action="store_true",
        help="Use the current PATH to check a clean 5.1, Store-only, or ordinary PowerShell installation.",
    )
    args = parser.parse_args()
    if os.name != "nt":
        parser.error("The PowerShell sandbox probe requires Windows.")

    executable = args.executable.resolve(strict=True)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
    with TemporaryDirectory(prefix="twill-codex-shell-") as directory:
        root = Path(directory).resolve(strict=True)
        codex_home = root / "codex-home"
        codex_home.mkdir()
        (codex_home / "config.toml").write_text('[windows]\nsandbox = "unelevated"\n', encoding="utf-8")
        workspace = root / "한글 프로젝트"
        workspace.mkdir()
        subprocess.run(["git", "init", "--quiet", str(workspace)], check=True)
        (workspace / "한글 파일.txt").touch()

        path = os.environ.get("PATH", "")
        commands_to_check = [
            command for command in ("python.exe", "node.exe") if shutil.which(command, path=path)
        ]
        if not args.use_host_path:
            # Put a simulated Store alias first and check that another command
            # from its directory is still discoverable inside the sandbox.
            alias_dir = root / "Microsoft" / "WindowsApps"
            alias_dir.mkdir(parents=True)
            (alias_dir / "pwsh.exe").touch()
            (alias_dir / "twill-path-probe.cmd").write_text("@exit /b 0\n", encoding="ascii")
            path = str(alias_dir) + os.pathsep + path
            commands_to_check.append("twill-path-probe.cmd")
        env = {
            "CODEX_HOME": str(codex_home),
            "TWILL_CODEX_BINARY": str(executable),
            "PATH": path,
        }
        codex_version = subprocess.check_output([str(executable), "--version"], text=True).strip()
        with patch.dict(os.environ, env), chdir(workspace):
            shell, shell_version = asyncio.run(verify_shell(workspace, args.expected_shell, commands_to_check))
        print(f"Windows {platform.version()}, {codex_version}, unelevated workspace-write sandbox")
        print(f"Verified {shell} ({shell_version}), Git, Korean paths, and the original command PATH.")


if __name__ == "__main__":
    main()
