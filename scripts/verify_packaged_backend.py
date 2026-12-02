"""Ensure the shipped backend contains the exact Codex launch and engine code."""
from __future__ import annotations

import argparse
import ast
from pathlib import Path

from PyInstaller.archive.readers import CArchiveReader


def verify(executable: Path) -> None:
    source_dir = Path(__file__).resolve().parents[1] / "backend/app/plugins/codex_assistant"
    archive = CArchiveReader(str(executable))
    pyz_name = next(name for name, entry in archive.toc.items() if entry[-1] == "z")
    pyz = archive.open_embedded_archive(pyz_name)
    for module in ("cli", "app_server", "codex_engine"):
        code = pyz.extract(f"app.plugins.codex_assistant.{module}")
        source = (source_dir / f"{module}.py").read_text(encoding="utf-8")
        if code is None or code != compile(source, code.co_filename, "exec", dont_inherit=True, optimize=0):
            raise RuntimeError(f"Packaged Codex module {module} differs from the release source.")
    tree = ast.parse((source_dir / "codex_engine.py").read_text(encoding="utf-8"))
    base = next(node.value for node in tree.body if isinstance(node, ast.Assign)
                and any(isinstance(target, ast.Name) and target.id == "_BASE_CONFIG" for target in node.targets))
    if ast.literal_eval(base).get("sandbox_workspace_write.network_access") is not True:
        raise RuntimeError("Thread network permission is missing.")
    run_turn = next(node for node in ast.walk(tree) if isinstance(node, ast.AsyncFunctionDef) and node.name == "run_turn")
    if not any(isinstance(node, ast.Dict) and any(
        isinstance(key, ast.Constant) and key.value == "networkAccess"
        and isinstance(value, ast.Constant) and value.value is True
        for key, value in zip(node.keys, node.values)
    ) for node in ast.walk(run_turn)):
        raise RuntimeError("Turn network permission is missing.")
    print(f"Verified packaged Codex launch, app-server, engine, and both network permissions: {executable}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    verify(parser.parse_args().executable)
