# dusty: notes for coding agents

## Run things

```sh
uv sync                                   # once; creates .venv
.venv/bin/python -m pytest -q             # all tests
make test-unit                            # no containers, no hardware
make test-integration                     # needs podman + local docker.io/library/eclipse-mosquitto:2
make privacy                              # must pass before any commit or push
make hooks                                # pre-push privacy scan for this clone
.venv/bin/dusty --help
```

Integration tests skip when podman or the broker image is missing; set
`DUSTY_REQUIRE_INTEGRATION=1` to make that an error. Hardware tests (`-m hil`) run only
with `DUSTY_HIL_PORT` set. Tests never pull images and never open serial ports.

## Layout

```
src/dusty/        cli.py + commands/ (one module per command), wire.py, topics.py,
                  airtime.py, bus.py, config.py, radio/, station/, sim/, testing/
contracts/        wire contracts, schemas, reference ACL, golden vectors (shipped in the wheel)
examples/         station.example.toml, demo.fake.json, secrets.env.example
tests/            unit/, integration/, station/, sim/, e2e/, catalog/, hil/, helpers/
tools/            privacy_check.py (stdlib only), privacy_allow.txt
hooks/            pre-push
docs/design/      interfaces.md: the frozen interfaces; read it before changing code
```

## Rules

- **Interfaces** in `docs/design/interfaces.md` are frozen. Extend them only
  compatibly, and keep that document in step with the code.
- **Contracts**: change `contracts/` only with a `VERSION` bump. Regenerate vectors with
  `make vectors`, never by hand.
- **Privacy**: nothing identifying goes in this repo. That means real node or person
  names, keys, MAC addresses, USB serials, host names, network addresses, home
  locations, or machine paths. Use `alpha`/`bravo`, `BaseStation`, `Repeater1`,
  `/dev/serial/by-id/usb-EXAMPLE-if00` and `hub.example.org`. Run
  `python3 tools/privacy_check.py .` before you finish. It also reads a private
  denylist from `~/.config/dusty/denylist.txt` when one exists; never print or copy
  that file.
- **Network**: servers bind `127.0.0.1`. Test ports come from 18000-18999, and test
  containers are named `dusty-test-*` and removed afterwards.
- **Docs**: name agent docs `AGENTS.md`, not `CLAUDE.md`.
