import os
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)

from PySide6 import QtCore  # noqa: E402

from tuxmeeter.config import default_config  # noqa: E402
from tuxmeeter.i18n import tr  # noqa: E402
from tuxmeeter.mixer import Mixer  # noqa: E402
from tuxmeeter.ui.window import MainWindow  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.mark.parametrize("state", ["available", "hidden", "unassigned", "disconnected"])
def test_hw1_mute_action(app, state):
    cfg = default_config()
    cfg["update_check"] = False
    hw1 = cfg["inputs"]["HW1"]
    hw1["enabled"] = state != "hidden"
    hw1["device"] = "" if state == "unassigned" else "test_mic"
    mixer = Mixer(cfg, 48000)
    window = MainWindow(cfg, mixer, SimpleNamespace(defaults={}, running_apps={}))
    try:
        if state != "disconnected":
            window.sources = [("test_mic", "Test microphone")]
        window.build_mixer()
        window.strips.reverse()
        audio = next(action.menu() for action in window.menuBar().actions() if action.text() == tr("&Audio"))
        mute = next(action for action in audio.actions() if action.text() == tr("Toggle mute on HW1"))
        strip = next((strip for strip in window.strips if strip.key == "HW1"), None)
        assert mute.shortcut().toString() == "Ctrl+M"
        assert not mute.autoRepeat()
        assert (strip is None) is (state == "hidden")
        window.save_timer.stop()

        mute.trigger()

        expected = state == "available"
        assert hw1["mute"] is expected
        assert cfg["inputs"]["HW2"]["mute"] is False
        assert mixer.inputs["HW1"].gain_target == (0.0 if expected else 1.0)
        assert window.save_timer.isActive() is expected
        if strip is not None:
            assert strip.mute.isChecked() is expected
        if expected:
            mute.trigger()
            assert not strip.mute.isChecked()
            assert hw1["mute"] is False
            assert mixer.inputs["HW1"].gain_target == 1.0

            window.midi_mute_requested.emit()
            assert hw1["mute"] is False
            QtCore.QCoreApplication.sendPostedEvents(window, QtCore.QEvent.Type.MetaCall)
            assert hw1["mute"] is True
            assert strip.mute.isChecked()
            strip.mute.click()
            assert hw1["mute"] is False
            assert mixer.inputs["HW1"].gain_target == 1.0
    finally:
        window.save_timer.stop()
        window.meter_timer.stop()
        window.status_timer.stop()
        window.close()
