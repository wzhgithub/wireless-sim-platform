"""Data asset ingestion (seam S3).

Reference ``DataAdapterPlugin`` implementations for the four ``DataAssetKind`` values and
the ``ingest_asset`` entry point that turns a raw export into a registered asset.
"""

from wsim.adapters.ingest import ingest_asset
from wsim.adapters.interference_psd import InterferencePsdAdapter
from wsim.adapters.link_trace import LinkLossOrSnrAdapter
from wsim.adapters.per_bler import PerBlerTableAdapter
from wsim.adapters.trajectory import TrajectoryAttitudeAdapter

__all__ = [
    "InterferencePsdAdapter",
    "LinkLossOrSnrAdapter",
    "PerBlerTableAdapter",
    "TrajectoryAttitudeAdapter",
    "ingest_asset",
]
