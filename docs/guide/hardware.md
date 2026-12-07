# Hardware

A first dusty setup needs two radios, one antenna each, and a computer that stays on.
A repeater is optional. This page says what to buy and why. The
[board list](boards/index.md) has a page for each supported board, and `dusty boards`
prints the same list in the terminal.

## A minimal setup

| What | Suggested board | Firmware role | Why |
|---|---|---|---|
| Base station radio | [Heltec WiFi LoRa 32 V4](boards/heltec-v4.md) | `companion-usb` | Plugs into the base station computer over USB and stays there. |
| Handheld | [Heltec T114](boards/heltec-t114.md) (or a second V4) | `companion-ble` | Pairs with the MeshCore phone app over Bluetooth. This is where you read and type. |
| Repeater (optional) | [RAK4631](boards/rak4631.md) (or a T114) | `repeater` | Placed high up, it extends the mesh's range. nRF52 boards use little power, so they suit batteries and solar. |
| Base station computer | Raspberry Pi 3, 4, 5 or Zero 2 W with the 64-bit OS, or any always-on Linux PC | | Runs `dusty station`. See [Base station](base-station.md). |

These are the boards the dusty maintainers own and use. Every other board in the
catalog is flashed and configured the same way, and its page notes what differs. A
board's page says "tested through dusty: yes" once someone has run it through dusty's
own flashing and setup.

The Heltec V4 comes in two chip revisions (R2 and R8) that take different firmware.
The [V4 page](boards/heltec-v4.md) shows how to tell them apart.

## Why two (or three) radios

- **The base radio is used by the base station only.** While `dusty station` runs,
  it owns the USB port, so you can't also pair your phone with that radio. Your
  phone needs a radio of its own: the handheld.
- **A handheld is how people use the mesh.** You type in the MeshCore app on your
  phone, and the app sends the message through the handheld's radio.
- **A repeater is for range.** Two radios on a table reach each other easily. Across
  a valley, or from inside a house to a car down the road, a repeater on a roof,
  a pole or a hill makes the difference. See [Repeaters](repeaters.md).

## What to check when you buy

- **The radio band must be legal where you live.** In the US and Canada that is
  902–928 MHz, sold as "915 MHz" (dusty's `us` preset uses 910.525 MHz). Europe uses
  863–870 MHz ("868 MHz"). Many boards come in both versions; buy the right one, and
  an antenna for the same band.
- **Never power up a LoRa radio without its antenna attached.** Transmitting into
  nothing can damage the radio chip.
- **Use USB data cables.** Many USB-C cables only carry power. If a board charges
  but never shows up as a serial port, try another cable first.
- **Get a powered USB hub if your computer's ports are weak.** Some boards (the
  Heltec V4 in particular) won't start on an unpowered hub or a front-panel port.
- **Batteries are optional.** A base radio runs from USB. A handheld is more useful
  with a small LiPo battery (check the connector and polarity against the board's
  documentation before you plug one in). A repeater outdoors needs a battery and
  usually a small solar panel.

## A shopping list

For two people in two places who want their meshes to talk, each person buys:

- 1 × Heltec WiFi LoRa 32 V4 (base station radio), with its antenna
- 1 × Heltec T114 or a second V4 (handheld), with its antenna and a small LiPo
- 1 × Raspberry Pi with a power supply and an SD card, or a PC that is always on
- USB data cables, and a powered USB hub if needed
- optional, for a repeater: 1 × RAK4631 on a WisBlock base board with its antenna,
  a LiPo, a small solar panel that suits the base board's solar input, and a
  weatherproof box

Write down what you bought and how you set it up on the
[network sheet](network-sheet.md). Keep that sheet private.

## Firmware

Every radio runs stock MeshCore firmware. dusty pins one MeshCore release for each
board and role, downloads the image from MeshCore's GitHub releases, checks its
sha256 checksum, and caches it in `~/.cache/dusty/firmware/`. You can also flash in
a browser with MeshCore's official web flasher; each board page describes both ways.

The roles you will see:

| Role | What it is |
|---|---|
| `companion-usb` | A radio that a computer controls over USB. Use it for the base station. |
| `companion-ble` | A radio that the MeshCore phone app controls over Bluetooth. Use it for handhelds. |
| `repeater` | A radio that only passes messages on. It has no app; you configure it over USB. |
