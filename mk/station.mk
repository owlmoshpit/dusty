# Base station, relay join and watch (owner: T2). Included by the Makefile.

.PHONY: test-station test-station-integration

test-station:               ## station unit tests (core, limits, store, MeshCore adapter, CLI)
	$(PY) -m pytest -q tests/station -m "not integration"

test-station-integration:   ## station against a real podman mosquitto with the reference ACL
	$(PY) -m pytest -q tests/station -m integration
