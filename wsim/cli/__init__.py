"""The ``wsim`` command line interface (the CLI half of Seam S5): ``wsim.cli.main:app``.

``app`` is the Typer application the ``wsim`` console script runs. Its commands are thin: they read
what the user wrote, call the platform — :mod:`wsim.scheduler` on this host, or a Remote Job Gateway
through :mod:`wsim.gateway` — and print what came back, as a summary or as JSON with ``--json``.
"""

from wsim.cli.main import app

__all__ = ["app"]
