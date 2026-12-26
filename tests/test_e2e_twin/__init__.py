"""End-to-end tests of the Digital Twin (seam S4, and the seam of the real browser).

Nothing here is doubled: each test opens a real store, a real gateway over it — the reference
engine and the official plugins, as a deployment runs them — and drives it the way the Web
Console does. ``test_twin_e2e_flows.py`` walks the flows a person makes through the twin;
``benchmark.py`` measures the two scenes the platform ships at scale, and
``test_scale_benchmarks.py`` holds what those measurements must satisfy.
"""
