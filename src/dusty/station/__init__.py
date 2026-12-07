"""The base station: radio <-> relay, with the loop guards and transmit limits.

- :class:`StationCore` (``core``): the policy. Synchronous, no I/O, clock injected;
  the simulator drives it directly on a virtual clock.
- :class:`Station` (``runner``): runs the core on real time with a Radio and a Bus.
- ``store``: transmitted ids (SQLite or memory); ``limits``: token bucket and airtime
  window; ``state``: the status file ``dusty station status`` reads.

Design and API: docs/design/station.md. Importing this package never imports
``meshcore`` or ``paho``.
"""

from .actions import Action, Publish, RequestReadings, Transmit
from .core import Drop, QueuedDownlink, StationCore, same_on_air, transmit_slot
from .limits import AirtimeWindow, TokenBucket
from .runner import LocalBus, Station
from .state import read_state, state_path, write_state
from .store import MemoryStore, SqliteStore, TxRecord, TxStore

__all__ = [
    "Action", "AirtimeWindow", "Drop", "LocalBus", "MemoryStore", "Publish", "QueuedDownlink",
    "RequestReadings", "SqliteStore", "Station", "StationCore", "TokenBucket", "Transmit", "TxRecord",
    "TxStore", "read_state", "same_on_air", "state_path", "transmit_slot", "write_state",
]
