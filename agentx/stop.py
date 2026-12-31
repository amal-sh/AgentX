"""Emergency stop: Ctrl+Alt+Q from anywhere in Windows."""
from __future__ import annotations

import threading

from . import hotkey

HOTKEY = "Ctrl+Alt+Q"


class EmergencyStop:
    """Once pressed, no action runs until reset() is called."""

    def __init__(self):
        self._event = threading.Event()
        self.listening = False

    def press(self) -> None:
        self._event.set()

    def reset(self) -> None:
        self._event.clear()

    @property
    def pressed(self) -> bool:
        return self._event.is_set()

    def listen(self) -> bool:
        """Start watching for the hotkey. False if Windows wouldn't give it to us."""
        self.listening = hotkey.listen("Q", self.press)
        return self.listening
