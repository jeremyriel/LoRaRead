import pytest

from loraread.db import Database, Settings
from loraread.events import EventBus
from loraread.modes import ModeManager

MY_ID = "!aaaa0001"


@pytest.fixture(autouse=True)
def _never_touch_real_data(tmp_path_factory, monkeypatch):
    """Tests copy config.DEFAULTS; point its database paths away from data/, so a test that forgets one
    (a network added later, say) writes to a temporary folder, never into the station's real history."""
    from loraread.config import DEFAULTS

    safe = tmp_path_factory.mktemp("defaults")
    monkeypatch.setitem(DEFAULTS, "storage", {**DEFAULTS["storage"], "db_path": str(safe / "loraread.db"),
                                              "meshcore_db_path": str(safe / "meshcore.db"),
                                              "export_dir": str(safe / "exports")})


class FakeSender:
    def __init__(self):
        self.sent = []

    def send_text(self, text, dest, channel=0, source="manual", reply_to=None):
        self.sent.append(dict(text=text, dest=dest, channel=channel, source=source, reply_to=reply_to))
        return len(self.sent)


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def db(tmp_path):
    d = Database(tmp_path / "t.db")
    yield d
    d.close()


@pytest.fixture
def bus():
    b = EventBus()
    b.events = []
    b.subscribe(b.events.append)
    return b


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def stack(db, bus, clock):
    from loraread.dispatcher import ReplyDispatcher
    from loraread.processor import PacketProcessor

    settings = Settings(db)
    modes = ModeManager(bus, idle_timeout_s=600, clock=clock)
    sender = FakeSender()
    disp = ReplyDispatcher(db, settings, modes, sender, clock=clock, threaded=False)
    proc = PacketProcessor(db, bus, lambda: MY_ID, on_dm=disp.on_dm)
    return dict(db=db, bus=bus, settings=settings, modes=modes, sender=sender, disp=disp, proc=proc, clock=clock)


def text_packet(frm, to, text, pid, channel=0, hop_start=3, hop_limit=3, snr=7.5):
    return {
        "id": pid, "from": int(frm[1:], 16), "to": 0xFFFFFFFF if to == "^all" else int(to[1:], 16),
        "fromId": frm, "toId": to, "channel": channel, "rxSnr": snr, "rxRssi": -90,
        "hopStart": hop_start, "hopLimit": hop_limit, "rxTime": 1_700_000_000 + pid,
        "decoded": {"portnum": "TEXT_MESSAGE_APP", "text": text, "payload": text.encode()},
    }
