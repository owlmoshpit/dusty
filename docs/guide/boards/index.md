# Boards

Every board dusty knows is listed in its catalog, and each one has a page with
flashing steps, first settings and the gotchas we ran into. In the terminal,
`dusty boards` shows the catalog and `dusty guide <board>` prints a board's page.

The boards the dusty maintainers use:

- [Heltec WiFi LoRa 32 V4](heltec-v4.md): ESP32-S3, the suggested base station radio
  (check the chip revision: the R8 version is [`heltec-v4-r8`](heltec-v4-r8.md)).
- [Heltec T114](heltec-t114.md): nRF52840, low power, a good handheld or repeater.
- [RAK4631](rak4631.md): nRF52840 on RAKwireless's WisBlock system, a good repeater.

## How to choose

- **Base station radio** (`companion-usb`): any board with a reliable USB port. It is
  powered by the computer, so power use doesn't matter.
- **Handheld** (`companion-ble`): a board with Bluetooth and a battery connector.
  nRF52 boards last much longer on a battery than ESP32 boards.
- **Repeater** (`repeater`): low power matters most, so prefer an nRF52 board,
  plus a battery and a solar panel if it lives outdoors.

All radios in one mesh must use the same radio settings (frequency, bandwidth,
spreading factor and coding rate). `dusty radio config` sets the same preset on
every radio for you.

The catalog lists more boards than these: `dusty boards` shows them all, and the
website's board list can filter them by role and chip. MeshCore supports more still;
dusty adds a board to its catalog once its firmware file names have been checked
against a MeshCore release.
Until then you can flash it with MeshCore's web flasher and configure it with the
MeshCore app. It will work in your mesh, but `dusty radio flash` won't know it.
