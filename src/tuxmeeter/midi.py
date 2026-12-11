import re
from contextlib import contextmanager, suppress

from PySide6 import QtCore


def open_xtouch_port(port_type, api):
    port = None
    with suppress(OSError, RuntimeError, ValueError):
        port = port_type(rtapi=api)
        for index, name in enumerate(port.get_ports()):
            if re.fullmatch(r"(?:[^:]+:)?X-TOUCH COMPACT MIDI 1(?: \d+:\d+)?", name):
                port.open_port(index)
                return port
    if port is not None:
        with suppress(OSError, RuntimeError):
            port.delete()
    return None


@contextmanager
def hw1_midi_control(on_press, is_muted):
    try:
        from mido import Message
        from rtmidi import API_LINUX_ALSA, MidiIn, MidiOut
    except (ImportError, OSError):
        yield
        return

    input_port = open_xtouch_port(MidiIn, API_LINUX_ALSA)
    output_port = open_xtouch_port(MidiOut, API_LINUX_ALSA)
    if input_port is None and output_port is None:
        yield
        return

    timer = QtCore.QTimer()
    reading = input_port is not None
    writing = output_port is not None
    last_mute = None
    refresh_led = True

    def sync_led():
        nonlocal last_mute, refresh_led, writing
        if not writing:
            return
        muted = is_muted()
        if refresh_led or last_mute != muted:
            # Hardware testing confirmed note 95 controls this button's LED.
            led = Message("note_on", channel=0, note=95, velocity=1 if muted else 0)
            try:
                output_port.send_message(led.bytes())
            except (OSError, RuntimeError):
                writing = False
            last_mute, refresh_led = muted, False

    # Poll without a native callback so shutdown can close the ALSA port directly.
    def poll():
        nonlocal reading, refresh_led
        sync_led()
        if not reading:
            if not writing:
                timer.stop()
            return
        for _ in range(32):
            try:
                event = input_port.get_message()
            except (OSError, RuntimeError):
                reading = False
                return
            if event is None:
                return
            try:
                msg = Message.from_bytes(event[0])
            except ValueError:
                continue
            if msg.type in ("note_on", "note_off") and msg.channel == 0 and msg.note == 95:
                if msg.type == "note_on" and msg.velocity > 0:
                    on_press()
                else:
                    # The next tick restores the LED after the device's local release feedback.
                    refresh_led = True

    timer.timeout.connect(poll)
    try:
        sync_led()
        timer.start(10)
        yield
    finally:
        timer.stop()
        timer.timeout.disconnect(poll)
        for port in (input_port, output_port):
            if port is not None:
                with suppress(OSError, RuntimeError):
                    port.delete()
