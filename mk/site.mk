# Site, guide and installer (owner: T6). Included by the Makefile.

SITE_PORT ?= 18082

.PHONY: site-build site-check site-serve site-clean test-site test-install

site-build:              ## build the static site into site/dist/
	$(PY) site/build.py

site-check: site-build   ## build, then check every internal link and anchor
	python3 site/check.py site/dist

site-serve: site-build   ## preview on http://127.0.0.1:$(SITE_PORT)/ (loopback only)
	@echo "Serving site/dist on http://127.0.0.1:$(SITE_PORT)/ (Ctrl-C to stop)"
	$(PY) -m http.server $(SITE_PORT) --bind 127.0.0.1 --directory site/dist

site-clean:
	rm -rf site/dist

test-site:               ## site build, link check, guide and add commands
	$(PY) -m pytest -q tests/site

test-install:            ## installer tests, including the slow podman install test
	$(PY) -m pytest -q tests/install
