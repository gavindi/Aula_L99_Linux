"""Clock and CPU/GPU load over the 2.4G dongle, and what stays cable-only."""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pytest

pytest.importorskip("PySide6")

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, Signal  # noqa: E402

import aula_l99_gui.keyboard_tab as keyboard_tab  # noqa: E402
import aula_l99_gui.workers as workers  # noqa: E402
from aula_l99_gui.config_tab import ConfigTab  # noqa: E402
from aula_l99_gui.debug_log import DebugLog  # noqa: E402
from aula_l99_hacky import protocol as kb_protocol  # noqa: E402

REPLIES = [
    kb_protocol.SESSION_INIT_IN, kb_protocol.SESSION_QUERY_IN, kb_protocol.RTC_SET_ACK]


class _Selector(QObject):
    changed = Signal(str, bool, bool, str)
    path = "/dev/dongle"

    def current_path(self):
        return self.path

    def connect_as(self, kind):
        self.path = f"/dev/{kind}"
        self.changed.emit("", kind == "cable", True, kind)


class _Thread(QObject):
    finished = Signal()

    def quit(self):
        pass

    def wait(self, _ms=0):
        return True


class _Hidraw:
    """Dongle transport; `replies` holds bytes, or None for no reply."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.written = []

    def __call__(self, _path, timeout_seconds=1.0):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        pass

    def drain(self):
        pass

    def write(self, payload):
        self.written.append(bytes(payload[1:]))

    def read_report(self, max_length=64):
        reply = self.replies.pop(0)
        if reply is None:
            raise TimeoutError("timed out")
        return reply


@pytest.fixture
def app():
    from PySide6.QtWidgets import QApplication

    yield QApplication.instance() or QApplication([])


@pytest.fixture
def started(monkeypatch):
    started = []

    def start(worker):
        started.append(worker)
        return _Thread()

    monkeypatch.setattr(keyboard_tab, "start_worker", start)
    return started


@pytest.fixture
def tab(app, started):
    selector = _Selector()
    tab = keyboard_tab.KeyboardTab(selector, DebugLog())
    tab._poll_timer.stop()
    selector.connect_as("dongle")
    tab._on_poll_thread_stopped()  # the battery read a new connection starts
    started.clear()
    yield tab
    tab.shutdown()


def test_only_clock_and_monitor_controls_are_enabled_over_the_dongle(app):
    selector = _Selector()
    config = ConfigTab(selector, DebugLog())
    selector.connect_as("dongle")
    assert config.set_clock_button.isEnabled()
    assert config.monitor_toggle.isEnabled()
    assert config.monitor_period_spin.isEnabled()
    assert not config.response_combo.isEnabled()
    assert not config.sleep_combo.isEnabled()
    assert not config.poll_interval_spin.isEnabled()

    selector.changed.emit("", False, False, "")
    assert not config.set_clock_button.isEnabled()
    assert not config.monitor_toggle.isEnabled()


def test_clock_over_the_dongle_is_one_dongle_format_write(tab, started, monkeypatch):
    hidraw = _Hidraw(REPLIES)
    monkeypatch.setattr(workers, "HidrawTransport", hidraw)
    tab.set_clock_now()
    results = []
    started[0].finished.connect(lambda *args: results.append(args))
    started[0].run()
    assert results == [(True, "ok")]
    assert [p[0] for p in hidraw.written] == [0x02, 0x20, 0x0C]


def test_a_silent_keyboard_gets_a_useful_message(tab, started, monkeypatch):
    monkeypatch.setattr(keyboard_tab.QMessageBox, "critical", lambda *args: None)
    monkeypatch.setattr(workers, "HidrawTransport", _Hidraw([None]))
    tab.set_clock_now()
    results = []
    started[0].finished.connect(lambda *args: results.append(args))
    started[0].run()
    assert results == [(False, workers.DONGLE_NO_REPLY)]


def test_cable_format_writes_are_refused_over_the_dongle(tab, started, monkeypatch):
    warnings = []
    monkeypatch.setattr(
        keyboard_tab.QMessageBox, "warning", lambda *args: warnings.append(args))
    tab.set_settings(1, 2)
    assert warnings and not started


def test_no_colour_polling_over_the_dongle(tab, started):
    tab._on_poll_tick()
    assert not started


def test_stream_survives_a_missing_reply(monkeypatch):
    hidraw = _Hidraw([None, *REPLIES])
    monkeypatch.setattr(workers, "HidrawTransport", hidraw)
    monitor = kb_protocol.MonitorData(cpu_load=42, gpu_load=67)
    worker = workers.MonitorStreamWorker(
        "/dev/dongle", lambda: monitor, period=0.0, dongle=True)
    sent, results = [], []

    def on_sent(*_args):
        sent.append(1)
        if len(sent) == 2:
            worker.stop()

    worker.sent.connect(on_sent)
    worker.finished.connect(lambda *args: results.append(args))
    worker.run()
    ok, message = results[0]
    assert ok and "2 send(s) (1 not acked)" in message
    assert hidraw.written[-1][16] == 42 and hidraw.written[-1][18] == 67


def test_stream_stops_when_the_connection_changes(tab, started):
    tab.set_monitoring(True)
    assert started[0]._dongle
    assert started[0]._timeout * 1000 < keyboard_tab.MONITOR_STOP_WAIT_MS
    tab._selector.connect_as("dongle")  # the periodic refresh, nothing changed
    assert tab.is_monitoring
    tab._selector.connect_as("cable")
    assert not tab.is_monitoring


def _query_reply(percent):
    body = bytearray(kb_protocol.SESSION_QUERY_IN[:-1])
    body[kb_protocol.SESSION_QUERY_BATTERY_BYTE] = percent
    return kb_protocol.finalize_dongle_packet(bytes(body))


def test_battery_is_read_once_per_connection_and_cleared_on_cable(app, started, monkeypatch):
    monkeypatch.setattr(
        workers, "HidrawTransport", _Hidraw([kb_protocol.SESSION_INIT_IN, _query_reply(99)]))
    selector = _Selector()
    tab = keyboard_tab.KeyboardTab(selector, DebugLog())
    tab._poll_timer.stop()
    seen = []
    tab.battery_changed.connect(seen.append)
    selector.connect_as("dongle")
    assert len(started) == 1
    started[0].run()
    tab._on_poll_thread_stopped()
    selector.connect_as("dongle")  # the periodic refresh
    assert len(started) == 1
    assert seen == [None, 99]
    selector.connect_as("cable")
    assert seen == [None, 99, None]
    tab._on_battery(98)  # a late reading
    assert seen == [None, 99, None]
    tab.shutdown()


def test_a_silent_keyboard_does_not_raise_a_dialog_for_the_battery(tab, started, monkeypatch):
    errors = []
    monkeypatch.setattr(
        keyboard_tab.QMessageBox, "critical", lambda *args: errors.append(args))
    monkeypatch.setattr(workers, "HidrawTransport", _Hidraw([None]))
    tab._read_battery()
    started[0].run()
    assert not errors


def test_clock_waits_for_a_battery_read_in_flight(tab, started):
    tab._read_battery()
    tab.set_clock_now()
    assert len(started) == 1
    tab._on_poll_thread_stopped()
    assert len(started) == 2


def test_stream_reports_the_battery(tab, started, monkeypatch):
    monkeypatch.setattr(workers, "HidrawTransport", _Hidraw(
        [kb_protocol.SESSION_INIT_IN, _query_reply(80), kb_protocol.RTC_SET_ACK]))
    seen = []
    tab.battery_changed.connect(seen.append)
    tab.set_monitoring(True)
    started[0].sent.connect(lambda *_args: started[0].stop())
    started[0].run()
    assert seen == [80]


def test_title_bar_shows_and_hides_the_battery(app):
    from PySide6.QtWidgets import QMainWindow

    from aula_l99_gui.main_window import TitleBar

    window = QMainWindow()
    bar = TitleBar(window)
    bar.set_battery(99)
    assert bar.battery_label.text() == "99%" and not bar.battery_label.isHidden()
    bar.set_battery(None)
    assert bar.battery_label.isHidden()
