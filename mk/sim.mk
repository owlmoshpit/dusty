# Simulator and public end-to-end tests (owner: T4). Included by the Makefile.

.PHONY: sim-demo test-sim test-sim-integration

sim-demo:                   ## two simulated meshes and a scripted conversation (no hardware)
	.venv/bin/dusty sim demo

test-sim:                   ## SimWorld cases (PLAN §5.3), air/radio, determinism, demo, sim up with an in-memory broker
	$(PY) -m pytest -q tests/sim -m "not integration"

test-sim-integration:       ## `dusty sim up/say/down` as processes against podman mosquitto
	$(PY) -m pytest -q tests/sim -m integration
