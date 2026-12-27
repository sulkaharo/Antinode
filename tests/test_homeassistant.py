"""The Home Assistant bridge: what it publishes, what it accepts, and what it must never do.

Home Assistant is a THIRD client, after the desktop and the phone remote, and the rule that makes a
third client safe is the one the other two now follow: the appliance owns the value, the client
reflects it, and it writes only when a person actually asks for something. A dashboard merely being
open must not move the room -- which is the same rule as `test_no_write_on_render.py`, arriving from
a different direction.

The discovery payload is asserted in detail because it is the one thing here with **no feedback
loop**: get a key wrong and Home Assistant silently creates nothing. There is no error to read.
"""
from __future__ import annotations

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

import pytest

from corrector import homeassistant as ha


def _state():
    return {"running": "corrected", "error": "", "profiles": ["2.1 BASS", "5.1 UUSI"],
            "profile": "5.1 UUSI", "volume": -4.5,
            "programme": {"name": "2.0", "playing": "2.1"},
            "source": "AirPlay", "path_problems": []}


def _bridge(cmds=None):
    return ha.Bridge("antinode", _state, lambda k, v: (cmds.append((k, v)) if cmds is not None
                                                       else None) or "")


# ---- the discovery payload -------------------------------------------------------------------

def test_the_discovery_payload_has_the_shape_home_assistant_actually_reads():
    """Wrong key, no entity, no error. This is the one thing here with no feedback loop.

    Device-based discovery: one retained message under `homeassistant/device/<node>/config` with
    `dev`, `o` and `cmps`, every component naming its `p` (platform) and a `unique_id`. HA requires
    `o` for device discovery specifically -- a payload that would be fine per-component is rejected
    whole without it, and nothing is logged where the user will look.
    """
    d = _bridge().discovery(["A", "B"])
    assert set(d) >= {"dev", "o", "cmps", "avty_t"}, sorted(d)
    assert d["dev"]["ids"], "the device needs a stable id or HA makes a new device each restart"
    assert d["o"].get("name"), "device discovery requires the origin's name"
    seen = set()
    for key, c in d["cmps"].items():
        assert c.get("p"), f"{key} does not name a platform"
        assert c.get("unique_id"), f"{key} has no unique_id, so HA will not create it"
        assert c["unique_id"] not in seen, f"duplicate unique_id on {key}"
        seen.add(c["unique_id"])
        assert c.get("state_topic", "").startswith("antinode/"), key
    assert json.loads(json.dumps(d)) == d, "the payload must be JSON-serialisable as published"


def test_every_published_topic_has_a_component_that_reads_it():
    """A state topic nothing subscribes to is dead weight; a component reading nothing shows blank.

    The two halves are written in different places -- `discovery()` and `snapshot()` -- so they can
    drift, and the symptom of drift is an entity that is permanently "unknown" rather than an error.
    """
    b = _bridge()
    published = set(b.snapshot())
    subscribed = {c["state_topic"][len(b.base) + 1:] for c in b.discovery()["cmps"].values()}
    assert published == subscribed, (
        f"published but unread: {sorted(published - subscribed)}; "
        f"read but never published: {sorted(subscribed - published)}")


def test_the_volume_is_published_in_dB_and_not_as_a_fraction():
    """One owner for what a level means.

    Home Assistant's `number` takes a real range and a unit, so the appliance can publish the dB it
    actually plays at. A 0-1 fraction would put the dB-to-linear curve in HA's YAML as a SECOND
    opinion about the master level -- and two opinions about a level is the exact fault this
    project keeps paying for, most recently with `makeup_db`.
    """
    vol = _bridge().discovery()["cmps"]["volume"]
    assert vol["unit_of_measurement"] == "dB"
    assert vol["min"] < vol["max"] <= 0.0, "dB above unity is not a master fader"
    assert _bridge().snapshot()["volume"] == "-4.5"


def test_a_profile_saved_later_reaches_home_assistant_without_a_restart():
    """The profile select's options are IN the discovery payload, so it has to be republished."""
    b = _bridge()
    assert b.discovery(["A"])["cmps"]["profile"]["options"] == ["A"]
    # ...and an appliance with no profiles yet is a state, not an error: HA drops a `select` whose
    # current value is absent from its options, so there has to be something there.
    assert b.discovery([])["cmps"]["profile"]["options"] == ["(none)"]


# ---- the command surface ---------------------------------------------------------------------

def test_home_assistant_can_only_ask_for_the_four_things_a_person_would():
    """The command table IS the security model. It is short on purpose.

    This API has no authentication, which is fine on a home LAN and is exactly why the bridge is
    handed four callables rather than the HTTP handler: whatever can reach the broker can do these
    four things and nothing else -- not upload a profile, not rewrite the routing.
    """
    assert set(ha.Bridge.COMMANDS.values()) == {"transport", "volume", "profile", "mode"}


@pytest.mark.parametrize("leaf,payload,expect", [
    ("volume/set", "-12.5", ("volume", -12.5)),
    ("transport/set", "ON", ("transport", True)),
    ("transport/set", "OFF", ("transport", False)),
    ("mode/set", "passthrough", ("mode", "passthrough")),
    ("profile/set", "5.1 UUSI", ("profile", "5.1 UUSI")),
])
def test_a_command_reaches_the_appliance_as_the_thing_it_means(leaf, payload, expect):
    cmds = []
    assert _bridge(cmds).on_command(leaf, payload) == ""
    assert cmds == [expect]


@pytest.mark.parametrize("leaf,payload,why", [
    ("volume/set", "12", "outside the published range"),   # +12 dB is not a master fader
    ("volume/set", "loud", "could not"),
    ("mode/set", "loudness", "unknown mode"),
    ("nonsense/set", "x", "unknown command topic"),
])
def test_nonsense_from_the_broker_is_refused_rather_than_acted_on(leaf, payload, why):
    """A broker is a shared bus on somebody's home network, and MQTT has no schema.

    Anything can publish to these topics -- a mistyped automation, another device with a name
    collision, a person with mosquitto_pub. The bridge must treat every payload as untrusted input
    and refuse rather than pass it through to the thing driving the speakers.
    """
    cmds = []
    got = _bridge(cmds).on_command(leaf, payload)
    assert got, f"{leaf}={payload!r} was accepted"
    assert not cmds, f"a refused command still reached the appliance: {cmds}"


def test_a_volume_of_plus_twelve_dB_cannot_arrive_from_a_dashboard():
    """The range is published AND enforced. HA's slider respects `min`/`max`; `mosquitto_pub` does
    not, and the difference between those two is a very loud afternoon."""
    cmds = []
    assert "outside" in _bridge(cmds).on_command("volume/set", "12.0")
    assert not cmds


# ---- what it must never do --------------------------------------------------------------------

def test_publishing_state_never_commands_the_appliance():
    """The tick is READ-ONLY. This is `test_no_write_on_render.py`'s rule for a third client.

    An open dashboard polls forever. If a publish could write, the room would be reconciled to
    whatever HA last cached every five seconds -- which is precisely the shape of "I just opened
    the view and it changed the volume", with nobody in the room to see it happen.
    """
    cmds = []
    b = _bridge(cmds)
    for _ in range(5):
        b.snapshot()
        b.discovery()
    assert not cmds, f"reading state issued commands: {cmds}"


def test_a_missing_broker_is_a_sentence_and_not_a_failure():
    """No broker, no paho, wrong credentials: the appliance goes on playing music.

    `start()` returns why-not and never raises. An appliance whose music stops because a message
    broker went away would be a worse appliance than one with no Home Assistant support at all,
    and this is the assertion that keeps that true.
    """
    b = ha.Bridge("antinode", _state, lambda k, v: "", host="127.0.0.1", port=1)
    why = b.start()
    # Either sentence satisfies the promise: it explains itself and does not raise. Which one you
    # get depends on whether `paho-mqtt` is installed, and it is an OPTIONAL extra -- the canonical
    # dev sync (`--extra hw --extra gui --extra dev`) does not include `ha`, so asserting only the
    # connection message made this test a statement about which extras happened to be present.
    assert why, "start() said nothing about why it did not connect"
    assert "127.0.0.1:1" in why or "paho-mqtt is not installed" in why, why
    assert b.client is None
    b.stop()          # must be safe on a bridge that never connected


def test_the_bridge_reaches_the_appliance_only_through_the_two_callables():
    """It is constructed with a reader and a writer, and imports no part of the service.

    That is the boundary: the bridge cannot reach past the API surface a client is supposed to use,
    which is why the command table above is the whole story. A `from .remote import ...` here would
    also be an import cycle, since `remote` starts it.
    """
    import ast

    src = open(os.path.join(ROOT, "src", "corrector", "homeassistant.py"), encoding="utf-8").read()
    bad = [n.module for n in ast.walk(ast.parse(src))
           if isinstance(n, ast.ImportFrom) and n.level and n.module != "__future__"]
    assert not bad, f"the bridge imports from the package: {bad}"


def test_a_broker_that_refuses_the_credentials_is_reported_as_a_failure():
    """`connect_async` opens a socket; it does not mean the broker said yes.

    The first version of `start()` returned "" as soon as the socket was up and the service printed
    "home assistant: published to homeassistant.local:1883" -- while that broker was answering
    **"Not authorized"**, because a stock Home Assistant Mosquitto rejects anonymous clients. The
    bridge was not published, nothing appeared in HA, and the only line anyone would read said it
    had worked.

    **Announcing success before the thing has succeeded is this project's signature failure** (see
    CLAUDE.md's opening), and it went into a brand new module on the first try. So `start()` waits
    for the CONNACK, and the refusal names its own fix.

    Driven through the real callback rather than against a broker: the CONNACK path is what was
    wrong, and it is reachable without a network.
    """
    b = _bridge()

    class Refused:
        is_failure = True
        def __str__(self):
            return "Not authorized"

    b._on_connect(None, None, None, Refused())
    assert b.error, "a refused connection left no error at all"
    assert "Not authorized" in b.error
    assert "ANTINODE_MQTT_USER" in b.error, (
        "the message must name the fix -- nobody reads a module docstring at boot")
    assert b._connected.is_set(), (
        "start() would block for the full timeout on a broker that has already said no")


def test_a_broker_that_accepts_clears_the_error():
    """The other half, so the assertion above cannot pass by the error simply always being set."""
    b = _bridge()
    b.error = "stale"

    class Ok:
        is_failure = False

    published = []

    class FakeClient:
        def publish(self, *a, **k):
            published.append(a[0])
        def subscribe(self, *a, **k):
            pass

    b.client = FakeClient()
    b._on_connect(FakeClient(), None, None, Ok())
    assert b.error == ""
    assert any(t.startswith("homeassistant/device/") for t in published), (
        "connecting must publish discovery, or HA never learns the device exists")
