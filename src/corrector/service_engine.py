"""The appliance's engine handles: one `Camilla` controller and one `PlaybackService`.

Split out of `remote.py` alongside `service_state.py`, and for the same reason. These are single
shared instances, and every module a split `remote.py` becomes needs the SAME ones -- a second
`PlaybackService` would be a second opinion about what is playing, held by a module nobody thought
to look at. Importing an object binds it by reference, so there is exactly one.

Separate from `service_state.py` because that module deliberately imports nothing from the package
(it is imported by everything) and these two need `camilla` and `playback`. Same rule, one layer up.
"""
from __future__ import annotations

from .camilla import Camilla
from .playback import PlaybackService

CAM = Camilla()


PLAY = PlaybackService(CAM)
