"""Trace scenes through the adapter with the Sionna RT installed on this host.

Started in a process of its own by ``test_sionna_rt_installed.py``. Importing Sionna RT brings up
a GPU framework and sets the back end of Mitsuba for the whole process, which would stay set for
every other test; here it ends with the process.

    python installed_sionna_rt_trace.py <jobs.json> <out_root> [--variant <mitsuba variant>]

``jobs.json`` is a list of ``[name, parameters]``: the parameters of the Sionna RT materializer.
Each trace is written to ``<out_root>/<name>/``. Without ``--variant`` Sionna RT picks the back
end itself, as it does in the gateway: CUDA where there is an NVIDIA GPU, then Metal, then LLVM.
With it, that back end is set before Sionna RT is imported.

One JSON line is written to standard output: the back end Mitsuba ran on and the release of
Sionna RT. The exit status is 3 when Sionna RT is not installed on this host or cannot start on
it, and 1 when the adapter failed.
"""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path
from typing import Any


def main(argv: list[str]) -> int:
    variant = ""
    if "--variant" in argv:
        at = argv.index("--variant")
        variant = argv[at + 1]
        del argv[at : at + 2]
    jobs_path, out_root = Path(argv[0]), Path(argv[1])
    try:
        mitsuba = importlib.import_module("mitsuba")
        if variant:
            mitsuba.set_variant(variant)
        sionna_rt = importlib.import_module("sionna.rt")
    except Exception as error:  # whatever the host lacks is reported, and is not the adapter's
        print(
            f"Sionna RT cannot start on this host: {type(error).__name__}: {error}", file=sys.stderr
        )
        return 3

    import numpy as np

    from plugins_examples.sionna_rt_adapter import SionnaRtMaterializer
    from wsim.store.rng import SeededRng

    # A trace draws no unseeded random number: if one is drawn, this is where it fails.
    def unseeded(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("numpy's unseeded generator was used while tracing")

    for name in ("seed", "rand", "randint", "random", "random_sample", "choice", "shuffle"):
        setattr(np.random, name, unseeded)

    jobs: list[tuple[str, dict[str, Any]]] = json.loads(jobs_path.read_text(encoding="utf-8"))
    for name, parameters in jobs:
        out_dir = out_root / name
        out_dir.mkdir(parents=True, exist_ok=True)
        SionnaRtMaterializer().materialize(parameters, {}, SeededRng(0, name), out_dir)
    print(
        json.dumps(
            {
                "variant": mitsuba.variant(),
                "sionna_rt": sionna_rt.__version__,
                "traced": len(jobs),
            }
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
