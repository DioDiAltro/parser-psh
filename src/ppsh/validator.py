"""Minimum validation and smoke tests for emitted plugin packages."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

from pydantic import BaseModel


class ValidationCheck(BaseModel):
    name: str
    passed: bool
    detail: str = ""


def validate_output(output_dir: Path) -> list[ValidationCheck]:
    """Run structural JSON checks and Node.js syntax/smoke checks on emitted files."""
    checks: list[ValidationCheck] = []

    # 1. plugin.json
    manifest_path = output_dir / "plugin.json"
    if not manifest_path.is_file():
        checks.append(ValidationCheck(name="plugin.json", passed=False, detail="Missing plugin.json at root"))
    else:
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
            ok = isinstance(data, dict) and bool(data.get("name"))
            checks.append(
                ValidationCheck(
                    name="plugin.json",
                    passed=ok,
                    detail="Valid JSON manifest" if ok else "Missing 'name' field",
                )
            )
        except json.JSONDecodeError as exc:
            checks.append(ValidationCheck(name="plugin.json", passed=False, detail=f"Invalid JSON: {exc}"))

    # 2. hooks.json (optional)
    hooks_path = output_dir / "hooks.json"
    if hooks_path.is_file():
        try:
            hdata = json.loads(hooks_path.read_text(encoding="utf-8"))
            ok = isinstance(hdata, dict) and all(
                isinstance(events, dict) for events in hdata.values()
            )
            checks.append(
                ValidationCheck(
                    name="hooks.json",
                    passed=ok,
                    detail="Valid Antigravity hooks.json structure" if ok else "Unexpected hooks.json structure",
                )
            )
        except json.JSONDecodeError as exc:
            checks.append(ValidationCheck(name="hooks.json", passed=False, detail=f"Invalid JSON: {exc}"))

    # 3. Node syntax check on JS scripts
    node_bin = shutil.which("node")
    js_files = sorted(output_dir.glob("scripts/*.js"))
    if js_files and node_bin:
        failed: list[str] = []
        for js in js_files:
            proc = subprocess.run(
                [node_bin, "--check", str(js)],
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode != 0:
                failed.append(f"{js.name}: {proc.stderr.strip()}")
        checks.append(
            ValidationCheck(
                name="node --check",
                passed=not failed,
                detail=f"Checked {len(js_files)} JS files" if not failed else "; ".join(failed),
            )
        )
    elif js_files:
        checks.append(
            ValidationCheck(name="node --check", passed=True, detail="Skipped (node not found on PATH)")
        )

    # 4. Smoke test on ppsh-hook-bridge.js if present alongside guard-bash.js
    bridge = output_dir / "scripts" / "ppsh-hook-bridge.js"
    guard_bash = output_dir / "scripts" / "guard-bash.js"
    if bridge.is_file() and guard_bash.is_file() and node_bin:
        payload = json.dumps(
            {
                "toolCall": {
                    "name": "run_command",
                    "args": {"CommandLine": "git status"},
                }
            }
        )
        proc = subprocess.run(
            [node_bin, str(bridge), "PreToolUse", "scripts/guard-bash.js"],
            input=payload,
            capture_output=True,
            text=True,
            cwd=str(output_dir),
            check=False,
        )
        ok = proc.returncode == 0
        checks.append(
            ValidationCheck(
                name="smoke:PreToolUse(guard-bash)",
                passed=ok,
                detail="Exited 0 on safe Antigravity camelCase payload" if ok else f"Exit {proc.returncode}: {proc.stderr.strip()}",
            )
        )

    return checks
