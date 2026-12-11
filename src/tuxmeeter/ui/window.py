import html
import os
import threading
from pathlib import Path

from PySide6 import QtCore, QtGui, QtWidgets

from .. import __version__, desktop_entry
from ..config import BUFFER_SIZES, channel_cfg, is_enabled, save_config
from ..constants import APP_NAME, HW_BUSES, HW_INPUTS, NODE_PREFIX, VIRT_BUSES, VIRT_INPUTS, virt_desc, virt_node
from ..i18n import available_languages, tr
from ..labels import channel_name, labeled
from ..pipewire import get_default, list_nodes
from ..presets import PresetError, export_settings, import_settings
from ..voicemeeter import VoicemeeterError, import_voicemeeter
from .channels_dialog import ChannelsDialog
from .files import ask_open, ask_save
from .icons import SECTION_ICONS, icon, pixmap
from .locate import install_path, reveal, show_location_label
from .strip import Strip
from .style import COLORS, apply_theme, section_color
from .update import Updater

ICON_PATH = Path(__file__).resolve().parent.parent / "resources" / "icon.png"
REPO_URL = "https://github.com/newtox/tuxmeeter"
MIN_WIDTH = 420
MIN_FIT_WIDTH = 640
DEFAULT_HEIGHT = 760


class DeviceScan(QtCore.QObject):
    done = QtCore.Signal(object, object, str)

    def __init__(self):
        super().__init__()
        self.running = False

    def start(self):
        self.running = True
        threading.Thread(target=self.work, daemon=True).start()

    def work(self):
        try:
            nodes = list_nodes()
            defaults = {kind: get_default(kind) for kind in ("sink", "source")}
            result = (nodes, defaults, "")
        except (RuntimeError, ValueError, OSError) as e:
            result = (None, None, str(e) or e.__class__.__name__)
        self.running = False
        self.done.emit(*result)


class MainWindow(QtWidgets.QMainWindow):
    midi_mute_requested = QtCore.Signal()

    def __init__(self, cfg, engine, linker, devices=None):
        super().__init__()
        self.midi_mute_requested.connect(self.toggle_hw1_mute, QtCore.Qt.ConnectionType.QueuedConnection)
        self.cfg, self.engine, self.linker, self.devices = cfg, engine, linker, devices
        self.status_note = ""
        self.restart_requested = False
        self.update_path = None
        self.updater = Updater(self)
        self.tray = None
        self.fitted = False
        self.reload_state = ""
        self.seen_defaults = {}
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(QtGui.QIcon(str(ICON_PATH)))
        self.setMinimumWidth(MIN_WIDTH)

        self.save_timer = QtCore.QTimer(self)
        self.save_timer.setSingleShot(True)
        self.save_timer.setInterval(400)
        self.save_timer.timeout.connect(lambda: save_config(self.cfg))

        self.scan = DeviceScan()
        self.scan.done.connect(self.on_scan_done)
        self.spin_angle = 0
        self.spin_timer = QtCore.QTimer(self)
        self.spin_timer.setInterval(60)
        self.spin_timer.timeout.connect(self.spin)
        self.reset_timer = QtCore.QTimer(self)
        self.reset_timer.setSingleShot(True)
        self.reset_timer.setInterval(3000)
        self.reset_timer.timeout.connect(self.reset_reload_button)

        central = QtWidgets.QWidget()
        self.setCentralWidget(central)
        root = QtWidgets.QVBoxLayout(central)
        root.setContentsMargins(12, 6, 12, 4)
        root.setSpacing(0)
        self.strips = []
        self.sources, self.sinks = [], []
        self.scroll = QtWidgets.QScrollArea()
        self.scroll.setWidgetResizable(True)
        root.addWidget(self.scroll, 1)

        self.build_toolbar()
        self.build_statusbar()
        self.build_menu()
        self.build_mixer()
        self.apply_icons()
        size = cfg.get("window")
        if size:
            self.resize(*size)
        else:
            self.resize(self.content_width(), DEFAULT_HEIGHT)
            self.fitted = True

        app = QtWidgets.QApplication.instance()
        if app is not None and hasattr(app.styleHints(), "colorSchemeChanged"):
            app.styleHints().colorSchemeChanged.connect(self.on_color_scheme)

        self.meter_timer = QtCore.QTimer(self)
        self.meter_timer.timeout.connect(self.tick)
        self.meter_timer.start(33)
        self.status_timer = QtCore.QTimer(self)
        self.status_timer.timeout.connect(self.update_status)
        self.status_timer.start(1000)
        if cfg["update_check"]:
            QtCore.QTimer.singleShot(8000, lambda: self.updater.check_now(manual=False))

    def build_toolbar(self):
        bar = QtWidgets.QToolBar(tr("Toolbar"))
        bar.setObjectName("toolbar")
        bar.setMovable(False)
        bar.setFloatable(False)
        bar.setIconSize(QtCore.QSize(18, 18))
        bar.setToolButtonStyle(QtCore.Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        bar.toggleViewAction().setVisible(False)
        self.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.NoContextMenu)
        self.addToolBar(bar)
        self.reload_action = QtGui.QAction(tr("Reload devices"), self)
        self.reload_action.setShortcut(QtGui.QKeySequence("F5"))
        self.reload_action.triggered.connect(self.refresh_devices)
        bar.addAction(self.reload_action)
        self.reload_btn = bar.widgetForAction(self.reload_action)
        self.reload_btn.setObjectName("reload")
        self.channels_action = QtGui.QAction(tr("Channels …"), self)
        self.channels_action.setShortcut(QtGui.QKeySequence("Ctrl+K"))
        self.channels_action.triggered.connect(self.open_channels)
        bar.addAction(self.channels_action)
        self.import_vm_action = QtGui.QAction(tr("Import Voicemeeter settings …"), self)
        self.import_vm_action.triggered.connect(self.import_voicemeeter)
        bar.addSeparator()
        bar.addWidget(self.build_monitor_controls())
        self.toolbar = bar

    def build_statusbar(self):
        bar = self.statusBar()
        bar.setSizeGripEnabled(True)
        self.note_label = QtWidgets.QLabel()
        self.note_label.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Preferred)
        self.note_label.setTextFormat(QtCore.Qt.TextFormat.RichText)
        self.status = QtWidgets.QLabel()
        bar.addWidget(self.note_label, 1)
        bar.addPermanentWidget(self.status)
        self.hint = tr("Assign programs to a virtual input with <b>Apps …</b> · pick <b>TuxMeeter-B1–B3</b> as the "
                       "microphone in Discord/OBS · double-click a fader to reset it to 0 dB")
        self.note_label.setText(self.hint)

    def build_menu(self):
        bar = self.menuBar()
        self.menu_icons = [(self.channels_action, "channels"), (self.import_vm_action, "voicemeeter")]
        mark = self.mark_icon
        file_menu = bar.addMenu(tr("&File"))
        mark(file_menu.addAction(tr("Import settings …"), self.import_settings), "import")
        mark(file_menu.addAction(tr("Export settings …"), self.export_settings), "export")
        file_menu.addAction(self.import_vm_action)
        file_menu.addSeparator()
        if os.environ.get("APPIMAGE"):
            mark(file_menu.addAction(tr("Add to application menu"), self.add_to_app_menu), "menu_add")
            mark(file_menu.addAction(tr("Remove from application menu"), self.remove_from_app_menu), "menu_remove")
            file_menu.addSeparator()
        self.autostart_action = file_menu.addAction(tr("Start at login"))
        self.autostart_action.setCheckable(True)
        self.autostart_action.setChecked(desktop_entry.autostart_enabled())
        self.autostart_action.toggled.connect(self.set_autostart)
        file_menu.addSeparator()
        quit_action = mark(file_menu.addAction(tr("Quit"), self.quit_app), "quit")
        quit_action.setShortcut(QtGui.QKeySequence("Ctrl+Q"))

        audio = bar.addMenu(tr("&Audio"))
        audio.addAction(self.reload_action)
        audio.addAction(self.channels_action)
        audio.addSeparator()
        mute_hw1 = audio.addAction(tr("Toggle mute on HW1"), self.toggle_hw1_mute)
        mute_hw1.setShortcut(QtGui.QKeySequence("Ctrl+M"))
        mute_hw1.setAutoRepeat(False)
        mute_monitor = mark(audio.addAction(tr("Stop listening on all channels"), self.stop_monitoring),
                            "headphones_off")
        mute_monitor.setShortcut(QtGui.QKeySequence("Ctrl+L"))
        clear_solo = mark(audio.addAction(tr("Turn off solo on all channels"), self.clear_solo), "solo_off")
        clear_solo.setShortcut(QtGui.QKeySequence("Ctrl+Shift+S"))
        audio.addSeparator()
        buffer_menu = audio.addMenu(tr("Buffer size"))
        mark(buffer_menu.menuAction(), "buffer")
        buffer_group = QtGui.QActionGroup(self)
        for size in BUFFER_SIZES:
            label = tr("Automatic (set by other apps)") if not size else tr(
                "{n} samples (~{ms} ms)", n=size, ms=round(size / 48))
            action = buffer_menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(self.cfg["buffer"] == size)
            action.triggered.connect(lambda _c=False, s=size: self.set_buffer(s))
            buffer_group.addAction(action)

        view = bar.addMenu(tr("&View"))
        theme_menu = view.addMenu(tr("Theme"))
        mark(theme_menu.menuAction(), "theme")
        theme_group = QtGui.QActionGroup(self)
        for key, label in (("dark", tr("Dark")), ("light", tr("Light")), ("system", tr("System"))):
            action = theme_menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(self.cfg["theme"] == key)
            action.triggered.connect(lambda _c=False, k=key: self.set_theme(k))
            theme_group.addAction(action)
        lang_menu = view.addMenu(tr("Language"))
        mark(lang_menu.menuAction(), "language")
        group = QtGui.QActionGroup(self)
        for code, label in available_languages().items():
            action = lang_menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(self.cfg["language"] == code)
            action.triggered.connect(lambda _c=False, c=code: self.set_language(c))
            group.addAction(action)
        view.addSeparator()
        fit = mark(view.addAction(tr("Fit window to channels"), self.fit_to_channels), "fit")
        fit.setShortcut(QtGui.QKeySequence("Ctrl+0"))
        view.addSeparator()
        tray_action = view.addAction(tr("Minimize to tray on close"))
        tray_action.setCheckable(True)
        tray_action.setChecked(self.cfg["close_to_tray"])
        tray_action.toggled.connect(self.set_close_to_tray)
        tray_action.setEnabled(QtWidgets.QSystemTrayIcon.isSystemTrayAvailable())

        help_menu = bar.addMenu(tr("&Help"))
        mark(help_menu.addAction(tr("Project on GitHub"),
                                 lambda: QtGui.QDesktopServices.openUrl(QtCore.QUrl(REPO_URL))), "github")
        mark(help_menu.addAction(show_location_label(), self.show_location), "folder")
        help_menu.addSeparator()
        mark(help_menu.addAction(tr("Check for updates …"), lambda: self.updater.check_now(manual=True)), "update")
        auto = help_menu.addAction(tr("Check for updates at start"))
        auto.setCheckable(True)
        auto.setChecked(self.cfg["update_check"])
        auto.toggled.connect(self.set_update_check)
        help_menu.addSeparator()
        mark(help_menu.addAction(tr("About {app}", app=APP_NAME), self.show_about), "info")

    def mark_icon(self, action, name):
        self.menu_icons.append((action, name))
        return action

    def show_location(self):
        path = install_path()
        if not reveal(path):
            QtWidgets.QMessageBox.information(self, APP_NAME, str(path))

    def apply_icons(self):
        for action, name in self.menu_icons:
            action.setIcon(icon(name))
        self.monitor_icon.setPixmap(pixmap("headphones", COLORS["accent2"], 16))
        self.set_reload_state(self.reload_state)
        if not self.spin_timer.isActive():
            self.paint_reload_icon()

    def set_update_check(self, on):
        self.cfg["update_check"] = on
        self.schedule_save()

    def show_about(self):
        QtWidgets.QMessageBox.about(
            self, tr("About {app}", app=APP_NAME),
            f"<h3>{APP_NAME} {__version__}</h3>"
            f"<p>{tr('Voicemeeter-style mixer for Linux with virtual inputs and outputs, EQ and effects.')}</p>"
            f'<p><a href="{REPO_URL}">{REPO_URL}</a></p>'
            f"<p>{tr('Unofficial project, not affiliated with VB-Audio.')}</p>",
        )

    def set_theme(self, name):
        self.cfg["theme"] = name
        self.schedule_save()
        self.restyle()

    def on_color_scheme(self, _scheme):
        if self.cfg["theme"] == "system":
            self.restyle()

    def restyle(self):
        apply_theme(QtWidgets.QApplication.instance(), self.cfg["theme"])
        self.build_mixer()
        self.apply_icons()
        if self.tray is not None:
            self.tray.setIcon(self.windowIcon())
            self.tray.apply_icons()

    def content_width(self):
        holder = self.scroll.widget()
        margins = self.centralWidget().layout().contentsMargins()
        width = holder.sizeHint().width() + 2 * self.scroll.frameWidth() + margins.left() + margins.right()
        return max(width, MIN_FIT_WIDTH)

    def update_limits(self):
        holder = self.scroll.widget()
        bar = self.scroll.horizontalScrollBar().sizeHint().height()
        self.scroll.setMinimumHeight(holder.minimumSizeHint().height() + 2 * self.scroll.frameWidth() + bar)
        self.setMaximumWidth(max(self.content_width(), MIN_WIDTH))

    def fit_to_channels(self):
        if self.isMaximized() or self.isFullScreen():
            self.showNormal()
        self.resize(self.content_width(), self.height())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.isVisible() and not (self.isMaximized() or self.isFullScreen()):
            size = [self.width(), self.height()]
            if self.cfg.get("window") != size:
                self.cfg["window"] = size
                self.schedule_save()

    def showEvent(self, event):
        super().showEvent(event)
        QtCore.QTimer.singleShot(0, self.update_limits)

    def sync_solo(self):
        solo = any(ch.get("solo") and ch.get("enabled", True) for ch in self.cfg["inputs"].values())
        for strip in self.strips:
            if strip.solo_btn is not None:
                strip.show_silenced(solo and not strip.cfg.get("solo"))

    def clear_solo(self):
        for strip in self.strips:
            if strip.solo_btn is not None:
                strip.solo_btn.blockSignals(True)
                strip.solo_btn.setChecked(False)
                strip.solo_btn.blockSignals(False)
        for ch in self.cfg["inputs"].values():
            ch["solo"] = False
        self.sync_solo()
        self.status_note = tr("Solo is off on all channels")
        self.changed()

    @QtCore.Slot()
    def toggle_hw1_mute(self):
        strip = next((strip for strip in self.strips if strip.key == "HW1"), None)
        if strip is not None and any(name == strip.cfg["device"] for name, _ in self.sources):
            strip.mute.toggle()

    def stop_monitoring(self):
        for strip in self.strips:
            if strip.monitor_btn is not None:
                strip.monitor_btn.setChecked(False)
        for group in ("inputs", "buses"):
            for ch in self.cfg[group].values():
                ch["monitor"] = False
        self.status_note = tr("Listening is off on all channels")
        self.changed()

    def import_settings(self):
        path = ask_open(self, tr("Import settings"), tr("TuxMeeter settings (*.json);;All files (*)"))
        if not path:
            return
        try:
            new = import_settings(path)
        except (OSError, PresetError) as e:
            QtWidgets.QMessageBox.warning(self, tr("Import settings"), tr("Could not import: {error}", error=e))
            return
        answer = QtWidgets.QMessageBox.question(
            self, tr("Import settings"),
            tr("This replaces all channels, routing, EQs and effects. TuxMeeter restarts afterwards. Continue?"))
        if answer != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        self.apply_imported(new)

    def apply_imported(self, new):
        new["language"] = self.cfg["language"]
        for key in ("menu_entry_asked", "theme", "window", "defaults"):
            new[key] = self.cfg.get(key)
        self.cfg.clear()
        self.cfg.update(new)
        save_config(self.cfg)
        self.restart_requested = True
        QtWidgets.QApplication.quit()

    def import_voicemeeter(self):
        title = tr("Import Voicemeeter settings")
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, title, str(Path.home()), tr("Voicemeeter settings (*.xml);;All files (*)"))
        if not path:
            return
        try:
            sources, sinks = list_nodes()
        except (RuntimeError, ValueError):
            sources, sinks = [], []
        try:
            result = import_voicemeeter(path, sources, sinks)
        except (OSError, VoicemeeterError) as e:
            QtWidgets.QMessageBox.warning(self, title, tr("Could not import: {error}", error=e))
            return
        lines = [f"• {note}" for note in result.notes]
        if result.unmatched:
            lines.append("")
            lines.append(tr("No matching Linux device found for:"))
            lines += [f"• {name}" for name in result.unmatched]
            lines.append(tr("Pick these devices in the mixer after the restart."))
        box = QtWidgets.QMessageBox(self)
        box.setWindowTitle(title)
        box.setIcon(QtWidgets.QMessageBox.Icon.Question)
        box.setText(
            tr("This replaces all channels, routing, EQs and effects. TuxMeeter restarts afterwards. Continue?"))
        box.setInformativeText("\n".join(lines))
        box.setStandardButtons(QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.Cancel)
        if box.exec() == QtWidgets.QMessageBox.StandardButton.Yes:
            self.apply_imported(result.cfg)

    def export_settings(self):
        path = ask_save(self, tr("Export settings"), tr("TuxMeeter settings (*.json)"), "tuxmeeter-settings")
        if not path:
            return
        try:
            export_settings(self.cfg, path)
        except OSError as e:
            QtWidgets.QMessageBox.warning(self, tr("Export settings"), tr("Could not export: {error}", error=e))

    def add_to_app_menu(self):
        try:
            desktop_entry.install(os.environ["APPIMAGE"], ICON_PATH)
        except (OSError, KeyError) as e:
            QtWidgets.QMessageBox.warning(self, APP_NAME, tr("Could not create the menu entry: {error}", error=e))
            return
        QtWidgets.QMessageBox.information(
            self, APP_NAME,
            tr("{app} is now in your application menu. If you move the AppImage, add it again.", app=APP_NAME),
        )

    def remove_from_app_menu(self):
        desktop_entry.remove()
        self.status_note = tr("Menu entry removed.")

    def offer_app_menu(self):
        appimage = os.environ.get("APPIMAGE")
        if not appimage or self.cfg["menu_entry_asked"] or desktop_entry.is_installed(appimage):
            return
        self.cfg["menu_entry_asked"] = True
        save_config(self.cfg)
        answer = QtWidgets.QMessageBox.question(self, APP_NAME, tr("Add {app} to your application menu?", app=APP_NAME))
        if answer == QtWidgets.QMessageBox.StandardButton.Yes:
            self.add_to_app_menu()

    def set_buffer(self, size):
        if size == self.cfg["buffer"]:
            return
        self.cfg["buffer"] = size
        save_config(self.cfg)
        answer = QtWidgets.QMessageBox.question(
            self, APP_NAME, tr("The buffer size changes after a restart. Restart now?"))
        if answer == QtWidgets.QMessageBox.StandardButton.Yes:
            self.restart_requested = True
            QtWidgets.QApplication.quit()

    def set_language(self, code):
        if code == self.cfg["language"]:
            return
        self.cfg["language"] = code
        save_config(self.cfg)
        answer = QtWidgets.QMessageBox.question(
            self, APP_NAME, tr("The language will change after a restart. Restart now?"))
        if answer == QtWidgets.QMessageBox.StandardButton.Yes:
            self.restart_requested = True
            QtWidgets.QApplication.quit()

    def build_monitor_controls(self):
        box = QtWidgets.QFrame()
        box.setObjectName("monitorBox")
        box.setSizePolicy(QtWidgets.QSizePolicy.Policy.Maximum, QtWidgets.QSizePolicy.Policy.Fixed)
        h = QtWidgets.QHBoxLayout(box)
        h.setContentsMargins(10, 2, 10, 2)
        h.setSpacing(8)
        self.monitor_icon = QtWidgets.QLabel()
        label = QtWidgets.QLabel(tr("Listen on"))
        tip = tr("Channels with the headphone button switched on are played on this output so you can hear yourself")
        for w in (self.monitor_icon, label):
            w.setToolTip(tip)
        self.monitor_combo = QtWidgets.QComboBox()
        self.monitor_combo.setFixedHeight(28)
        self.monitor_combo.setMinimumContentsLength(12)
        self.monitor_combo.currentIndexChanged.connect(self.on_monitor_bus)
        self.monitor_slider = QtWidgets.QSlider(QtCore.Qt.Orientation.Horizontal)
        self.monitor_slider.setRange(-400, 60)
        self.monitor_slider.setFixedWidth(140)
        self.monitor_slider.setValue(round(self.cfg["monitor"]["gain_db"] * 10))
        self.monitor_slider.valueChanged.connect(self.on_monitor_gain)
        self.monitor_label = QtWidgets.QLabel()
        self.monitor_label.setObjectName("gain")
        self.monitor_label.setMinimumWidth(64)
        self.on_monitor_gain(self.monitor_slider.value())
        for w in (self.monitor_icon, label, self.monitor_combo, self.monitor_slider, self.monitor_label):
            h.addWidget(w)
        return box

    def fill_monitor_combo(self):
        self.monitor_combo.blockSignals(True)
        self.monitor_combo.clear()
        for bus in HW_BUSES:
            if self.is_enabled(bus):
                self.monitor_combo.addItem(labeled(self.cfg["buses"][bus], bus), bus)
        index = self.monitor_combo.findData(self.cfg["monitor"]["bus"])
        if index < 0 and self.monitor_combo.count():
            index = 0
            self.cfg["monitor"]["bus"] = self.monitor_combo.itemData(0)
        self.monitor_combo.setCurrentIndex(index)
        self.monitor_combo.blockSignals(False)

    def on_monitor_bus(self, _):
        bus = self.monitor_combo.currentData()
        if bus:
            self.cfg["monitor"]["bus"] = bus
            for strip in self.strips:
                strip.sync_monitor_tooltip()
            self.changed()

    def on_monitor_gain(self, value):
        self.cfg["monitor"]["gain_db"] = value / 10
        self.monitor_label.setText(f"{value / 10:+.1f} dB")
        self.changed()

    def set_autostart(self, on):
        try:
            if on:
                desktop_entry.enable_autostart()
            else:
                desktop_entry.disable_autostart()
        except OSError as e:
            QtWidgets.QMessageBox.warning(self, APP_NAME, tr("Could not change the autostart: {error}", error=e))
        enabled = desktop_entry.autostart_enabled()
        self.autostart_action.blockSignals(True)
        self.autostart_action.setChecked(enabled)
        self.autostart_action.blockSignals(False)
        self.status_note = tr("Starts at login, hidden in the tray") if enabled else tr("No longer starts at login")

    def set_close_to_tray(self, on):
        self.cfg["close_to_tray"] = on
        self.schedule_save()

    def show_window(self):
        self.show()
        self.setWindowState(self.windowState() & ~QtCore.Qt.WindowState.WindowMinimized)
        self.raise_()
        self.activateWindow()
        self.updater.show_pending()

    def quit_app(self):
        QtWidgets.QApplication.quit()

    def closeEvent(self, event):
        if self.tray is not None and self.cfg["close_to_tray"]:
            event.ignore()
            self.hide()
            if not self.cfg["tray_hint_shown"]:
                self.cfg["tray_hint_shown"] = True
                self.schedule_save()
                self.tray.notify(tr("TuxMeeter keeps running in the tray. Quit it from the tray menu."))
            return
        event.accept()
        QtWidgets.QApplication.quit()

    def is_enabled(self, key):
        return is_enabled(self.cfg, key)

    def build_mixer(self):
        for strip in self.strips:
            for dialog in (strip.eq_dialog, strip.fx_dialog):
                if dialog is not None:
                    dialog.close()
                    dialog.deleteLater()
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(10)
        self.strips = []
        sections = [
            (tr("HARDWARE INPUTS"), HW_INPUTS, "hw_in"),
            (tr("VIRTUAL INPUTS"), VIRT_INPUTS, "virt_in"),
            (tr("HARDWARE OUTPUTS"), HW_BUSES, "hw_bus"),
            (tr("VIRTUAL OUTPUTS"), VIRT_BUSES, "virt_bus"),
        ]
        first = True
        for title, keys, kind in sections:
            keys = [k for k in keys if self.is_enabled(k)]
            if not keys:
                continue
            if not first:
                sep = QtWidgets.QFrame()
                sep.setObjectName("sep")
                sep.setFixedWidth(2)
                row.addWidget(sep)
            first = False
            col = QtWidgets.QVBoxLayout()
            col.addLayout(self.section_label(title, kind))
            strips_row = QtWidgets.QHBoxLayout()
            strips_row.setSpacing(8)
            for key in keys:
                strip = Strip(self, key, kind)
                strip.set_devices(self.sources if kind == "hw_in" else self.sinks)
                self.strips.append(strip)
                strips_row.addWidget(strip)
            col.addLayout(strips_row, 1)
            row.addLayout(col)
        if first:
            empty = QtWidgets.QLabel(tr("All channels are hidden. Show them again under Audio → Channels …"))
            empty.setObjectName("sub")
            row.addWidget(empty)
        row.addStretch(1)
        holder = QtWidgets.QWidget()
        holder.setLayout(row)
        self.scroll.setWidget(holder)
        self.fill_monitor_combo()
        self.sync_solo()
        self.update_live()
        self.update_limits()

    def section_label(self, title, kind):
        color = section_color(kind)
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(6)
        row.setContentsMargins(4, 0, 0, 0)
        glyph = QtWidgets.QLabel()
        glyph.setPixmap(pixmap(SECTION_ICONS[kind], color, 15))
        label = QtWidgets.QLabel(title)
        label.setObjectName("section")
        label.setStyleSheet(f"color: {color};")
        row.addWidget(glyph)
        row.addWidget(label)
        row.addStretch(1)
        return row

    def open_channels(self):
        ChannelsDialog(self).exec()

    def set_channel_enabled(self, key, on):
        if self.is_enabled(key) == on:
            return
        if self.devices is not None and key in VIRT_INPUTS + VIRT_BUSES:
            try:
                self.devices.set_enabled(key, on)
            except RuntimeError as e:
                QtWidgets.QMessageBox.warning(self, APP_NAME, tr("Could not change {key}: {error}", key=key, error=e))
                return
        fitted = self.width() >= self.content_width() - 4
        channel_cfg(self.cfg, key)["enabled"] = on
        self.build_mixer()
        self.changed(relink=True)
        if fitted:
            QtCore.QTimer.singleShot(0, self.fit_to_channels)

    def refresh_devices(self):
        if self.scan.running:
            return
        self.reset_timer.stop()
        self.reload_action.setEnabled(False)
        self.set_reload_state("busy")
        self.reload_action.setText(tr("Searching for devices …"))
        self.spin_angle = 0
        self.spin()
        self.spin_timer.start()
        self.scan.start()

    def spin(self):
        self.paint_reload_icon(self.spin_angle)
        self.spin_angle = (self.spin_angle + 30) % 360

    def paint_reload_icon(self, angle=None):
        colors = {"busy": COLORS["accent2"], "ok": COLORS["green"], "error": COLORS["danger"]}
        color = colors.get(self.reload_state, COLORS["text"])
        if angle is not None:
            glyph = QtGui.QIcon(pixmap("reload", color, 18, angle))
        else:
            glyph = icon({"ok": "check", "error": "error"}.get(self.reload_state, "reload"), color)
        self.reload_action.setIcon(glyph)

    def set_reload_state(self, state):
        self.reload_state = state
        self.reload_btn.setProperty("state", state)
        self.reload_btn.style().unpolish(self.reload_btn)
        self.reload_btn.style().polish(self.reload_btn)

    def on_scan_done(self, nodes, defaults, error):
        self.spin_timer.stop()
        self.reload_action.setEnabled(True)
        if error:
            self.reload_action.setText(tr("Reload failed"))
            self.reload_action.setToolTip(error)
            self.set_reload_state("error")
            self.paint_reload_icon()
            self.status_note = tr("Error: {error}", error=error)
            self.reset_timer.start()
            return
        sources, sinks = nodes
        before = {n for n, _ in self.sources + self.sinks}
        after = {n: d for n, d in sources + sinks}
        added = [after[n] for n in after if n not in before] if before else []
        removed = [n for n in before if n not in after]
        self.sources, self.sinks = sources, sinks
        self.linker.defaults.update(defaults)
        for strip in self.strips:
            strip.set_devices(sources if strip.kind == "hw_in" else sinks)
        self.reload_action.setText(tr("{inputs} inputs, {outputs} outputs found",
                                      inputs=len(sources), outputs=len(sinks)))
        names = {n: d for n, d in sources + sinks}

        def label(kind):
            node = defaults.get(kind) or ""
            if node.startswith(NODE_PREFIX):
                return virt_desc(node[len(NODE_PREFIX):].upper())
            return names.get(node, node or "–")

        default_lines = [tr("Default output: {name}", name=label("sink")),
                         tr("Default input: {name}", name=label("source"))]
        self.reload_action.setToolTip("\n".join(default_lines))
        self.set_reload_state("ok")
        self.paint_reload_icon()
        notes = []
        if added:
            notes.append(tr("New: {names}", names=", ".join(added)))
        if removed:
            notes.append(tr("Gone: {names}", names=", ".join(removed)))
        self.status_note = " · ".join(notes)
        self.update_live()
        self.linker.poke()
        self.reset_timer.start()

    def reset_reload_button(self):
        self.reload_action.setText(tr("Reload devices"))
        self.set_reload_state("")
        self.paint_reload_icon()

    def update_live(self):
        defaults = dict(self.linker.defaults)
        self.remember_defaults(defaults)
        for strip in self.strips:
            strip.update_live(defaults)

    def remember_defaults(self, defaults):
        for kind, keys in (("sink", VIRT_INPUTS), ("source", VIRT_BUSES)):
            name = defaults.get(kind, "")
            if not name or name == self.seen_defaults.get(kind):
                continue
            first = kind not in self.seen_defaults
            self.seen_defaults[kind] = name
            key = next((k for k in keys if virt_node(k) == name), None)
            if first and key is None:
                continue
            if self.cfg["defaults"].get(kind) != key:
                self.cfg["defaults"][kind] = key
                self.schedule_save()

    def app_owner(self, key):
        for k in VIRT_INPUTS:
            if key in self.cfg["inputs"][k]["apps"]:
                return k
        return None

    def assign_app(self, key, target):
        for k in VIRT_INPUTS:
            apps = self.cfg["inputs"][k]["apps"]
            if key in apps and k != target:
                apps.remove(key)
        if target and key not in self.cfg["inputs"][target]["apps"]:
            self.cfg["inputs"][target]["apps"].append(key)
        if not target:
            self.linker.released.add(key)
        for strip in self.strips:
            if strip.kind == "virt_in":
                strip.sync_apps_label()
        self.changed(relink=True)

    def refresh_tooltips(self):
        for strip in self.strips:
            if strip.is_input:
                for btn in strip.findChildren(QtWidgets.QPushButton, "route"):
                    btn.setToolTip(f"→ {channel_name(self.cfg['buses'][btn.text()], btn.text())}")
            strip.sync_monitor_tooltip()
        self.fill_monitor_combo()

    def changed(self, relink=False):
        self.save_timer.start()
        if relink:
            self.linker.poke()

    def schedule_save(self):
        self.save_timer.start()

    def tick(self):
        for strip in self.strips:
            strip.tick()

    def update_status(self):
        self.update_live()
        c = self.engine.client
        try:
            load = c.cpu_load()
        except Exception:
            load = 0.0
        parts = [f"{self.engine.fs} Hz", tr("Buffer {n}", n=c.blocksize), f"DSP {load:.0f} %",
                 f"Xruns {self.engine.xruns}"]
        self.status.setText("  ·  ".join(parts))
        if self.linker.error:
            text = tr("Connection error: {error}", error=self.linker.error)
            note = f'<span style="color:{COLORS["danger"]}">{html.escape(text)}</span>'
        elif self.status_note:
            note = html.escape(self.status_note)
        else:
            note = self.hint
        self.note_label.setText(note)
        self.note_label.setToolTip(QtGui.QTextDocumentFragment.fromHtml(note).toPlainText())
