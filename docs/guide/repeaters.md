# Repeaters

A repeater is a radio that passes on every mesh message it hears. It has no app and
nobody types on it; it just extends how far your mesh reaches. You don't need one to
start. Add one when two radios that should hear each other don't.

## Where to put one

- **High up, with a clear view.** MeshCore's own advice is to place a repeater high
  above ground. A roof, a tall pole, an upstairs window or a hill all beat a ground
  floor. LoRa signals pass through a wall or two, but hills and dense buildings
  block them.
- **Between the radios that can't reach each other**, not next to radios that already
  can. A repeater beside the base station mostly repeats what everyone already heard.
- **Antenna vertical**, away from metal, and outside any metal box.
- **Not too many.** Every repeater sends every flooded message again, which uses
  airtime for everyone in range. One well-placed repeater beats three on one hilltop.
  See [Advanced](advanced.md#several-repeaters).

A good test before you mount it for good: carry the repeater and a handheld around,
send messages, and see where they get through.

## Flash it

Any catalog board with the `repeater` role works. An nRF52 board (the
[RAK4631](boards/rak4631.md) or the [T114](boards/heltec-t114.md)) uses the least
power, which matters on a battery.

```sh
dusty radio flash --board rak4631 --role repeater --port /dev/serial/by-id/usb-EXAMPLE-if00
```

dusty prints the plan first; add `--yes` to really flash.

## Configure it

```sh
dusty radio config --port /dev/serial/by-id/usb-EXAMPLE-if00 --name Repeater1 --preset us --set-admin-password
```

dusty sees that the radio runs repeater firmware and talks to its text console. It
sets the repeater's name, its radio settings (they must match the rest of your mesh)
and its clock, then restarts it so the radio settings take effect (`--no-reboot`
skips that). A repeater doesn't need the `dusty` channel or its key: it passes on
every packet without reading it.

### Change the admin password

A MeshCore repeater has an admin password, and MeshCore's FAQ gives the default as
`password`. Anyone who knows it can log in to your repeater over the air and change
its settings, so change it before the repeater goes outside. `--set-admin-password`
(above) asks you for a new one twice and sets it. You can also type
`password a-long-new-password` in the repeater's console (below).

Keep the new password in your password manager, not on your network sheet.

### The repeater console

A repeater takes text commands over USB, at 115200 baud. MeshCore's FAQ suggests
picocom:

```sh
picocom -b 115200 --imap lfcrlf /dev/serial/by-id/usb-EXAMPLE-if00
```

Any serial terminal works; quit picocom with Ctrl-A then Ctrl-X. Useful commands,
from MeshCore's CLI documentation:

| Command | What it does |
|---|---|
| `ver` | show the firmware version |
| `get name`, `set name Repeater1` | read or set the name |
| `get radio` | show the radio settings |
| `set radio 910.525,62.5,7,5` | set frequency (MHz), bandwidth (kHz), spreading factor and coding rate in one go; needs a `reboot` |
| `set tx 22` | transmit power in dBm (1 to 22); stay within your local rules |
| `time 1765100000` | set the clock, in seconds since 1970 (`date +%s` prints it) |
| `clock` | show the clock |
| `password NEW` | change the admin password |
| `set flood.max 8` | don't repeat messages that have already taken more than 8 hops |
| `advert` | announce the repeater to the mesh now |
| `reboot` | restart (it doesn't reply) |

Once it is set up, the MeshCore app can log in to the repeater over the mesh with the
admin password, so you can check it after it's mounted somewhere awkward.

## Check that it works

1. Run `advert` on the console (or wait: repeaters announce themselves every few
   hours). The repeater appears in the MeshCore app's list of contacts on your
   handheld.
2. Take a handheld somewhere it couldn't reach the base station before, and send a
   message on the `dusty` channel. If `dusty station status` shows it heard, the
   repeater carried it.

## Power

- On mains power, any board works; a phone charger and a long cable to a window is
  fine.
- On a battery, use an nRF52 board. Add a small solar panel to keep it going outdoors.
  See [Advanced](advanced.md#solar-repeaters).
