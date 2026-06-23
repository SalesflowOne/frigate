#!/usr/bin/env python3
"""Start the White Wolf Kennel Intelligence Dashboard (localhost only)."""

from __future__ import annotations

import uvicorn

if __name__ == "__main__":
    uvicorn.run(
        "kennel.api:app",
        host="127.0.0.1",
        port=8787,
        reload=False,
    )
