import asyncio
from types import SimpleNamespace

from aioesphomeapi.model import BinarySensorInfo, BinarySensorState

from controller.flame import FlameSnapshot, observe_forever


def test_first_on_is_baseline_not_event():
    flame = FlameSnapshot()
    flame.observe(True)
    assert flame.snapshot() == {"state": "on", "event_id": None, "event_at": None}


def test_event_expires_after_30_monotonic_seconds():
    now = [100.0]
    flame = FlameSnapshot(clock=lambda: now[0])
    flame.observe(False)
    flame.observe(True)
    event = flame.snapshot()
    now[0] = 129.999
    assert flame.snapshot() == event
    now[0] = 130.0
    assert flame.snapshot() == {"state": "on", "event_id": None, "event_at": None}
    flame.observe(False)
    flame.observe(True)
    assert flame.snapshot()["event_id"] != event["event_id"]


def test_edges_duplicates_unknown_and_reconnection():
    flame = FlameSnapshot()
    flame.observe(False)
    flame.observe(True)
    first = flame.snapshot()
    assert first["event_id"] and first["event_at"]
    flame.observe(True)
    assert flame.snapshot() == first
    flame.observe(None)
    assert flame.snapshot() == {**first, "state": "unknown"}
    flame.observe(True)
    assert flame.snapshot() == first
    flame.observe(False)
    flame.observe(True)
    assert flame.snapshot()["event_id"] != first["event_id"]


def test_observer_subscription_reconnect_and_cancellation():
    async def scenario():
        flame = FlameSnapshot()
        clients = []
        class FakeAPI:
            def __init__(self, *args, **kwargs):
                self.closed = False
                clients.append(self)
            async def connect(self, on_stop=None, login=False):
                self.on_stop = on_stop
            async def list_entities_services(self):
                return [BinarySensorInfo(key=11, name="Flame State", object_id="flame", device_id=0)], []
            def subscribe_states(self, callback):
                self.callback = callback
                callback(BinarySensorState(key=11, state=len(clients) > 1, device_id=0))
            async def disconnect(self):
                self.closed = True
        settings = SimpleNamespace(host="not-contacted", api_key=SimpleNamespace(get_secret_value=lambda: "key"), io_timeout_seconds=1, flame_object_id=None)
        task = asyncio.create_task(observe_forever(settings, flame, api_factory=FakeAPI, backoff_initial=0.001))
        while not clients or not hasattr(clients[0], "callback"):
            await asyncio.sleep(0.001)
        clients[0].callback(BinarySensorState(key=11, state=True, device_id=0))
        event = flame.snapshot()["event_id"]
        assert event
        await clients[0].on_stop(False)
        while len(clients) < 2 or not hasattr(clients[1], "callback"):
            await asyncio.sleep(0.001)
        assert clients[0].closed
        assert flame.snapshot()["event_id"] == event
        assert flame.snapshot()["state"] == "on"
        await clients[0].on_stop(False)
        clients[0].callback(BinarySensorState(key=11, state=False, device_id=0))
        assert flame.snapshot()["state"] == "on"
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        assert clients[1].closed
        assert flame.snapshot()["state"] == "unknown"
    asyncio.run(scenario())
