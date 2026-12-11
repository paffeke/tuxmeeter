import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

pytest.importorskip("PySide6.QtCore", exc_type=ImportError)

from tuxmeeter import midi  # noqa: E402


@pytest.fixture
def backend(monkeypatch):
    port = Mock()
    port.get_ports.return_value = ["Midi Through:Midi Through Port-0 14:0",
                                   "X-TOUCH COMPACT:X-TOUCH COMPACT MIDI 2 72:1",
                                   "X-TOUCH COMPACT:X-TOUCH COMPACT MIDI 1 72:0"]
    port.get_message.return_value = None
    output = Mock()
    output.get_ports.return_value = ["X-TOUCH COMPACT:X-TOUCH COMPACT MIDI 1 72:0"]
    alsa = SimpleNamespace(API_LINUX_ALSA=2, MidiIn=Mock(return_value=port), MidiOut=Mock(return_value=output))
    decoder = Mock()
    decoder.side_effect = lambda _, channel, note, velocity: SimpleNamespace(
        bytes=lambda: [0x90 + channel, note, velocity])
    timer = Mock()
    monkeypatch.setitem(sys.modules, "mido", SimpleNamespace(Message=decoder))
    monkeypatch.setitem(sys.modules, "rtmidi", alsa)
    monkeypatch.setattr(midi, "QtCore", SimpleNamespace(QTimer=lambda: timer))
    return alsa, port, output, decoder, timer


def test_hw1_midi_filters_messages_and_releases_port(backend):
    alsa, port, output, decoder, timer = backend
    port.get_message.side_effect = [(bytes([index]), 0) for index in range(7)] + [None]
    decoder.from_bytes.side_effect = [
        SimpleNamespace(type="note_off", channel=0, note=95, velocity=0),
        SimpleNamespace(type="note_on", channel=0, note=95, velocity=0),
        SimpleNamespace(type="note_on", channel=1, note=95, velocity=127),
        SimpleNamespace(type="note_on", channel=0, note=94, velocity=127),
        SimpleNamespace(type="control_change", channel=0),
        ValueError("Invalid MIDI message"),
        SimpleNamespace(type="note_on", channel=0, note=95, velocity=127),
    ]
    press = Mock()
    with midi.hw1_midi_control(press, lambda: False):
        alsa.MidiIn.assert_called_once_with(rtapi=alsa.API_LINUX_ALSA)
        alsa.MidiOut.assert_called_once_with(rtapi=alsa.API_LINUX_ALSA)
        port.open_port.assert_called_once_with(2)
        output.open_port.assert_called_once_with(0)
        timer.start.assert_called_once()
        timer.timeout.connect.call_args.args[0]()
        press.assert_called_once_with()
    timer.stop.assert_called_once()
    port.delete.assert_called_once()
    output.delete.assert_called_once()


@pytest.mark.parametrize("initial_mute", [False, True])
def test_hw1_led_tracks_mute_and_is_reasserted_after_release(backend, initial_mute):
    _, port, output, decoder, timer = backend
    press = Mock()
    muted = initial_mute
    with midi.hw1_midi_control(press, lambda: muted):
        output.send_message.assert_called_once_with([0x90, 95, int(initial_mute)])
        poll = timer.timeout.connect.call_args.args[0]
        muted = not muted
        poll()
        decoder.assert_called_with("note_on", channel=0, note=95, velocity=int(muted))
        output.send_message.assert_called_with([0x90, 95, int(muted)])

        for release in ("note_off", "note_on"):
            output.send_message.reset_mock()
            port.get_message.side_effect = [(bytes([0x80, 95, 0]), 0), None, None]
            decoder.from_bytes.return_value = SimpleNamespace(type=release, channel=0, note=95, velocity=0)
            poll()
            output.send_message.assert_not_called()
            poll()
            output.send_message.assert_called_once_with([0x90, 95, int(muted)])
            press.assert_not_called()


@pytest.mark.parametrize("missing", ["mido", "rtmidi"])
def test_hw1_midi_is_optional(monkeypatch, backend, missing):
    alsa, _, _, _, timer = backend
    monkeypatch.setitem(sys.modules, missing, None)
    with midi.hw1_midi_control(Mock(), lambda: False):
        alsa.MidiIn.assert_not_called()
        alsa.MidiOut.assert_not_called()
        timer.start.assert_not_called()


@pytest.mark.parametrize("failure", ["no-controller", "port-disappeared"])
def test_hw1_midi_unavailable_port_does_not_start_timer(backend, failure):
    _, port, output, _, timer = backend
    output.get_ports.return_value = []
    if failure == "no-controller":
        port.get_ports.return_value = port.get_ports.return_value[:-1]
    else:
        port.open_port.side_effect = OSError("Port disappeared")
    with midi.hw1_midi_control(Mock(), lambda: False):
        assert port.open_port.called is (failure == "port-disappeared")
        timer.start.assert_not_called()
    port.delete.assert_called_once()
    output.delete.assert_called_once()


def test_hw1_midi_input_keeps_working_if_led_send_fails(backend):
    _, port, output, decoder, timer = backend
    output.send_message.side_effect = OSError("Port disappeared")
    port.get_message.side_effect = [(bytes([0x90, 95, 127]), 0), None]
    decoder.from_bytes.return_value = SimpleNamespace(type="note_on", channel=0, note=95, velocity=127)
    press = Mock()
    with midi.hw1_midi_control(press, lambda: True):
        timer.timeout.connect.call_args.args[0]()
        press.assert_called_once_with()
        output.send_message.assert_called_once()
