# Board catalog, firmware lock, flashing and radio setup (owner: T5). Included by the Makefile.

.PHONY: catalog-lock catalog-check test-catalog test-hil

catalog-lock:               ## regenerate catalog/meshcore.lock.toml from the MeshCore GitHub releases (downloads)
	$(PY) tools/update_catalog.py

catalog-check:              ## offline check that boards.toml and the lock agree
	$(PY) tools/update_catalog.py --check

test-catalog:               ## catalog, flash, port-safety, radio config, doctor and setup tests
	$(PY) -m pytest -q tests/catalog tests/radiosetup

test-hil:                   ## hardware tests; needs DUSTY_HIL_PORT (a spare companion, never a live one)
	@test -n "$(DUSTY_HIL_PORT)" || { echo "set DUSTY_HIL_PORT=/dev/serial/by-id/..."; exit 2; }
	$(PY) -m pytest -q -m hil tests/hil
