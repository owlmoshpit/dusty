# dusty interfaces (frozen by T1, 2026-12-07)

This is the contract every task builds against. It covers the package layout, the CLI
and plugin mechanism, configuration and secrets, topics, payloads, the bus, the radio
interface, airtime, test helpers and the privacy tooling. Read it together with
`PLAN.md`. The wire rules are also in `contracts/relay/topics.md`, and the golden
vectors in `contracts/vectors/` are the final word on byte-level behaviour.

**Frozen** means: do not change a name, signature, field, default or behaviour listed
here. Additions that do not break callers (a new optional argument, a new helper) are
fine inside the module you own. If something here is wrong or missing for your task,
stop and report it; do not work around it.

Contents: [1 Layout and ownership](#1-layout-and-ownership) ·
[2 Tests](#2-tests) · [3 CLI and plugins](#3-cli-and-plugins) ·
[4 Paths, config, secrets, join token](#4-paths-config-secrets-join-token) ·
[5 Topics](#5-topics) · [6 Payloads and on-air text](#6-payloads-and-on-air-text) ·
[7 Airtime](#7-airtime) · [8 Bus](#8-bus) · [9 Radio](#9-radio) ·
[10 Contracts directory](#10-contracts-directory) ·
[11 How the station uses these (informative)](#11-how-the-station-uses-these-informative) ·
[12 Relay server (private)](#12-relay-server-private) ·
[13 Simulator notes](#13-simulator-notes) · [14 Verified facts](#14-verified-facts) ·
[15 Privacy tooling](#15-privacy-tooling) · [16 Open questions](#16-open-questions)

---

## 1. Layout and ownership

```
pyproject.toml uv.lock Makefile LICENSE      T1   (hatchling, src layout, Python >= 3.11, MIT)
contracts/                                    T1   wire contracts, shipped in the wheel
src/dusty/__init__.py                         T1   __version__, contracts_dir()
src/dusty/cli.py, plugins.py                  T1   argparse entry point, plugin loader
src/dusty/commands/__init__.py                T1   stub(), group()
src/dusty/commands/{station,relay,watch}.py   T2
src/dusty/commands/sim.py                     T4
src/dusty/commands/{setup,doctor,boards,radio}.py  T5
src/dusty/commands/{guide,add}.py             T6
src/dusty/wire.py topics.py airtime.py bus.py config.py   T1 (frozen)
src/dusty/radio/base.py, radio/fake.py        T1 (frozen); the rest of radio/ is T2
src/dusty/station/                            T2
src/dusty/sim/                                T4
src/dusty/catalog/, radiosetup/               T5
src/dusty/testing/                            T1   test helpers importable by other repos
examples/                                     T1   station.example.toml, demo.fake.json, secrets.env.example
tests/conftest.py, tests/helpers/             T1
tests/unit/, tests/integration/, tests/test_privacy.py   T1
tests/station/                                T2
tests/sim/, tests/e2e/                        T4
tests/catalog/, tests/hil/                    T5
tools/privacy_check.py, privacy_allow.txt, hooks/, .github/   T1 (T8)
mk/<task>.mk                                  each task's own make targets
docs/design/interfaces.md                     T1 (this file)
```

The relay **server** is not in this repo. It lives in the private `dusty-relay` repo and
adds `dusty relayd` through the plugin mechanism (section 3). Everything a client needs
(wire, topics, bus, contracts, station-side `dusty relay`) is public and MIT licensed.

Rules: only T1 changes `pyproject.toml`, `uv.lock`, `cli.py`, `tests/conftest.py`,
`tests/helpers/` and `Makefile`. Never run `uv sync`, `uv add` or `uv lock` here; ask T1
for a dependency.

## 2. Tests

```sh
.venv/bin/python -m pytest -q                         # everything
.venv/bin/python -m pytest -q -m "not integration and not hil"
make test | test-unit | test-integration | privacy
```

- pytest runs with `--import-mode=importlib` and `pythonpath = ["tests"]`, so test
  files may share basenames across directories and `from helpers.broker import ...`
  works anywhere. Do not add `__init__.py` to test directories.
- **Markers** (registered in `pyproject.toml`):
  - `integration`: needs podman and the local `docker.io/library/eclipse-mosquitto:2`
    image. It is auto-skipped when either is missing. With `DUSTY_REQUIRE_INTEGRATION=1`
    (CI), a missing one is an error instead.
  - `hil`: needs a radio; auto-skipped unless `DUSTY_HIL_PORT` is set.
  - `slow`: takes more than a few seconds.
- **Isolation.** `pytest_configure` (in `tests/conftest.py`) runs before any fixture of
  any scope and before import-time code. It points `DUSTY_CONFIG_DIR`,
  `DUSTY_STATE_DIR` and `DUSTY_CACHE_DIR` at a throwaway session directory, sets
  `DUSTY_NO_PLUGINS=1`, and removes `DUSTY_RELAY_SECRET` / `DUSTY_VIEWER_PASSWORD`.
  Then **`isolated_dirs`** (autouse, function scope) gives each test its own three
  directories under `tmp_path` and returns the config dir. No test, fixture or module
  can touch the real `~/.config/dusty`.
- **`mosquitto`** (module-scoped factory, `tests/helpers/broker.py`): each call starts a
  fresh broker, and all of them are removed after the module. Keyword arguments are
  those of `start_broker` below.

  ```python
  @pytest.mark.integration
  def test_x(mosquitto):
      b = mosquitto(users={"alpha": "pw-a", "viewer": "pw-v"},
                    acl=dusty.contracts_dir() / "relay" / "acl")
      bus = MqttBus(b.host, b.tcp_port, client_id="alpha", username="alpha", password="pw-a")
      ws = MqttBus(b.host, b.ws_port, client_id="v", username="viewer", password="pw-v",
                   transport="websockets")
  ```

### `dusty.testing` (importable from an installed `dusty`, no pytest import)

```python
from dusty.testing import start_broker, running_broker, Broker, BrokerUnavailable, why_unavailable

start_broker(workdir: Path, *, users: Mapping[str, str] | None = None,
             acl: str | Path | None = None, conf: str | Path | None = None,
             passwd: str | Path | None = None, websockets: bool = True,
             image: str = IMAGE, timeout: float = 20.0) -> Broker
running_broker(workdir, **same) -> context manager yielding Broker
why_unavailable() -> str | None        # "podman not found" / "image ... not present"
```

- `users`: name to password. The passwd file is made with `mosquitto_passwd` inside
  the container. The default is `{"test": "test-pw"}`.
- `acl`: text or a path. The default is a permissive ACL (every listed user may read
  and write `#`).
- `conf`: text or a path. The default is `DEFAULT_CONF`: no anonymous access,
  `/mosquitto/config/{passwd,acl}`, no persistence, `message_size_limit 1024`,
  `listener 1883` (with `max_connections 50`), plus `listener 9001` /
  `protocol websockets`. A conf you supply must keep those paths and listeners.
  In mosquitto 2.1, per-listener options must come after their `listener` line.
- `passwd`: a ready-made passwd file instead of `users`.
- `Broker` fields: `host` (always `127.0.0.1`), `tcp_port`, `ws_port` (None without
  WebSocket), `name` (`dusty-test-<hex>`), `config_dir`, `users`. Methods: `logs()`,
  `restart()` (same ports, clients see a drop), `pause()`/`unpause()`, `stop()`.
- Ports come from 18000-18999 on 127.0.0.1. It never pulls the image (CI pulls first).
- `DUSTY_CONTAINER_ENGINE` selects another engine binary (default `podman`).

## 3. CLI and plugins

`dusty = "dusty.cli:main"`. `main(argv=None) -> int`. The global options are `--version`
(prints `dusty 0.1.0`) and `-v/--verbose` (DEBUG logging). With no command it prints
help and exits 0.

Built-in commands, in `--help` order (`cli.COMMANDS`):
`setup, doctor, boards, guide, radio, station, relay, watch, sim, add`. Each one is
`dusty.commands.<name>`, which exposes:

```python
def register(subparsers) -> None:
    p = subparsers.add_parser("name", help="one line shown in `dusty --help`")
    p.add_argument(...)
    p.set_defaults(func=run)            # run(args: argparse.Namespace) -> int | None

# commands with sub-commands:
from dusty.commands import group
sub = group(subparsers, "radio", "help line")   # `dusty radio` alone prints its help
q = sub.add_parser("flash", help=...); q.set_defaults(func=run_flash)
```

- `register` must be cheap. It may not touch the network or hardware, and it may not
  import `meshcore`, `paho` or other heavy modules: import them inside `run` (a test
  enforces this). `run` returns the exit code (None means 0). Async work calls
  `asyncio.run` inside `run`.
- Stubs use `dusty.commands.stub("radio flash")`. It prints
  `dusty radio flash: not implemented yet` to stderr and returns 2.
  `tests/unit/test_cli.py` skips a stub test once the command is implemented.
- The arguments in the stubs follow PLAN §2.2, plus `dusty sim say NETWORK TEXT` from
  Phase 1b. Owners may change their own command's arguments; keep PLAN §2.2's
  spelling for anything the guide documents.

**Plugins**: entry-point group `dusty.plugins`. The value is a module with
`register(subparsers)`, or that callable itself:

```toml
[project.entry-points."dusty.plugins"]
cam = "dusty_cam.plugin"          # adds `dusty cam ...`
relayd = "dusty_relay.cli"        # the private relay server: `dusty relayd ...`
```

A plugin that raises while loading prints one line,
`dusty: plugin 'x' (...) failed to load: <error>`, and every other command keeps
working. `DUSTY_NO_PLUGINS=1` skips plugins. `dusty.plugins.load_plugins(subparsers,
eps=None, warn=print_to_stderr) -> list[PluginStatus(name, value, ok, error)]`.

## 4. Paths, config, secrets, join token

`dusty.config`. Every path honours an override variable, so tests and other tools
never touch real user directories.

| Function | Default | Override |
|---|---|---|
| `config_dir()` | `$XDG_CONFIG_HOME/dusty` or `~/.config/dusty` | `DUSTY_CONFIG_DIR` |
| `station_config_path()` | `config_dir()/station.toml` | |
| `secrets_path()` | `config_dir()/secrets.env` | |
| `state_dir()` | `$XDG_STATE_HOME/dusty` or `~/.local/state/dusty` | `DUSTY_STATE_DIR` |
| `cache_dir()` | `$XDG_CACHE_HOME/dusty` or `~/.cache/dusty` (firmware goes in `cache_dir()/firmware`) | `DUSTY_CACHE_DIR` |

### station.toml

Annotated example: `examples/station.example.toml`. All dataclasses are frozen.

```python
load(path=None) -> StationConfig          # default station_config_path(); raises ConfigError
loads(text, base_dir=None) -> StationConfig
from_dict(d, base_dir=None, source=None) -> StationConfig
to_toml(cfg) -> str                       # loads(to_toml(cfg)) == cfg (source aside); for init/join
```

| Section / key | Type | Default | Notes |
|---|---|---|---|
| `network` | str | required | `^[a-z0-9_-]{1,32}$`, not `relay`/`viewer`; public pseudonym |
| `[station] db` | str | `""` | `""` means `state_dir()/station-<network>.db` (`cfg.db_path`) |
| `[radio] serial_port` | str | `""` | `/dev/serial/by-id/...` |
| `[radio] baudrate` | int | 115200 | |
| `[radio] fake` | str | `""` | FakeRadio script; resolved relative to the config file |
| `[relay] host` | str | `""` | `""` means no relay (`cfg.relay_enabled` is False); host or IPv4 only |
| `[relay] port` | int | 443 | |
| `[relay] transport` | str | `"websockets"` | or `"tcp"` |
| `[relay] tls` | bool | true | |
| `[relay] path` | str | `"/mqtt"` | WebSocket path (added by T1) |
| `[relay] ca_file` | str | `""` | self-signed relays only (added by T1) |
| `[relay] transmit` | bool | true | false means receive-only: downlinks are never transmitted |
| `[[bridge]] name` | str | required | relay-side bridge name, topic level |
| `[[bridge]] channel` | str | required | local channel name, 1-32 chars |
| `[[bridge]] allow_public` | bool | false | required to bridge `Public` (case-insensitive, `#` ignored) |
| `[[view]] channel` | str | required | published view-only; `Public` is allowed here |
| `[[sensor]] name` | str | required | node's advertised name |
| `[[sensor]] every_minutes` | float | 30 | at least 5 |
| `[[sensor]] password_env` | str | `""` | secrets key holding the node's login |
| `[limits] tx_per_hour` | int | 12 | per bridge, token bucket refill |
| `[limits] tx_burst` | int | 4 | |
| `[limits] tx_min_interval_s` | float | 5 | |
| `[limits] airtime_pct` | float | 1.0 | percent of each rolling hour |
| `[limits] queue_max` | int | 10 | oldest dropped |
| `[limits] max_age_s` | float | 120 | drop a downlink whose `heard_at` is older |
| `[limits] tx_delay_s` / `tx_jitter_s` | float | 2 / 1 | wait before transmitting (overlap check): `tx_delay_s` plus a deterministic slot within `tx_jitter_s` (station.md §3) |
| `[limits] heard_dedup_size` | int | 1000 | LRU of heard ids |
| `[limits] own_tx_memory` / `own_tx_ttl_s` | int / float | 200 / 600 | own-transmission guard |
| `[limits] downlink_dedup_s` | float | 3600 | transmitted ids kept in SQLite |
| `[limits] overlap_window_s` | float | 600 | drop a downlink whose `ckey` was heard on air within this |
| `[limits] max_on_air_bytes` | int | 130 | 40-130 |

Validation (all raise `ConfigError` naming the key):
- unknown keys at any level, wrong types (`bool` is not an `int`), and bad names;
- any key matching `password|secret|token|passwd|psk` that does not end in `_env`
  ("secrets never go in station.toml");
- a duplicate bridge name, and the same channel in two bridges or in a bridge and a
  view (compared case-insensitively, ignoring `#`);
- a `Public` bridge without `allow_public` (PLAN §5.3 case 16);
- `every_minutes < 5`, limits out of range, and `tx_per_hour = 0` (use `transmit = false`).

Helpers: `cfg.bridge_for_channel(name)`, `cfg.bridge_named(name)` and
`cfg.view_for_channel(name)` match channels case-insensitively and ignore a leading `#`.

### Secrets

Never in TOML. `get_secret(name, path=None) -> str` checks the environment first, then
`secrets.env`, and returns `""` if neither has it. `write_secret(name, value)` creates
or updates the file with mode 0600. `delete_secret(name) -> bool`,
`read_secrets_file() -> dict`, `secrets_file_is_private() -> bool`. Names:

| Name | Holds |
|---|---|
| `DUSTY_RELAY_SECRET` (`SECRET_RELAY`) | the station's broker password; username = network name |
| `DUSTY_VIEWER_PASSWORD` (`SECRET_VIEWER`) | the read-only `viewer` login (`VIEWER_USERNAME`) for `dusty watch` |
| `[[sensor]] password_env` value | a sensor node's login |

### Join token

`dusty1:<host>[:<port>]:<network>:<secret>`. `parse_join_token(s) -> JoinToken(host,
network, secret, port: int | None)`, and `str(token)` gives the string back.
- `host`: `[A-Za-z0-9.-]`, no scheme, no IPv6.
- `secret`: `[A-Za-z0-9_-]{16,128}`. Relay operators use `secrets.token_urlsafe(32)`.
- No port means the hosted relay: 443, WebSocket, TLS, path `/mqtt`. With a port, the
  same defaults apply unless `dusty relay join --transport tcp --no-tls` overrides them
  (local stacks).
- Errors never echo the secret.

`dusty relay join` (T2) writes `[relay] host/port` to station.toml with `to_toml` and
the secret with `write_secret(SECRET_RELAY, ...)`.

## 5. Topics

`dusty.topics`. Root `dusty/v1`. Names match `NAME_RE = ^[a-z0-9_-]{1,32}$`.
`RESERVED_NETWORK_NAMES = {"relay", "viewer"}` (they are broker logins).

```python
check_network_name(name) -> name     # TopicError if bad or reserved
check_bridge_name(name) -> name      # bad -> TopicError (reserved words are fine for bridges)
slug(text) -> str                    # '#Garden Pi/2' -> 'garden-pi-2'; max 48; 'unnamed' if empty
status(net)                -> "dusty/v1/status/<net>"
up_bridge(net, bridge)     -> "dusty/v1/up/<net>/bridge/<bridge>"
up_chan(net, channel_name) -> "dusty/v1/up/<net>/chan/<slug>"
up_sensor(net, node_name)  -> "dusty/v1/up/<net>/sensor/<slug>"
down_bridge(net, bridge)   -> "dusty/v1/down/<net>/bridge/<bridge>"
notice(net)                -> "dusty/v1/notice/<net>"
station_subscriptions(net) -> ["dusty/v1/down/<net>/bridge/+", "dusty/v1/notice/<net>"]
station_may_publish(net, topic) -> bool      # mirrors the ACL
parse(topic) -> Topic(kind, network, name)   # TopicError outside the layout or for reserved nets
#   kind in STATUS, UP_BRIDGE, UP_CHAN, UP_SENSOR, DOWN_BRIDGE, NOTICE ("status", "up_bridge", ...)
matches(pattern, topic) -> bool      # MQTT 3.1.1: '+' one level, '#' incl. parent, '$' topics excluded
is_valid_filter(pattern), is_valid_topic(topic)
ALL = "dusty/v1/#", ALL_STATUS = "dusty/v1/status/+", ALL_UP = "dusty/v1/up/#",
ALL_UP_BRIDGE = "dusty/v1/up/+/bridge/+"
```

Example: `parse("dusty/v1/down/bravo/bridge/friends") == Topic("down_bridge", "bravo", "friends")`.

## 6. Payloads and on-air text

`dusty.wire`. Every payload is a UTF-8 JSON object of at most 1024 bytes
(`MAX_PAYLOAD_BYTES`) with `"v": 1`. Receivers ignore unknown keys. Every error is
`WireError` (a `ValueError`; `EnvelopeError` is the same class).

### Envelope (bridge topics, both directions)

```python
@dataclass(frozen=True)
class Envelope:
    v: int          # 1
    id: str         # 16 lowercase hex
    ckey: str       # 16 lowercase hex
    origin: str     # network that heard it; unchanged on downlinks
    bridge: str     # relay-side bridge name
    sender: str     # "" allowed; <= 32 chars, no control chars
    text: str       # 1-400 UTF-8 bytes, no NUL
    sent_at: int    # sender clock, unix s, 0 if unset (kept raw)
    heard_at: int   # origin station clock, unix s, >= 1
    hops: int       # 0-255, 0 if unknown

Envelope.create(origin, bridge, sender, text, sent_at, heard_at, hops=0) -> Envelope  # computes ids
env.expected_id(), env.expected_ckey(), env.to_dict(), env.to_json(), env.to_bytes()
env.with_origin(net) -> Envelope           # replaces origin, keeps id (the relay's check)
to_json(env) -> str                        # compact, field order, ensure_ascii=False
from_json(data: str | bytes | dict, verify_ids=True) -> Envelope
validate(env, verify_ids=True) -> env
```

Example (golden: `contracts/vectors/relay_envelopes.json`):
```json
{"v":1,"id":"bde27a15ef51c986","ckey":"2f204fb281610fd5","origin":"bravo","bridge":"friends","sender":"Bob","text":"at the trailhead","sent_at":1765100000,"heard_at":1765100002,"hops":1}
```

### Ids

```python
effective_sent_at(sent_at, heard_at) -> int   # sent_at if > 0 else heard_at - heard_at % 30
message_id(origin, bridge, sender, sent_at, text, heard_at) -> str
content_key(sender, sent_at, text, heard_at) -> str
#   ts   = effective_sent_at(sent_at, heard_at)
#   id   = sha256(f"{origin}|{bridge}|{sender}|{ts}|{text}".encode("utf-8")).hexdigest()[:16]
#   ckey = sha256(f"{sender}|{ts}|{text}".encode("utf-8")).hexdigest()[:16]
```

The fallback is applied inside both functions, and the envelope keeps the raw
`sent_at`, so anyone can recompute the ids from the payload. The same message heard by
two networks gets the same `ckey` and different `id`s. With `sent_at == 0`, the `ckey`s
match only when both stations' `heard_at` fall in the same 30 s bucket.

### Marker, on-air format, truncation

```python
MARKER_RE = re.compile(r"^\[[a-z0-9_-]{1,32}\] ")
has_marker(text) -> bool
format_on_air(env, max_bytes=130) -> str   # "[origin] sender: text" or "[origin] text"; truncated
truncate_utf8(s, max_bytes=130) -> str     # unchanged if it fits; else cut at a code point + ".."
on_air_budget(radio_name) -> int           # min(130, 160 - len(f"{radio_name}: ".encode()))
parse_channel_text("Name: msg") -> (sender, text)   # ("", raw) when there is no valid prefix
MAX_ON_AIR_BYTES = 130
```

- The 130 bytes include the marker and the `..`. Since an origin is at most 32 ASCII
  characters, a formatted string always starts with the marker.
- Truncation cuts on a code-point boundary, not a grapheme boundary: `e` + combining
  accent can lose the accent. The vectors pin this.
- **Use `format_on_air(env, on_air_budget(radio.name))`.** MeshCore keeps the radio's own
  `Name: ` prefix plus the text to 160 bytes (§16). A base radio whose name is longer
  than 28 bytes therefore gets less than 130.
- `parse_channel_text`: the sender is the text before the first `": "` when it is 1-32
  characters without control characters (`"Base: [bravo] Bob: hi"` gives
  `("Base", "[bravo] Bob: hi")`).

### Status, Notice, ViewMessage, SensorMessage

```python
Status(state, at, radio="unknown", v=1)       # state "online"|"offline"; radio "up"|"down"|"unknown"
Status.will() -> Status("offline", 0, "unknown")
Notice(kind, at, bridge="", other="", id="", detail="", v=1)
#   kind "rate_limited"|"overlap"|"rejected"|"info"; detail <= 200 chars;
#   from_json maps an unknown kind to "info", to_json refuses one
ViewMessage(origin, channel, sender, text, sent_at, heard_at, hops=0, v=1)
SensorMessage(origin, node, readings: list[dict], heard_at, v=1)   # each reading has "type" and "value"
#   each has .to_json(), .to_bytes(), classmethod .from_json(data)
```

```json
{"state":"online","at":1765100000,"radio":"up","v":1}
{"kind":"overlap","at":1765100100,"bridge":"friends","other":"bravo","id":"","detail":"","v":1}
{"origin":"alpha","channel":"Family","sender":"Ann","text":"hi","sent_at":1765100000,"heard_at":1765100001,"hops":0,"v":1}
{"origin":"alpha","node":"GardenSensor","readings":[{"channel":1,"type":"temperature","value":21.5}],"heard_at":1765100000,"v":1}
```

Status is JSON, not the bare string `online`/`offline` that PLAN §3.2 sketched, because
§3.11 also needs `radio: down`.

## 7. Airtime

`dusty.airtime`. The formula is from the Semtech SX1276 datasheet §4.1.1.7 and AN1200.13.

```python
time_on_air(payload_len, *, sf, bw_khz, cr, preamble, explicit_header=True, crc=True,
            ldro=None) -> float   # seconds
symbol_time(sf, bw_khz) -> float   # seconds
needs_ldro(sf, bw_khz) -> bool     # symbol time > 16 ms (strictly)
group_text_packet_len(sender, text, path_len=0) -> int   # MeshCore channel packet bytes
meshcore_preamble(sf) -> int      # 32 at SF5-8, 16 at SF9-12 (MeshCore 1.19.0, §16)
```

- Units are MeshCore's own: `bw_khz=62.5`, and `cr` is the denominator 5..8 (5 means
  4/5). `sf` is 6..12.
- `preamble` is required. Use `meshcore_preamble(sf)`.
- `ldro=None` applies the 16 ms rule.
- Example: `time_on_air(group_text_packet_len("BaseStation", text), sf=7, bw_khz=62.5,
  cr=5, preamble=meshcore_preamble(7))`.
- Reference values: 51 B at SF7/BW125/CR4/5 with an 8-symbol preamble is
  102.656 ms; at SF12 it is 2465.792 ms; 100 B at SF7/BW62.5 is 348.672 ms.

## 8. Bus

`dusty.bus`. Station, viewer, simulator and the private relay talk to the broker only
through this.

```python
@dataclass(frozen=True)
class BusMessage:
    topic: str
    payload: bytes
    retain: bool = False      # True only for a retained message delivered on (re)subscribe

class Bus(Protocol):
    def set_will(self, topic, payload: bytes | str, retain=True, qos=1) -> None   # before connect()
    def connect(self, timeout: float = 10.0) -> bool
    def close(self) -> None                       # clean: the will is NOT published
    def is_connected(self) -> bool
    def publish(self, topic, payload: bytes | str, retain=False, qos=0) -> bool
    def subscribe(self, pattern: str, callback: Callable[[BusMessage], None]) -> None
    def on_connect(self, callback: Callable[[], None]) -> None   # after every (re)connect
```

Semantics shared by both implementations:
- **Clean sessions.** `publish` while disconnected returns False and drops the message.
  Nothing is queued on the broker for an absent client.
- A publish the broker's ACL refuses is dropped silently, as MQTT 3.1.1 does, and
  `publish` still returns True.
- `subscribe` may be called before `connect`, and subscriptions are restored on every
  reconnect. Retained messages come again after a reconnect (`retain=True`).
- `on_connect` callbacks run after the subscriptions are restored. Republish your
  retained status there: the broker published your will while you were away.
- **Threading.** Callbacks may run on any thread: paho's network thread for `MqttBus`,
  or the publishing thread for `InMemoryBus`. They must not block. Asyncio code hands
  off with `loop.call_soon_threadsafe(...)`, which also works from the loop's own
  thread. Exceptions in callbacks are logged and swallowed.
- Payload `str` is sent as UTF-8. Topics with wildcards are refused (`ValueError`).

### MqttBus (paho-mqtt 2.x, MQTT 3.1.1)

```python
MqttBus(host, port, *, client_id, username=None, password=None, transport="tcp",
        tls=False, ca_file=None, ws_path="/mqtt", keepalive=60, reconnect_min=1, reconnect_max=120)
bus.last_error -> str     # e.g. "Not authorized" after a refused CONNECT
bus.close(timeout=5.0)    # waits for outstanding qos>0 publishes, then disconnects
```

`connect()` returns False on timeout but keeps retrying in the background (paho). The
client id for a station is its network name (PLAN §3.8): a second connection with the
same id replaces the first.

### InMemoryBroker / InMemoryBus

```python
broker = InMemoryBroker(acl: Acl | str | Path | None = None, users: Mapping[str, str] | None = None,
                        persistent: bool = False)
bus = broker.client(client_id="", username=None, password=None) -> InMemoryBus   # implements Bus
broker.retained -> dict[str, bytes]        broker.log -> list[PublishRecord]
broker.denied -> list[PublishRecord]       broker.errors -> list[BaseException]  # from callbacks
broker.connected_clients() -> list[str]
# failure injection
broker.drop(bus)        # unclean disconnect of one client: its will fires
broker.reconnect(bus)   # as paho's auto-reconnect would; on_connect listeners run
broker.stop(); broker.start(); broker.restart()   # broker down/up: no wills; retained lost unless persistent
PublishRecord(client_id, username, topic, payload, retain, allowed)
```

- Delivery is **synchronous and FIFO**. Used from one thread (the simulator), by the
  time the outermost `publish()` returns every message it caused has been delivered,
  including messages published from inside callbacks. Those are queued, not nested.
  With several threads, the thread that is already delivering also delivers the
  other threads' messages.
- `users=None` disables authentication. `acl=None` allows everything.
- Session takeover: connecting a second client with the same `client_id` drops the
  first one, and its will fires.
- Extra in-process participants (for example T4's demo forwarder) are just more
  clients: `broker.client("forwarder", "relay", ...)`.

### Acl (mosquitto `acl_file` format)

```python
Acl.from_text(text) / Acl.load(path); acl.allows(username | None, client_id, topic, "read" | "write") -> bool
```

`user`, `topic [read|write|readwrite|deny] t` and `pattern [access] t` lines, with
`%u` and `%c` substitution. The semantics were measured on mosquitto 2.1.2 by
`tests/integration/test_broker_parity.py`, which runs one table on both brokers:
- `pattern` lines apply to every login, including ones that have a `user` section.
- `deny` entries win over any grant.
- Subscriptions are always granted. Every delivery, live or retained, is checked for
  read access on its concrete topic.
- An ACL `a/#` also matches `a`.

## 9. Radio

`dusty.radio.base`. Everything is async on the station's loop.

```python
@dataclass(frozen=True)
class ChannelMessage:
    channel_idx: int; channel_name: str; sender: str; text: str
    sender_timestamp: int; path_len: int | None; heard_at: float
    snr: float | None = None; rssi: float | None = None
@dataclass(frozen=True)
class TelemetryReading:
    node: str; readings: list; heard_at: float = 0.0
@dataclass(frozen=True)
class SendResult:
    ok: bool; reason: str = ""; tx_count_before: int | None = None; tx_count_after: int | None = None
@dataclass(frozen=True)
class RadioInfo:
    name: str; freq: float; bw: float; sf: int; cr: int; tx_power: int; firmware: str
@dataclass(frozen=True)
class ChannelInfo:
    idx: int; name: str

RadioEvent = ChannelMessage | TelemetryReading
OnEvent = Callable[[RadioEvent], Awaitable[None]]

class Radio(Protocol):
    async def start(self, on_event: OnEvent) -> None    # ready on return; events follow
    async def stop(self) -> None                        # idempotent
    async def send_channel(self, channel: str, text: str) -> SendResult
    async def info(self) -> RadioInfo
    async def channels(self) -> list[ChannelInfo]       # named slots, in slot order
    async def request_readings(self, node: str, password: str = "") -> TelemetryReading | None
```

Field meanings and units:
- `ChannelMessage.text` has the `Name: ` prefix removed with `parse_channel_text`, and
  `sender` is that name.
- `heard_at` comes from the radio's injected clock.
- `path_len` is the hop count; MeshCore's 255 (direct) becomes None.
- `RadioInfo.freq` is in MHz, `bw` in kHz, and `cr` is 5..8.
- `firmware` is the version string (`""` if unknown).

`send_channel` semantics:
- It looks up `channel` with `match_channel`. `text` goes out as is: the radio adds its
  own name on air.
- `SendResult.reason` is `""` when ok. Otherwise it is one of `not_started`,
  `no_such_channel`, `too_long` (over 130 bytes), `radio_error`, `timeout`.
- `ok` means accepted by the radio, not delivered. It never retries.
- `tx_count_*` come from MeshCore `STATS_PACKETS.sent`, or are None when not read.

Other rules:
- `request_readings` returns the reading and does not also emit it as an event. Pushed
  telemetry arrives as a `TelemetryReading` event.
- Direct messages are not part of the interface: adapters must not deliver them.

Helpers: `channel_key(name)` (casefolded, leading `#` stripped),
`match_channel(name, channels)` (exact match first, then by `channel_key`), and
`is_public_channel(name)`.

### FakeRadio (`dusty.radio.fake`)

```python
FakeRadio(script: dict | None = None, *, clock=time.time, sleep=asyncio.sleep, delay=0.0,
          echo_sends=False)
FakeRadio.from_file(path, **kw)
radio.sent: list[SentRecord(channel, channel_idx, text, at)]; radio.requests: list[(node, password)]
radio.tx_count; radio.fail_reason = "radio_error"   # make every send fail
await radio.wait_played(); await radio.hear(channel, sender, text, sender_timestamp=0, path_len=0)
```

The script format is in the module docstring and `examples/demo.fake.json`:
- `info`, `channels` (names or `{idx, name}`), `events` (`type` channel or telemetry,
  with an optional pause `after` in seconds), and `readings`.
- `echo_sends=True` reports each send back as a `ChannelMessage` from the radio's own
  name. Use it to test the own-transmission guard.
- Inject `clock` and `sleep` to run on a virtual clock.

## 10. Contracts directory

`dusty.contracts_dir() -> Path` finds `contracts/` in a checkout or `dusty/_contracts`
in a wheel. Read files through it (for example `contracts_dir() / "mesh" / "lines.toml"`),
never by a path relative to the repo.

| File | Use |
|---|---|
| `relay/topics.md` | the wire rules in prose |
| `relay/{envelope,status,notice,view,sensor}.schema.json` | JSON Schema 2020-12. Code checks more: byte limits, reserved names, ids |
| `relay/acl` | reference broker ACL (the private relay deploys it; the simulator enforces it) |
| `mesh/lines.toml` | camera line grammar (canonical). The station keeps lines that match `uplink.*.pattern` off the bridge |
| `vectors/relay_{ids,marker,truncate,on_air,parse_channel_text,envelopes,topics}.json` | golden vectors |
| `vectors/generate.py` | regenerates them from the formulas without importing `dusty`. `--check` is a test |
| `VERSION` | bump on any change |

Each vector file is `{"description", "cases": [...]}`, except `relay_envelopes.json`
(`valid`, `tolerated`, `invalid` with `schema_detects`) and `relay_topics.json`
(`build`, `bad_network_names`, `good_network_names`, `parse_invalid`, `matches`). The
replay code is in `tests/unit/test_vectors.py`. Station, relay and simulator tests
should replay the ones they touch.

## 11. How the station uses these (informative)

This is not frozen. It shows how the pieces are meant to fit, for T2 and T4.

**Uplink.** The radio yields a `ChannelMessage`. Then:
1. If `cfg.bridge_for_channel(msg.channel_name)` is a bridge:
   - drop the message if `has_marker(msg.text)`;
   - drop it if it is one of our own last transmissions or `msg.sender == info.name`;
   - drop it if it matches a `lines.toml` uplink pattern (publish it view-only instead);
   - otherwise build `Envelope.create(cfg.network, bridge.name, msg.sender, msg.text,
     msg.sender_timestamp, int(msg.heard_at), msg.path_len or 0)`, dedup it in an LRU of
     `heard_dedup_size` ids, remember its `ckey` with the time, and publish it to
     `up_bridge(net, bridge)`.
2. Else if `cfg.view_for_channel(...)` matches, publish a `ViewMessage` to `up_chan`.
3. Else keep it local.

**Downlink.** Subscribe `station_subscriptions(net)`, then for each message:
1. `topics.parse` it and `wire.from_json` the payload.
2. Drop it if it is stale (`now - heard_at > max_age_s`), if its `id` is already in the
   SQLite transmitted table, or if its `ckey` was heard on air within
   `overlap_window_s`.
3. Queue it (`queue_max`). Wait `tx_delay_s` plus this station's slot within
   `tx_jitter_s` (`transmit_slot`, a hash of network and id), then check the `ckey`
   again.
4. Apply the token bucket (`tx_per_hour`, `tx_burst`, `tx_min_interval_s`) and the
   airtime budget (`airtime_pct` of a rolling hour, using `time_on_air` with
   `radio.info()`).
5. `send_channel(bridge.channel, format_on_air(env, min(cfg.limits.max_on_air_bytes,
   on_air_budget(info.name))))`.
6. Record the id and the transmitted string.
7. Skip all of this when `cfg.relay.transmit` is false.

**Status.** `set_will(status(net), Status.will().to_bytes())`. Then, in `on_connect`,
publish `Status("online", now, radio_state)` retained with qos 1. Before a clean close,
publish `Status("offline", now)` retained.

## 12. Relay server (private)

The relay daemon is in the private `dusty-relay` repo and plugs in as `dusty relayd`.
The public contract below is everything a compatible relay must do. Station and
simulator code may assume it.

1. **Broker and logins.** The broker is mosquitto. Each network has one login whose
   username is the network name and whose password is the join-token secret. The
   relay daemon uses login `relay`, and read-only viewers use `viewer`. The ACL is
   `contracts/relay/acl`, or one that grants exactly the same rights; the parity test
   shows what those rights are. Broker limits: `message_size_limit 1024` and 50
   connections.
2. **Subscribe.** The relay subscribes to `dusty/v1/up/+/bridge/+` (and
   `dusty/v1/status/+` for its status page). It ignores `chan` and `sensor` topics and
   never reads message text for anything but forwarding.
3. **Validate.** It applies `topics.parse(topic)` and then `wire.from_json(payload)`.
   It drops invalid payloads and anything where `env.origin != topic.network` or
   `env.bridge != topic.name`. This is equivalent to overwriting `origin` from the
   topic and checking `id`: a forged origin cannot pass, because `id` covers `origin`.
   Rejections are counted, and the sender may get `Notice("rejected", ...)`.
4. **Membership.** It forwards only when the origin network is a member of the bridge
   in the relay's own configuration. A non-member gets a `rejected` notice. Each
   bridge's member list is per-bridge opt-in on the relay side; the station opts in
   with `[[bridge]]`.
5. **Forward.** It publishes the envelope **unchanged** (same bytes are fine) to
   `dusty/v1/down/<member>/bridge/<bridge>` for every member except the origin, with
   qos 1 and no retain. It never forwards a message it published itself (single hop).
6. **Dedup.** It drops an `id` it has seen in the last 10 minutes.
7. **Overlap.** If two networks send up the same `ckey` within 10 minutes, it forwards
   neither copy to the other. Both get `Notice("overlap", at, bridge=b, other=<the
   other network>)`. The private relay also has an *overlap memory*
   (`[limits] overlap_memory_s`): if on, it remembers such a pair and sends later
   downlinks to only one network of the pair. It is **off by default** (0), so step 5
   holds as written: every member except the origin gets every message.
8. **Rate limit.** Uplinks are capped per network (default 30 per hour, burst 10).
   Over the cap, the message is dropped and the network gets
   `Notice("rate_limited", ...)`. Notices themselves are rate limited (at most 1 per
   minute per network and kind).
9. **Status.** `/api/status` shows online or offline per network (from the retained
   `status` topics) and message counts. It never shows text or node names. Its shape
   is `contracts/relay/api-status.example.json`; the site's status page reads it, and
   both this repo's site test and the relay's HTTP test check against that file.
10. **Clean sessions** and no retained downlinks, so a station that reconnects gets no
    burst.

**v1 supports one base station per mesh.** The relay forwards each message to every
other member of the bridge. If two stations share radio range, each drops a downlink
it has already heard on air and the relay sends both an `overlap` notice; an
occasional double transmission is accepted.

The public simulator does not need the private daemon. For `dusty sim demo`, T4 may
use a demo forwarder that does steps 3-6 as an `InMemoryBroker` client with the
`relay` login. The private relay is tested against the same contract with
`dusty.testing.start_broker(acl=contracts_dir() / "relay" / "acl", ...)`.

## 13. Simulator notes

- One `InMemoryBroker(acl=contracts_dir()/"relay"/"acl", users=...)` gives the real
  ACL in-process. Run the matching podman broker test for parity when in doubt.
- Inject time everywhere: `FakeRadio(clock=..., sleep=...)`, and whatever clock the
  station takes. `InMemoryBroker` itself has no clock, and delivery is immediate and
  FIFO, which makes runs deterministic.
- Use `airtime.time_on_air` with `group_text_packet_len` for each `SimAir`
  transmission, the same function the station uses.
- For case 9 (broker restart) use `broker.restart()`. For case 10 (station offline)
  use `broker.drop(bus)` and later `broker.reconnect(bus)`. For the real broker, use
  `Broker.restart()` in `dusty.testing`.

## 14. Verified facts

| Fact | How it was checked |
|---|---|
| The stock `eclipse-mosquitto:2` image is mosquitto 2.1.2 and **serves MQTT over WebSocket** (`listener 9001` + `protocol websockets`): a paho `transport="websockets"` client connects, publishes and receives through it. PLAN §3.1's [A] is confirmed; no TLS-on-8883 fallback is needed. | `tests/integration/test_broker_fixture.py::test_round_trip[websockets]` |
| With PLAN §3.2's ACL as written, the `viewer` login **can** write `dusty/v1/up/viewer/#` and `dusty/v1/status/viewer`, because `pattern` lines apply to every login. That breaks PLAN §5.3 case 13. `topic deny` lines in the viewer's section fix it (deny wins), and they are in `contracts/relay/acl`. | `test_broker_parity.py` |
| mosquitto 2.1 opens an extra implicit 1883 listener if `max_connections` comes before the first `listener`, and fails with "Address in use". It also warns that `message_size_limit` should become `max_packet_size`, and it only warns about world-readable passwd/acl files. | broker logs while building the fixture |
| A payload over `message_size_limit 1024` is dropped by the broker. | `test_payload_size_limit` |
| meshcore 2.3.8: `CHANNEL_MSG_RECV` payload has `channel_idx`, `path_len` (255 = direct), `txt_type`, `sender_timestamp`, `text`, and `SNR` on v3 frames; `SELF_INFO` has `name`, `tx_power`, `radio_freq` (MHz), `radio_bw` (kHz), `radio_sf`, `radio_cr`; `DEVICE_INFO` (fw protocol >= 3) has `max_channels`, `ver`, `fw_build`, `model`, which answers PLAN §3.9's slot-count [U] at library level; `STATS_PACKETS` has `sent`, `flood_tx`, `direct_tx`; `send_chan_msg(chan, msg, timestamp=None)` answers OK/ERROR. | read from the library's `reader.py` and `commands/` |
| MeshCore group text: the firmware keeps `"Name: " + text` to `MAX_TEXT_LEN` = 160 bytes and cuts silently (§16); the 184-byte payload has room for more, so 160 is the limit that binds. | MeshCore source at `companion-v1.19.0`; dusty-cam's `meshcore.py` checked against it 2026-12-08 |
| Airtime formula and published values. | `tests/unit/test_airtime.py` |

## 15. Privacy tooling

- `python3 tools/privacy_check.py [ROOT]` scans the working tree: tracked files plus
  untracked files that are not ignored. It is stdlib only and runs on the system
  python3.
- `--range A..B` scans the added lines and the author and committer of each commit.
  `--range REV` covers everything reachable from REV that is not on a remote.
- Exit codes: 0 clean, 1 findings, 2 error.
- **Built-in patterns:**
  - MAC addresses and by-id USB serial paths (`usb-EXAMPLE` is allowed);
  - 64-hex strings, unless labelled sha256;
  - tailnet (CGNAT 100.64/10) and 192.168 addresses, and tailnet host names;
  - machine paths: the workstation's work and data roots, home directories other than
    generic ones, and a home-relative code folder;
  - e-mail addresses (example domains, GitHub per-user no-reply addresses, GitHub's
    own web-UI/merge committer address, and `git@github.com` are allowed);
  - latitude/longitude pairs or keyed values.
- **Denylist:** `$DUSTY_DENYLIST`, else `~/.config/dusty/denylist.txt`.
  - Plain lines are case-insensitive substrings.
  - `re:` lines are regexes, case-sensitive unless they start with `(?i)`.
  - `#` lines are comments.
  - A hit is printed only as `path:line: denylist entry #N`, where N is the denylist
    line. A built-in hit whose text is also denylisted is shown as `<hidden ...>`.
    An invalid regex is reported by number only.
- **Allowlist:** `tools/privacy_allow.txt`, with lines `path-glob<TAB>regex<TAB>reason`.
  It applies to built-in hits only.
- `make hooks` sets `core.hooksPath=hooks`, which enables the `pre-push` range scan.
  CI runs the built-in patterns only.
- Copy `tools/privacy_check.py` into the other repos unchanged.

## 16. Open questions

1. **Verified on hardware, 2026-12-07** (a Heltec V3 on companion 1.19.0, the local
   relay stack and a MeshCore 1.17 V4 on the same mesh; the session is recorded in
   `dusty-relay/docs/local-test.md`):
   - **Own sends are not echoed.** The companion firmware does not deliver its own
     channel sends back to the app, even when a repeater in direct range re-floods
     them: with a repeater answering node-discover (SNR about 12.5), one send on
     `dusty` raised `flood_tx` and `flood_rx` by 1 each within 10 s, and 0 channel
     messages came back; after 3 transmissions the station counted no `own_tx` drop.
     The station's `own_tx` memory stays as a defensive guard.
   - **Opening the port through the meshcore library does not reboot a CP2102 board**
     (packet counters survived two opens). The repeater console, which opened it with
     DTR/RTS low, did reboot it; dusty waits for the boot log there.
   - **A repeater in direct range answers a node-discover request**
     (`send_node_discover_req(0xFF)` from a companion; node type 2).
   - **A 130-byte line is accepted.** A 122-byte text cut to a 130-byte on-air line
     ending in `..`, multi-byte characters included, was accepted and sent (0.55 s on
     air). No second radio read it back, so "whole" rests on the source below.
   - **1.19 and 1.17 interoperate both ways.** The 1.17 V4 heard the V3's 1.19
     transmission on `Public`, and a `Public` line the V4 sent was heard by the V3,
     sent up by `alpha` and transmitted on the simulated `bravo`.
   - **A downlink goes out about 3 s after it arrives** (`tx_delay_s` plus the slot),
     0.22 s on air for a short line at the US preset.

   **Answered from the MeshCore source at tag `companion-v1.19.0`** (read 2026-12-07):
   - **Preamble.** 32 symbols at SF5-8 and 16 at SF9-12, set from the spreading factor
     at start-up and on every radio-parameter change; no board sets its own
     ([RadioLibWrappers.h#L60](https://github.com/meshcore-dev/MeshCore/blob/companion-v1.19.0/src/helpers/radiolib/RadioLibWrappers.h#L60),
     [RadioLibWrappers.cpp#L30](https://github.com/meshcore-dev/MeshCore/blob/companion-v1.19.0/src/helpers/radiolib/RadioLibWrappers.cpp#L30),
     [CustomSX1262Wrapper.h#L20-L21](https://github.com/meshcore-dev/MeshCore/blob/companion-v1.19.0/src/helpers/radiolib/CustomSX1262Wrapper.h#L20-L21)).
     The US preset is SF7, so the radio uses 32. dusty counts airtime with
     `airtime.meshcore_preamble(sf)`, which matches; the earlier fixed 16 counted
     6-12 % too little at SF7 (fixed 2026-12-07).
   - **Text limit.** `MAX_TEXT_LEN` is 160 bytes (10 x `CIPHER_BLOCK_SIZE` 16) for
     `"<radio name>: " + text`, and the radio cuts the text silently to fit; the
     command handler does not check it
     ([BaseChatMesh.h#L8](https://github.com/meshcore-dev/MeshCore/blob/companion-v1.19.0/src/helpers/BaseChatMesh.h#L8),
     [MeshCore.h#L14](https://github.com/meshcore-dev/MeshCore/blob/companion-v1.19.0/src/MeshCore.h#L14),
     [BaseChatMesh.cpp#L544](https://github.com/meshcore-dev/MeshCore/blob/companion-v1.19.0/src/helpers/BaseChatMesh.cpp#L544),
     [MyMesh.cpp#L1167](https://github.com/meshcore-dev/MeshCore/blob/companion-v1.19.0/examples/companion_radio/MyMesh.cpp#L1167)). A 130-byte line
     fits whenever the radio's name is at most 28 bytes. `wire.on_air_budget` uses the
     same 160 bytes (`MESHCORE_MAX_TEXT_LEN`); it used to work from the 166-byte
     plaintext and allowed one byte too many for names of 29-31 bytes (fixed 2026-12-07).
   - **Delay before an originated channel message.** None: `sendGroupMessage` floods
     with no delay ([BaseChatMesh.cpp#L550](https://github.com/meshcore-dev/MeshCore/blob/companion-v1.19.0/src/helpers/BaseChatMesh.cpp#L550)). The
     radio sends as soon as the channel is clear; while it is busy it retries every
     120, 240 or 360 ms and sends anyway after 4 s
     ([Dispatcher.cpp#L289-L301](https://github.com/meshcore-dev/MeshCore/blob/companion-v1.19.0/src/Dispatcher.cpp#L289-L301),
     [Dispatcher.cpp#L59-L64](https://github.com/meshcore-dev/MeshCore/blob/companion-v1.19.0/src/Dispatcher.cpp#L59-L64),
     [Mesh.cpp#L29-L31](https://github.com/meshcore-dev/MeshCore/blob/companion-v1.19.0/src/Mesh.cpp#L29-L31)). Repeaters add a random retransmit
     delay scaled by `tx_delay_factor`, default 0.5. So the station's `tx_delay_s` and
     slot are the only deliberate wait before a relayed line.
   - **Own sends.** A radio marks its own flood as seen when it sends it and drops seen
     group packets on receive ([Mesh.cpp#L651](https://github.com/meshcore-dev/MeshCore/blob/companion-v1.19.0/src/Mesh.cpp#L651),
     [Mesh.cpp#L233-L234](https://github.com/meshcore-dev/MeshCore/blob/companion-v1.19.0/src/Mesh.cpp#L233-L234)), so a repeater's echo of the
     station's own transmission should never reach the station. The `own_tx` guard
     stays as a second line (the seen table is finite).
2. A `Public` channel in a `[[view]]` is allowed (view-only, never transmitted).
   PLAN only forbids bridging it. The owner may want `allow_public` there too.
3. `Notice` rate limiting (one per minute per kind) is a relay-side choice that
   section 12 states. It is not in PLAN.
4. The join token carries no transport or TLS flag. A port-bearing token for a local
   stack needs `dusty relay join --transport tcp --no-tls`.
