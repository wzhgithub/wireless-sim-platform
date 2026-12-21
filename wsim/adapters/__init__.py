"""Data asset ingestion (seam S3).

Reference ``DataAdapterPlugin`` implementations and the ``ingest_asset`` entry point.
"""

from wsim.adapters.interference_psd import InterferencePsdAdapter
from wsim.adapters.link_trace import LinkLossOrSnrAdapter
from wsim.adapters.trajectory import TrajectoryAttitudeAdapter

__all__ = [
    "InterferencePsdAdapter",
    "LinkLossOrSnrAdapter",
    "TrajectoryAttitudeAdapter",
]
