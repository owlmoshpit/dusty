# Heltec WiFi LoRa 32 V4

An ESP32-S3 board with an SX1262 LoRa radio, a small screen, Bluetooth and Wi-Fi.
It is the suggested **base station radio**. It works as a handheld or a mains-powered
repeater too, but nRF52 boards use much less battery for those jobs.

<!-- catalog -->

**Check which revision you have.** The V4 comes with two chips: ESP32-S3R2 (2 MB
of PSRAM) and ESP32-S3R8 (8 MB). They take different MeshCore firmware. Read the
marking on the chip, or look for `Embedded PSRAM 2MB` or `8MB` in esptool's output
when dusty connects. This page's board id, `heltec-v4`, is the R2; use
[`heltec-v4-r8`](heltec-v4-r8.md) for the R8. Everything else on this page applies
to both.

## Before you plug it in

- **Attach the antenna first.** Never power a LoRa radio without one.
- **Use a rear USB port on the computer, or a powered USB hub.** On an unpowered hub,
  or a chain of hubs, this board may never show up on USB after it boots. The kernel
  log (`sudo dmesg -w`) then shows `device descriptor read/64, error -110` or
  `device not accepting address, error -71`, even though the screen shows MeshCore
  running. Flashing can still work on that same hub, which makes this confusing. A
  rear motherboard port or a hub with its own power supply fixes it.
- **Use a data cable.** If nothing appears at all, try another cable before anything
  else.

Find the board's stable port name:

```sh
ls -l /dev/serial/by-id/
```

Use the `/dev/serial/by-id/usb-...-if00` path in every dusty command. The
`/dev/ttyACM0` number can change between boots, or when another board is plugged in.
The by-id name contains the board's serial number, so don't paste it anywhere
public (see [first tester](../first-tester.md) for how to share logs).

## Flash it with dusty

For a base station radio:

```sh
dusty radio flash --board heltec-v4 --role companion-usb --port /dev/serial/by-id/usb-EXAMPLE-if00
```

For a handheld, use `--role companion-ble`. For a repeater, use `--role repeater`.
dusty first prints the plan (firmware file, checksum, the exact commands); add `--yes`
to the same line to really flash.

What dusty does, so you can do it by hand if you need to:

1. It downloads the MeshCore image pinned for this board and role (a `-merged.bin`
   file that contains everything, from the bootloader up) and checks its sha256.
2. It **erases the whole chip** first. Old settings left over from a previous
   firmware or role can make the new firmware misbehave, so an erased chip is the
   safe start. Erasing also wipes the radio's identity (it gets a new key), its
   contacts and its channels, so it appears as a new node to everyone who knew it.
   To update a radio you want to keep as it is, add `--no-erase`.
3. It writes the image at offset `0x0`.
4. It restarts the board with a **watchdog reset**. A plain reset over this chip's
   built-in USB can leave it waiting in its bootloader.

The same steps by hand, with esptool run through uv:

```sh
uvx esptool@5.7.0 --chip esp32s3 --port /dev/serial/by-id/usb-EXAMPLE-if00 erase-flash
uvx esptool@5.7.0 --chip esp32s3 --port /dev/serial/by-id/usb-EXAMPLE-if00 --after watchdog-reset \
    write-flash 0x0 heltec_v4_companion_radio_usb-vX.Y.Z-abcdef0-merged.bin
```

`dusty radio flash --dry-run` prints these lines with the real file name and the
esptool version dusty pins. If a write stalls halfway, try another cable and another
USB port before anything else.

## Flash it in a browser instead

MeshCore's official web flasher is at
[flasher.meshcore.io](https://flasher.meshcore.io). It needs Chrome or Edge (it uses
Web Serial).

1. Plug the board in and open the flasher.
2. Choose the Heltec V4 and the firmware type: "companion radio USB" for a base
   station, "companion radio BLE" for a handheld, "repeater" for a repeater.
3. If it offers to erase the flash first, accept for a first install.
4. When it is done, configure the radio with `dusty radio config` (below).

## First settings

```sh
dusty radio config --port /dev/serial/by-id/usb-EXAMPLE-if00 --name BaseStation --preset us
```

This sets:

- **the name**: other radios see it, and messages your base station transmits for
  other meshes appear as `BaseStation: [bravo] Bob: hi`. Keep it short (under about
  29 characters, so long messages aren't cut). Don't use your real name or address:
  MeshCore broadcasts node names to everyone in range.
- **the radio preset**: `us` is 910.525 MHz, bandwidth 62.5 kHz, spreading factor 7,
  coding rate 4/5, the US/Canada preset MeshCore recommends. A fresh MeshCore radio
  starts on a European frequency, so nothing is heard until this is set.
- **the clock**, from your computer.
- **the private `dusty` channel**, the one the base station bridges. The first time,
  dusty prints the channel's secret key once; keep it (see
  [Base station](../base-station.md#3-put-the-dusty-channel-on-your-handhelds)).

Check the result:

```sh
dusty radio info --port /dev/serial/by-id/usb-EXAMPLE-if00
```

## Role notes

- **Base station (`companion-usb`)**: this is the main job for this board. Leave it
  plugged into the base station computer. Nothing else may use the USB port while
  `dusty station` runs, including `dusty radio info`, so stop the station first.
- **Handheld (`companion-ble`)**: pair it with the MeshCore app. The MeshCore FAQ
  gives the default Bluetooth pairing code as `123456`; if the radio's screen shows a
  different code, use that one. Then add the `dusty` channel in the app (see
  [Base station](../base-station.md#3-put-the-dusty-channel-on-your-handhelds)).
- **Repeater**: fine on mains power, for example in a window or an attic. On a
  battery, an nRF52 board such as the [RAK4631](rak4631.md) lasts much longer.

## Gotchas

- **It won't show up on USB**: power first (rear port or powered hub), then the cable.
- **It shows up, then disappears a few seconds later**: on Linux, ModemManager may be
  probing it. See [Troubleshooting](../troubleshooting.md#a-radio-disappears-or-flashing-fails-halfway).
- **It reboots or goes blank when a program opens the port**: the serial port's DTR
  and RTS lines are wired to the chip's reset and boot pins, so a program that opens
  the port can reset it, or leave it stopped in its bootloader. If a terminal
  program leaves the board stuck, unplug it and plug it back in.
- **The screen shows MeshCore but nothing is heard**: check the radio preset with
  `dusty radio info`. Every radio in the mesh must use the same settings.
