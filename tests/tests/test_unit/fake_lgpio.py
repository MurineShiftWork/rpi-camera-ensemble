"""A fake lgpio module for the TTL receiver tests."""

import sys
import types

import pytest


class FakeLgpio(types.ModuleType):
    """lgpio as it behaves on the Pi: a callback only fires for a line claimed for
    alerts with edge flags, so a line claimed as a plain input reports nothing."""

    RISING_EDGE = 1
    FALLING_EDGE = 2
    BOTH_EDGES = 3
    SET_PULL_UP = 32
    SET_PULL_DOWN = 64

    def __init__(self):
        super().__init__("lgpio")
        self.callbacks = []
        self.alert_claims = {}

    def gpiochip_open(self, chip):
        return 7

    def gpio_claim_input(self, h, pin, l_flags=0):
        self.alert_claims.pop(pin, None)

    def gpio_claim_alert(self, h, pin, e_flags, l_flags=0, notify_handle=None):
        self.alert_claims[pin] = (e_flags, l_flags)

    def gpiochip_close(self, h):
        pass

    def callback(self, h, pin, edge, func):
        def deliver(chip, gpio, level, timestamp):
            e_flags = self.alert_claims.get(pin, (0, 0))[0]
            if e_flags & edge:
                func(chip, gpio, level, timestamp)

        self.callbacks.append(deliver)
        return len(self.callbacks)

    def callback_cancel(self, cb_id):
        pass


def install(monkeypatch: pytest.MonkeyPatch) -> FakeLgpio:
    """Put a fresh fake in place of the lgpio module and return it."""
    fake = FakeLgpio()
    monkeypatch.setitem(sys.modules, "lgpio", fake)
    return fake
