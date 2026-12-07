# Heltec T114

A small nRF52840 board (Heltec's "Mesh Node T114") with an SX1262 LoRa radio and
Bluetooth, sold with or without a small colour screen. It uses little power, so it
makes a good **handheld** or a battery **repeater**, and it works as a base station
radio too.

<!-- catalog -->

**With or without a screen?** dusty's `heltec-t114` entry is the firmware for the
version with a screen. The version without one needs a different MeshCore build,
which isn't in dusty's catalog yet; flash it with MeshCore's
[web flasher](https://flasher.meshcore.io) for now.

## Before you plug it in

- **Attach the antenna first.** Never power a LoRa radio without one.
- **Check battery polarity** before you connect a LiPo. Connectors that fit are not
  always wired the same way.
- Find its stable port name with `ls -l /dev/serial/by-id/` and use that path below.

## Flash it with dusty

For a handheld:

```sh
dusty radio flash --board heltec-t114 --role companion-ble --port /dev/serial/by-id/usb-EXAMPLE-if00
```

Use `--role companion-usb` for a base station radio, or `--role repeater`. dusty
prints the plan first; add `--yes` to the same line to really flash.

What dusty does:

1. It downloads the MeshCore `.zip` update package pinned for this board and role
   and checks its sha256.
2. It sends the board a **1200-baud "touch"**: it opens the serial port at 1200 baud
   and closes it again. The board's bootloader treats that as "restart in update
   mode", so you don't have to press any buttons.
3. It sends the package with Adafruit's `nrfutil` over the serial port. This takes
   about half a minute.

nRF52 boards are not erased first: an update over USB keeps the radio's settings and
identity.

In update mode the board shows up on USB under a different name, so its
`/dev/serial/by-id/` link disappears for a moment. dusty handles that by giving
`nrfutil` the plain `/dev/ttyACM` device behind the link. If you run `nrfutil` by
hand, do the same: `ls -l /dev/serial/by-id/` shows which `/dev/ttyACM` number the
link points to.

```sh
uvx adafruit-nrfutil --verbose dfu serial \
    --package Heltec_t114_companion_radio_ble-vX.Y.Z-abcdef0.zip \
    -p /dev/ttyACM0 -b 115200 --singlebank --touch 1200
```

`dusty radio flash --dry-run` prints the exact command, with the adafruit-nrfutil
version dusty pins.

## Flash it without any tools (UF2)

The board's bootloader can also take a firmware file copied onto it like a USB stick:

1. Press the reset button twice, quickly. A USB drive appears on your computer.
2. Copy the `.uf2` file for the T114 and your role onto that drive. `dusty radio
   flash ... --uf2` downloads the pinned file and prints these steps; add
   `--uf2-drive <the drive's folder> --yes` and it copies the file too. By hand, the
   file comes from MeshCore's
   [releases page](https://github.com/meshcore-dev/MeshCore/releases); its name
   starts with `Heltec_t114_` and names the role, for example
   `Heltec_t114_companion_radio_ble-...uf2`.
3. The board installs it and restarts by itself, and the drive disappears. That is
   normal.

If no drive appears, try the double press again with a slightly different rhythm.
MeshCore's [web flasher](https://flasher.meshcore.io) (Chrome or Edge) is another
option.

## First settings

For a handheld, set the name and radio settings over USB before you pair it:

```sh
dusty radio config --port /dev/serial/by-id/usb-EXAMPLE-if00 --name Hiker1 --preset us --channel dusty
```

Then pair it with the MeshCore app on your phone. The MeshCore FAQ gives the default
Bluetooth pairing code as `123456`; if the screen shows a different code, use that
one. The `dusty` channel set over USB shows up in the app (see
[Base station](../base-station.md#3-put-the-dusty-channel-on-your-handhelds)).

For a repeater, see [Repeaters](../repeaters.md).

## Role notes

- **Handheld (`companion-ble`)**: the main job for this board. A small LiPo makes it
  portable; it charges over the same USB port.
- **Repeater**: low power, so a battery plus a small solar panel can keep it going.
  Put it in a weatherproof box, high up.
- **Base station (`companion-usb`)**: works fine if it's the board you have.

## Gotchas

- **The update fails with a SoftDevice or bootloader error**: MeshCore's packages
  need a reasonably recent bootloader. Update the bootloader with Heltec's
  instructions, then try again.
- **The firmware doesn't answer at all**: MeshCore has a rescue console. Hold the user
  button within 8 seconds of the board starting (MeshCore FAQ, section 6.7).
- **Nothing is heard after flashing**: a fresh MeshCore radio starts on its default
  radio settings, not the US ones. Run `dusty radio config` with `--preset us` (or
  your region's preset).
