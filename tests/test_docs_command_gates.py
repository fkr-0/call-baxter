from __future__ import annotations

import subprocess
from pathlib import Path


def test_documented_command_gates_are_verified() -> None:
    root = Path(__file__).resolve().parents[1]

    result = subprocess.run(
        ['bash', str(root / 'scripts' / 'verify-docs-commands.sh')],
        cwd=root,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )

    assert result.returncode == 0, result.stdout + result.stderr
