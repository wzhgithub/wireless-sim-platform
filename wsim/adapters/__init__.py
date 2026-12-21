"""Data asset ingestion (seam S3).

Reference ``DataAdapterPlugin`` implementations and the ``ingest_asset`` entry point.
"""

from wsim.adapters.trajectory import TrajectoryAttitudeAdapter

__all__ = ["TrajectoryAttitudeAdapter"]
