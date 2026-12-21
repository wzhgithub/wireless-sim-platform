"""Where a host keeps its authoritative store unless told otherwise.

The store is one directory — the SQLite authority plus its content-addressed objects (see
``wsim.store``). A command that is not given a store root uses ``$WSIM_STORE_ROOT``, or a
``wsim-store`` directory under the working directory. The gateway and the local ``wsim`` commands
share that rule, so ``wsim gateway serve`` followed by a local ``wsim run`` addresses the same
authority.
"""

from __future__ import annotations

import os
from pathlib import Path

__all__ = ["DEFAULT_STORE_ROOT_NAME", "STORE_ROOT_ENV", "default_store_root"]

#: Environment variable naming the store root of this host.
STORE_ROOT_ENV = "WSIM_STORE_ROOT"
#: Directory used when neither a command nor the environment names a store root.
DEFAULT_STORE_ROOT_NAME = "wsim-store"


def default_store_root() -> Path:
    """The store root of this host: ``$WSIM_STORE_ROOT``, else ``./wsim-store``."""
    configured = os.environ.get(STORE_ROOT_ENV)
    if configured:
        return Path(configured).expanduser()
    return Path.cwd() / DEFAULT_STORE_ROOT_NAME
