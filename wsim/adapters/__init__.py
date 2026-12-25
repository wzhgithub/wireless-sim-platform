"""Data asset ingestion (seam S3).

Reference ``DataAdapterPlugin`` implementations for the ``DataAssetKind`` values and the
``ingest_asset`` entry point that turns a raw export into a registered asset. An archived curve
(``ARCHIVE_CURVE``, the Digital Twin of ADR-0013) is ingested by :class:`ArchiveCurveAdapter`,
which :func:`adapter_for` gives for its kind.
"""

from wsim.adapters.archive_curve import ArchiveCurveAdapter
from wsim.adapters.ingest import ADAPTERS_BY_KIND, adapter_for, ingest_asset
from wsim.adapters.interference_psd import InterferencePsdAdapter
from wsim.adapters.link_trace import LinkLossOrSnrAdapter
from wsim.adapters.per_bler import PerBlerTableAdapter
from wsim.adapters.trajectory import TrajectoryAttitudeAdapter

__all__ = [
    "ADAPTERS_BY_KIND",
    "ArchiveCurveAdapter",
    "InterferencePsdAdapter",
    "LinkLossOrSnrAdapter",
    "PerBlerTableAdapter",
    "TrajectoryAttitudeAdapter",
    "adapter_for",
    "ingest_asset",
]
