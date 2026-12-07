# Heltec WiFi LoRa 32 V4 (R8)

The same board as the [Heltec WiFi LoRa 32 V4](heltec-v4.md), with an ESP32-S3R8
chip (8 MB of PSRAM) instead of the ESP32-S3R2 (2 MB). MeshCore builds separate
firmware for the two, so dusty lists them as two boards.

<!-- catalog -->

## How to tell which one you have

Read the marking on the chip: `ESP32-S3R8` or `ESP32-S3R2`. Or let esptool tell you:
when dusty connects to flash, esptool prints a line with `Embedded PSRAM 8MB` (R8)
or `Embedded PSRAM 2MB` (R2). The USB name is the same for both, so dusty can't tell
them apart on its own.

## Everything else

Follow the [Heltec V4 page](heltec-v4.md) with `--board heltec-v4-r8`:

```sh
dusty radio flash --board heltec-v4-r8 --role companion-usb --port /dev/serial/by-id/usb-EXAMPLE-if00
dusty radio config --port /dev/serial/by-id/usb-EXAMPLE-if00 --name BaseStation --preset us --channel dusty
```

The power, ModemManager and watchdog-reset notes on that page apply unchanged.
