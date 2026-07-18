#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PDF_PATH="${ROOT}/site/assets/call-baxter-documentation.pdf"

cd "${ROOT}"
rm -rf site

# Keep source/link validation strict, but render the PDF in a second pass.
# mkdocs-to-pdf treats all WeasyPrint CSS and resource diagnostics as fatal
# whenever MkDocs strict mode is active, including benign Material-theme rules.
uv run --project tools/docs --locked mkdocs build --strict "$@"
ENABLE_PDF_EXPORT=1 uv run --project tools/docs --locked mkdocs build "$@"

python - "${PDF_PATH}" <<'PY'
from __future__ import annotations

import sys
from pathlib import Path


path = Path(sys.argv[1])
if not path.is_file():
    raise SystemExit(f"PDF build did not create {path}")

payload = path.read_bytes()
if len(payload) < 10_000:
    raise SystemExit(f"PDF artifact is unexpectedly small: {len(payload)} bytes")
if not payload.startswith(b"%PDF-"):
    raise SystemExit("PDF artifact has no PDF header")
if b"%%EOF" not in payload[-4096:]:
    raise SystemExit("PDF artifact has no EOF marker")

print(f"PDF artifact: {path.relative_to(path.parents[2])} ({len(payload)} bytes)")
PY
