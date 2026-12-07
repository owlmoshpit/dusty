# dusty core. Owner: T1. Other tasks add targets in mk/<task>.mk (included at the end).
PY ?= .venv/bin/python

.PHONY: help test test-unit test-integration privacy hooks vectors

help:
	@echo "make test              all tests (integration ones need podman + eclipse-mosquitto:2)"
	@echo "make test-unit         everything except integration and hardware tests"
	@echo "make test-integration  podman mosquitto tests only"
	@echo "make privacy           scan the working tree for identifying information"
	@echo "make hooks             use hooks/ (pre-push privacy scan) in this clone"
	@echo "make vectors           regenerate contracts/vectors from the contract formulas"

test:
	$(PY) -m pytest -q

test-unit:
	$(PY) -m pytest -q -m "not integration and not hil"

test-integration:
	$(PY) -m pytest -q -m integration

privacy:
	python3 tools/privacy_check.py .

hooks:
	git config core.hooksPath hooks
	@echo "pre-push privacy scan enabled"

vectors:
	python3 contracts/vectors/generate.py

-include mk/*.mk
