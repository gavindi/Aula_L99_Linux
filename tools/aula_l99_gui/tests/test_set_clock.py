"""Set Clock to Now: the write is repeated with a fresh time, and colour
polling stays off until it is done (see workers.ClockSetWorker)."""
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pytest

pytest.importorskip("PySide6")

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, Signal  # noqa: E402

import aula_l99_gui.keyboard_tab as keyboard_tab  # noqa: E402
import aula_l99_gui.workers as workers  # noqa: E402
from aula_l99_gui.debug_log import DebugLog  # noqa: E402
from aula_l99_hacky import protocol as kb_protocol  # noqa: E402

START = datetime(2026, 12, 24, 4, 13, 50)


class _FakeHidraw:
    sent: list[bytes] = []
    ack = True

    def __init__(self, path, timeout_seconds=1.0):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        pass

    def set_feature(self, report):
        self.sent.append(report[1:])

    def get_feature(self, _report_id, size):
        reply = bytearray(size)
        reply[1:3] = self.sent[-1][:2]
        reply[1 + kb_protocol.ACK_OFFSET] = kb_protocol.ACK_FLAG if self.ack else 0
        return bytes(reply)


@pytest.fixture
def hidraw(monkeypatch):
    class Fake(_FakeHidraw):
        sent = []

    class Clock:
        calls = 0

        @classmethod
        def now(cls):
            cls.calls += 1
            return START + timedelta(seconds=cls.calls - 1)

    monkeypatch.setattr(workers, "HidrawTransport", Fake)
    monkeypatch.setattr(workers, "datetime", Clock)
    monkeypatch.setattr(workers.time, "sleep", lambda _seconds: None)
    return Fake


def _run(worker):
    results = []
    worker.finished.connect(lambda ok, message: results.append((ok, message)))
    worker.run()
    return results


def test_every_send_is_a_full_session_with_a_fresh_time(hidraw):
    worker = workers.ClockSetWorker("/dev/fake", sends=3)
    progress = []
    worker.progress.connect(lambda *args: progress.append(args))

    assert _run(worker) == [(True, "ok")]
    expected = [
        tx.outgoing
        for i in range(3)
        for tx in kb_protocol.build_rtc_transfer(START + timedelta(seconds=i))
    ]
    assert hidraw.sent == expected
    assert progress == [(i, 3, "clock", True) for i in range(3)]


def test_unacked_write_is_reported_as_a_failure(hidraw):
    hidraw.ack = False
    assert _run(workers.ClockSetWorker("/dev/fake", sends=1)) == [
        (False, "last clock write not acked")]


class _StubSelector(QObject):
    changed = Signal(str, bool)

    def current_path(self):
        return "/dev/fake"


@pytest.fixture
def tab():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    tab = keyboard_tab.KeyboardTab(_StubSelector(), DebugLog())
    tab._poll_timer.stop()
    tab._selector.changed.emit("/dev/fake", True)
    yield tab
    tab.shutdown()
    app.processEvents()


class _StubThread(QObject):
    finished = Signal()


def test_polling_is_off_until_the_clock_write_finishes(tab, monkeypatch):
    started = []

    def start(worker):
        started.append(worker)
        return _StubThread()

    monkeypatch.setattr(keyboard_tab, "start_worker", start)

    # Clicked while a colour read is in flight: the write waits for it.
    tab._on_poll_tick()
    tab.set_clock_now()
    assert len(started) == 1
    tab._poll_thread.finished.emit()
    assert isinstance(started[1], workers.ClockSetWorker)

    tab._on_poll_tick()
    assert len(started) == 2

    tab._thread.finished.emit()
    tab._on_poll_tick()
    assert len(started) == 3
    tab._poll_thread.finished.emit()


def test_monitor_stream_waits_for_a_colour_read_in_flight(tab, monkeypatch):
    started = []

    def start(worker):
        started.append(worker)
        return _StubThread()

    monkeypatch.setattr(keyboard_tab, "start_worker", start)

    tab._on_poll_tick()
    tab.set_monitoring(True)
    assert len(started) == 1
    assert not tab.is_monitoring
    tab._poll_thread.finished.emit()
    assert isinstance(started[1], workers.MonitorStreamWorker)
    assert tab.is_monitoring
    tab._monitor_thread = None  # the stub has no wait() for the teardown


def test_stopping_a_waiting_monitor_stream_cancels_it(tab, monkeypatch):
    started = []

    def start(worker):
        started.append(worker)
        return _StubThread()

    monkeypatch.setattr(keyboard_tab, "start_worker", start)

    tab._on_poll_tick()
    tab.set_monitoring(True)
    tab.set_monitoring(False)
    tab._poll_thread.finished.emit()
    assert len(started) == 1
    assert not tab.is_monitoring
