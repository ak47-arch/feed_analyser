"""US4 contract: cards render subject chips only.

The chip renderer is client-side JS (``extension/label-chips.js``), so this
test runs its node contract test — a record carrying disallowed ids must render
no chips. Skips when node is unavailable (the browser manual pass covers that
case).
"""

import shutil
import subprocess
from pathlib import Path

import pytest

EXTENSION_DIR = Path(__file__).resolve().parents[2] / "extension"
NODE_TEST = EXTENSION_DIR / "test" / "label-chips.test.mjs"


def test_renderer_whitelist_rejects_disallowed_ids():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not available")
    result = subprocess.run(
        [node, str(NODE_TEST)], capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "OK" in result.stdout
