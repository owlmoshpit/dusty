# owner: T5
"""Flashing and configuring MeshCore radios over USB serial.

Modules:
- ``ports``: find serial ports and decide whether dusty may touch one. Nothing here
  opens a device: it reads ``/dev/serial/by-id`` links, sysfs and ``/proc``.
- ``firmware``: download a locked firmware file into the cache and verify it.
- ``flash``: build the esptool / adafruit-nrfutil commands, and run them on request.
- ``presets``: radio presets (``us``).
- ``companion``: configure or read a companion radio through the ``meshcore`` library.
- ``console``: configure or read a repeater through its USB text console.
- ``doctor``: machine checks for ``dusty doctor``.
- ``wizard``: the ``dusty setup`` flow.

Every entry point that opens a port calls :func:`ports.check_port` first. It refuses
ports that are protected (``DUSTY_PROTECTED_PORTS`` or ``protected_ports`` in
``~/.config/dusty/radio.toml``) or that another process has open.
"""
