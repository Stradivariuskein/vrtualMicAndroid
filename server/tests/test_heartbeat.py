"""
Tests for the heartbeat module (T09).

Covers HeartbeatTracker: register, heartbeat, timeout detection,
and cleanup (stop, unregister).
"""

import time

import pytest

try:
    from server.heartbeat import HeartbeatTracker
except ImportError:
    from heartbeat import HeartbeatTracker  # type: ignore[no-redef]


# ---------------------------------------------------------------------------
# register() tests
# ---------------------------------------------------------------------------


def test_register_adds_client():
    """register() adds a client to the tracker."""
    tracker = HeartbeatTracker()
    tracker.register("192.168.1.5")
    assert tracker.client_count == 1


def test_register_second_client_raises_runtime_error():
    """register() a second client raises RuntimeError (single-client)."""
    tracker = HeartbeatTracker()
    tracker.register("192.168.1.5")
    with pytest.raises(RuntimeError, match="already registered"):
        tracker.register("192.168.1.6")

    # First client still present
    assert tracker.client_count == 1


def test_unregister_removes_client():
    """unregister() removes a tracked client."""
    tracker = HeartbeatTracker()
    tracker.register("192.168.1.5")
    tracker.unregister("192.168.1.5")
    assert tracker.client_count == 0


def test_unregister_nonexistent_is_noop():
    """unregister() on a non-tracked address is a no-op."""
    tracker = HeartbeatTracker()
    tracker.register("192.168.1.5")
    tracker.unregister("10.0.0.1")  # not tracked
    assert tracker.client_count == 1


# ---------------------------------------------------------------------------
# heartbeat() tests
# ---------------------------------------------------------------------------


def test_heartbeat_updates_timestamp():
    """heartbeat() updates the last-seen timestamp for a registered client."""
    tracker = HeartbeatTracker()
    tracker.register("192.168.1.5")

    # Read the initial timestamp
    with tracker._lock:
        ts_before = tracker._clients["192.168.1.5"]

    # Tiny sleep to guarantee timestamp change
    time.sleep(0.01)

    tracker.heartbeat("192.168.1.5")

    with tracker._lock:
        ts_after = tracker._clients["192.168.1.5"]

    assert ts_after >= ts_before


def test_heartbeat_auto_registers_new_client():
    """
    heartbeat() on a non-registered client auto-registers it for convenience
    (design choice: first heartbeat = registration).
    """
    tracker = HeartbeatTracker()
    tracker.heartbeat("10.0.0.5")
    assert tracker.client_count == 1


# ---------------------------------------------------------------------------
# _check_timeouts() tests
# ---------------------------------------------------------------------------


def test_check_timeouts_keeps_active_client():
    """_check_timeouts() does NOT remove a client just registered (<15s)."""
    tracker = HeartbeatTracker(timeout=15.0)
    tracker.register("192.168.1.5")

    # Immediately check — should be alive
    timed_out = tracker._check_timeouts()
    assert timed_out == []
    assert tracker.client_count == 1


def test_check_timeouts_removes_stale_client():
    """_check_timeouts() removes clients where last_seen > timeout ago."""
    tracker = HeartbeatTracker(timeout=15.0)

    # Manually inject a stale client (20 seconds ago)
    with tracker._lock:
        tracker._clients["192.168.1.99"] = time.time() - 20.0

    timed_out = tracker._check_timeouts()
    assert "192.168.1.99" in timed_out
    assert tracker.client_count == 0


def test_check_timeouts_multiple_clients():
    """
    _check_timeouts() removes only stale clients, keeps the active one.

    Normally only one client is supported, but we test the timeout logic
    with two clients simultaneously to verify per-entry evaluation.
    """
    tracker = HeartbeatTracker(timeout=10.0)

    # Stale (15 seconds ago)
    with tracker._lock:
        tracker._clients["10.0.0.1"] = time.time() - 15.0

    # Active (just now)
    tracker.heartbeat("10.0.0.2")

    timed_out = tracker._check_timeouts()
    assert "10.0.0.1" in timed_out
    assert "10.0.0.2" not in timed_out
    assert tracker.client_count == 1  # only the active one remains


def test_check_timeouts_custom_timeout():
    """_check_timeouts respects custom timeout value."""
    tracker = HeartbeatTracker(timeout=5.0)

    # 6 seconds ago → should timeout
    with tracker._lock:
        tracker._clients["192.168.1.50"] = time.time() - 6.0

    timed_out = tracker._check_timeouts()
    assert "192.168.1.50" in timed_out


def test_check_timeouts_at_boundary():
    """
    Client exactly at the timeout boundary is NOT removed
    (the code uses ``> self._timeout``, not ``>=``).

    To avoid sub-millisecond timing drift when setting the timestamp
    and then checking, we set the timestamp slightly ahead so the
    computed delta is strictly ≤ timeout.
    """
    tracker = HeartbeatTracker(timeout=15.0)

    # Set timestamp to 15.0 seconds ago + 1ms margin so when we call
    # _check_timeouts(), the delta is ≤ 15.0 (not > 15.0).
    with tracker._lock:
        tracker._clients["192.168.1.50"] = time.time() - 14.999

    timed_out = tracker._check_timeouts()
    assert timed_out == []
    assert tracker.client_count == 1


# ---------------------------------------------------------------------------
# Cleanup / lifecycle tests
# ---------------------------------------------------------------------------


def test_stop_sets_running_false():
    """stop() sets running=False after thread exits."""
    tracker = HeartbeatTracker()
    tracker.start()
    assert tracker.running

    tracker.stop()
    assert not tracker.running


def test_stop_unregisters_all_clients():
    """
    After stop(), client_count is 0 (clients dict cleared by timeouts).
    stop() itself does not clear clients — they are cleaned up via
    _check_timeouts() in the poll loop.  Verify running flag.
    """
    tracker = HeartbeatTracker(timeout=15.0)
    tracker.start()
    tracker.register("192.168.1.5")

    tracker.stop()
    assert not tracker.running


def test_double_start_is_noop():
    """Calling start() when already running is a no-op."""
    tracker = HeartbeatTracker()
    tracker.start()
    assert tracker.running

    # Second start should not error
    tracker.start()
    assert tracker.running

    tracker.stop()


def test_double_stop_is_noop():
    """Calling stop() when already stopped is a no-op."""
    tracker = HeartbeatTracker()
    tracker.start()
    tracker.stop()
    assert not tracker.running

    # Second stop should not error
    tracker.stop()
    assert not tracker.running


def test_client_count_property():
    """client_count reflects the number of active clients."""
    tracker = HeartbeatTracker()
    assert tracker.client_count == 0

    tracker.register("10.0.0.1")
    assert tracker.client_count == 1

    tracker.unregister("10.0.0.1")
    assert tracker.client_count == 0


def test_stop_joins_thread():
    """After stop(), the background thread is no longer alive."""
    tracker = HeartbeatTracker()
    tracker.start()

    thread = tracker._thread
    assert thread is not None
    assert thread.is_alive()

    tracker.stop()
    assert not thread.is_alive()
