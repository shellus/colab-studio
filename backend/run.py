from __future__ import annotations

import os
import uvicorn

from .config import load_config


def main() -> None:
    cfg = load_config()
    reload_flag = os.environ.get("COLAB_STUDIO_RELOAD") or os.environ.get("IMGEN_RELOAD") or ""
    reload_mode = reload_flag.lower() in ("1", "true", "yes")
    uvicorn.run(
        "backend.main:get_app",
        factory=True,
        host=cfg.server.host,
        port=cfg.server.port,
        reload=reload_mode,
        proxy_headers=True,
        forwarded_allow_ips="*",
    )


if __name__ == "__main__":
    main()
