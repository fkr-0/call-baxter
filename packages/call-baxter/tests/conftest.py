from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TG_SRC = ROOT / 'tg-agent-cli' / 'src'
if TG_SRC.exists():
    sys.path.insert(0, str(TG_SRC))
