"""The real host close barrier must reject a stale acknowledgment after veto."""
from queue import Queue

from d1_host_api import CloseCoordinator


def test_pending_delivery_close_veto_reentry_and_fresh_ack():
    requests = Queue()
    busy = [True]
    destroyed = []
    host = CloseCoordinator(
        notify_page=lambda rid, generation=None: requests.put((rid, generation)),
        notify_aborted=lambda *args: None,
        busy_probe=lambda: busy[0],
        destroy_window=lambda: destroyed.append(host.handle_closing()),
    )
    assert not host.handle_closing()
    first, generation = requests.get(timeout=5)
    assert host.complete(first, True)["state"] == "canceled"
    assert not destroyed
    busy[0] = False
    assert not host.handle_closing()
    second, newer = requests.get(timeout=5)
    assert newer > generation and second != first
    assert host.complete(first, True)["accepted"] is False
    assert host.complete(second, False)["state"] == "canceled"
    assert not destroyed
    assert not host.handle_closing()
    third, _ = requests.get(timeout=5)
    assert host.complete(third, True)["accepted"] is True
    assert destroyed == [True]
