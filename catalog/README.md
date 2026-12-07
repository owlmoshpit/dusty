# Board catalog and firmware lock

Two files drive `dusty boards`, `dusty radio flash`, `dusty doctor`'s board guesses,
`dusty setup` and the guide's board pages:

| File | Edited by | Holds |
|---|---|---|
| `boards.toml` | hand | boards, the roles each can play, flash parameters, USB hints, gotchas |
| `meshcore.lock.toml` | `tools/update_catalog.py` only | per board, role and MeshCore version: the release asset, URL, size and sha256 |

Both ship in the wheel (`dusty.catalog_dir()`). Read them through `dusty.catalog`
(`load_catalog()`, `load_lock()`), not by path.

## `boards.toml` (schema 1)

Top level:

| Key | Type | Meaning |
|---|---|---|
| `schema` | int | `1` |
| `[tools]` | table | `esptool`, `adafruit_nrfutil`: versions run as `uvx <tool>@<version>` |
| `[roles.<role>]` | table | one per role, see below |
| `[common] gotchas` | list of str | notes that apply to every board (antenna, data cable, default radio settings ...) |
| `[[board]]` | array | the boards, in display order |

`[roles.<role>]`: role ids are `companion-usb`, `companion-ble` and `repeater`.

| Key | Meaning |
|---|---|
| `title` | short human name, e.g. "Base station (USB companion)" |
| `description` | one or two sentences on what the role is for |
| `release` | MeshCore release tag prefix: the tag is `<release>-v<version>` (`companion`, `repeater`) |
| `asset` | middle of the firmware file name: `<variant>_<asset>-v<version>-<build>[-merged].<ext>` |
| `config` | how `dusty radio config` talks to it: `companion` (meshcore library) or `console` (repeater text console) |

`[[board]]`:

| Key | Type | Meaning |
|---|---|---|
| `id` | str | stable id used everywhere (`--board`, guide page `docs/guide/boards/<id>.md`). `^[a-z0-9-]+$` |
| `name` | str | display name |
| `vendor` | str | maker |
| `mcu` | str | `esp32-s3`, `esp32` or `nrf52840` |
| `radio` | str | LoRa chip, e.g. `SX1262` |
| `url` | str | vendor product page |
| `variant` | str | MeshCore build variant: the start of every firmware file name for this board |
| `roles` | inline table | role -> flash method. Methods: `esptool` (ESP32: merged image over USB serial) and `nrfutil` (nRF52: DFU zip over USB serial; the `.uf2` drag-and-drop file is also locked) |
| `tested` | bool | `true` only after a person ran flash + config + station on real hardware with dusty |
| `notes` | str | test status and provenance, one line |
| `summary` | str | trade-offs for someone choosing what to buy |
| `gotchas` | list of str | board-specific traps, most important first; markdown inline code allowed |
| `[board.esptool]` | table | required when any role uses `esptool`: `chip` (esptool `--chip`), `offset` (where the merged image goes, `"0x0"`), `after` (`watchdog-reset` for native USB, `hard-reset` for USB-UART bridges) |
| `[board.usb]` | table | `vid_pid` (list of `"vvvv:pppp"`), `by_id` (substrings of the `/dev/serial/by-id` name **without** the leading `usb-`), `source` (see below) |

`[board.usb] source`: how much to trust the hints.
- `seen`: observed on a real board running MeshCore.
- `board-json`: derived from MeshCore's PlatformIO board file. The Adafruit nRF52 core
  builds the USB name from the board file's `vendor` and `build.usb_product`.
- `bridge-chip`: the USB-to-UART chip's usual name, unverified.

USB hints are only hints. Many boards share a name: every native-USB ESP32-S3 is
"Espressif USB JTAG/serial debug unit", and a WisMesh Tag reports itself as a RAK4631.
A board fresh from the factory, or in its bootloader, may show a different name.
`dusty radio flash` refuses a port that matches none of the chosen board's hints unless
you pass `--force`.

Guide pages (T6): one page per board id, generated or written from `name`, `vendor`,
`mcu`, `radio`, `url`, `roles` (with `[roles.*].title`), `summary`, `gotchas` plus
`[common] gotchas`, `tested` and `notes`. Print commands as
`dusty radio flash --board <id> --role <role> --port /dev/serial/by-id/usb-EXAMPLE-if00`.

## `meshcore.lock.toml` (schema 1, generated)

```toml
schema = 1
generated = "2026-12-07"
default = "1.19.0"      # what `dusty radio flash` uses
fallback = "1.17.1"     # `--version fallback`; companion roles only

[releases."1.19.0"]
build = "a292187"
published = "2026-12-03"
notes = "https://blog.meshcore.io/2026/12/03/release-1-19-0"
roles = ["companion-usb", "companion-ble", "repeater"]
purpose = "default"

[[firmware]]
version = "1.19.0"
board = "heltec-v4"
role = "companion-usb"
kind = "merged-bin"     # merged-bin (esptool) | dfu-zip (nrfutil) | uf2
tag = "companion-v1.19.0"
asset = "heltec_v4_companion_radio_usb-v1.19.0-a292187-merged.bin"
url = "https://github.com/meshcore-dev/MeshCore/releases/download/companion-v1.19.0/..."
size = 1300000
sha256 = "..."

[[missing]]             # a board/role with no asset in that release (fallback only)
version = "1.17.1"
board = "..."
role = "..."
```

`[[firmware]]` fields:

| key | meaning |
|---|---|
| `version` | MeshCore version, `x.y.z` |
| `board` | board `id` from `boards.toml` |
| `role` | role id |
| `kind` | `merged-bin`, `dfu-zip` or `uf2` |
| `tag` | GitHub release tag, `<release>-v<version>` |
| `asset` | release asset file name; also the file name in the firmware cache |
| `url` | GitHub download URL |
| `size` | bytes |
| `sha256` | hash of the file; `dusty radio flash` refuses a download that does not match |

Rules the tests enforce (`tests/catalog/`):
- every board and role in `boards.toml` has its files in the default release
  (`merged-bin` for esptool, `dfu-zip` and `uf2` for nrfutil);
- every lock entry names a board and role that exist;
- every sha256 is 64 lowercase hex and every URL is a MeshCore GitHub release URL.

## Updating

```sh
.venv/bin/python tools/update_catalog.py                # regenerate the lock (downloads each file once)
.venv/bin/python tools/update_catalog.py --version 1.20.0 --fallback 1.19.0
make catalog-check                                       # offline consistency check
```

The script reads the GitHub API (set `GITHUB_TOKEN` if you hit the rate limit). It
downloads every asset into the dusty cache (`~/.cache/dusty/firmware/`, or
`$DUSTY_CACHE_DIR/firmware`) and checks it three ways:
- the sha256 it computes must equal the `digest` GitHub reports;
- the size must match;
- each ESP32 merged image must carry the ESP image magic at the board's offset and the
  chip id for the board's `chip`.

It fails if a board/role in the default release has no asset. To add a board, add a
`[[board]]` with its `variant` (the prefix of MeshCore's file names; look in the
release assets or on flasher.meshcore.io), run the script, and check the result.
