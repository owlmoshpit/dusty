"""Simulated meshes, no hardware (owner: T4). Design: docs/design/sim.md.

- :class:`SimAir` (``air``): the air of one mesh: delay, loss, repeaters, airtime.
- :class:`SimRadio` (``radio``): the ``Radio`` interface on a ``SimAir``; also a
  handheld that a simulated person types on.
- :class:`SimWorld` (``world``): N meshes, real ``StationCore``s, an
  ``InMemoryBroker`` with the reference ACL, a forwarder, a virtual clock.
- :class:`LoopbackForwarder` (``forwarder``): the public demo forwarder. Not a relay.
- ``demo``: ``dusty sim demo``. ``live`` and ``control``: ``dusty sim up/say/down``.

Importing this package never imports ``meshcore`` or ``paho``.
"""

from .air import MeshSettings, SimAir
from .clock import T0, RealTimeScheduler, VirtualClock, run_now
from .forwarder import DEFAULT_SUBSCRIPTIONS, Forward, Forwarder, ForwarderAgent, LoopbackForwarder
from .radio import DEFAULT_CHANNELS, SimRadio
from .timeline import Event, Timeline, describe
from .world import SimMesh, SimStation, SimWorld

__all__ = [
    "DEFAULT_CHANNELS", "DEFAULT_SUBSCRIPTIONS", "Event", "Forward", "Forwarder", "ForwarderAgent",
    "LoopbackForwarder", "MeshSettings", "RealTimeScheduler", "SimAir", "SimMesh", "SimRadio",
    "SimStation", "SimWorld", "T0", "Timeline", "VirtualClock", "describe", "run_now",
]
