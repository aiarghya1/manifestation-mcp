#!/usr/bin/env python
"""Bulletproof local launcher for the Manifestation MCP server.

Recommended for local use via `uv run python run_server.py`. It puts `src/` on
the path explicitly, so it works regardless of how the project happens to be
installed into the environment (uv's editable install and the `_virtualenv.pth`
hook can otherwise race and drop the editable path). For a proper install
(`uvx manifestation-mcp` / `pipx install`), use the `manifestation-mcp` console
script instead.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "src"))

from manifestation_mcp.server import main  # noqa: E402

if __name__ == "__main__":
    main()
