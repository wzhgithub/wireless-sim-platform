"""Seam S3 and Seam S4 of the Digital Twin: the L4 twin services and the gateway routes over them.

Everything here drives the platform through its public seams — ``TwinReplayService``,
``AlgorithmRegistry``, ``CoverageService`` and their peers (S3), and ``create_gateway_app`` over a
real ``SqliteArtifactStore`` with the reference engine (S4) — against real runs the engine made.
"""
