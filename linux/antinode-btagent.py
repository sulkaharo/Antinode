#!/usr/bin/env python3
"""Bluetooth pairing for a shared room, not for one owner.

The appliance is a living-room object. Someone who has just walked in should be able to play
something without finding an admin page, being told a PIN, or asking whoever set it up to press a
button first. So this registers a BlueZ agent that:

* declares **NoInputNoOutput** capability, which selects "Just Works" pairing -- there is no display
  to show a code on and no keypad to type one into, and saying so is what makes BlueZ skip the step
  rather than invent one;
* **accepts** pairing requests and A2DP service authorisation;
* marks each device **Trusted** as soon as it pairs, so it reconnects on its own next time. Without
  this a phone pairs, plays once, and then silently fails to reconnect the following day -- the
  single most common way a Bluetooth speaker "stops working";
* keeps the adapter **discoverable and pairable** with no timeout, re-asserting it periodically
  because BlueZ drops discoverability of its own accord after a connection.

The trade is deliberate: anyone in range can pair. For a shared speaker that is the point. The app's
Bluetooth panel lists what is paired, can forget any of it, and can turn discoverability off for
anyone who wants the stricter posture.

Runs on the SYSTEM python3, which has python3-dbus and pygobject; the project's venv deliberately
does not, and adding a D-Bus stack to it to run one long-lived daemon would be the wrong direction.
"""
import sys

import dbus
import dbus.mainloop.glib
import dbus.service
from gi.repository import GLib

import os

#: What a phone shows in its Bluetooth list. Overridable so an appliance can be named for its room.
ALIAS = os.environ.get("ANTINODE_BT_NAME", "Antinode")

AGENT_PATH = "/org/antinode/btagent"
CAPABILITY = "NoInputNoOutput"
BUS_NAME = "org.bluez"
ADAPTER_IFACE = "org.bluez.Adapter1"
DEVICE_IFACE = "org.bluez.Device1"
PROPS_IFACE = "org.freedesktop.DBus.Properties"

#: How often the adapter's discoverable/pairable flags are re-asserted. BlueZ turns discoverability
#: off by itself after a connection, and a speaker that becomes invisible once someone has used it
#: is exactly the failure this exists to prevent.
REASSERT_S = 30


def _log(msg):
    print(f"antinode-btagent: {msg}", flush=True)


class Agent(dbus.service.Object):
    """Accept, and trust. Every method here is a decision to say yes."""

    @dbus.service.method("org.bluez.Agent1", in_signature="", out_signature="")
    def Release(self):
        _log("released by bluez")

    @dbus.service.method("org.bluez.Agent1", in_signature="os", out_signature="")
    def AuthorizeService(self, device, uuid):
        # A2DP and anything else this device offers. Refusing here is what produces a phone that
        # pairs successfully and then cannot play.
        _log(f"authorised service {uuid} for {device}")
        _trust(device)

    @dbus.service.method("org.bluez.Agent1", in_signature="o", out_signature="s")
    def RequestPinCode(self, device):
        _trust(device)
        return "0000"

    @dbus.service.method("org.bluez.Agent1", in_signature="o", out_signature="u")
    def RequestPasskey(self, device):
        _trust(device)
        return dbus.UInt32(0)

    @dbus.service.method("org.bluez.Agent1", in_signature="ouq", out_signature="")
    def DisplayPasskey(self, device, passkey, entered):
        pass

    @dbus.service.method("org.bluez.Agent1", in_signature="os", out_signature="")
    def DisplayPinCode(self, device, pincode):
        pass

    @dbus.service.method("org.bluez.Agent1", in_signature="ou", out_signature="")
    def RequestConfirmation(self, device, passkey):
        # "Just Works" still asks for confirmation on some stacks. There is nobody at the appliance
        # to confirm, so confirming IS the policy.
        _log(f"confirmed pairing with {device}")
        _trust(device)

    @dbus.service.method("org.bluez.Agent1", in_signature="o", out_signature="")
    def RequestAuthorization(self, device):
        _log(f"authorised {device}")
        _trust(device)

    @dbus.service.method("org.bluez.Agent1", in_signature="", out_signature="")
    def Cancel(self):
        _log("pairing cancelled by the remote device")


def _trust(path):
    """Mark a device trusted, so the next reconnection needs nobody's attention."""
    try:
        bus = dbus.SystemBus()
        props = dbus.Interface(bus.get_object(BUS_NAME, path), PROPS_IFACE)
        props.Set(DEVICE_IFACE, "Trusted", dbus.Boolean(True))
    except Exception as e:                       # a device that vanished mid-pair is not an error
        _log(f"could not trust {path}: {e}")


def _adapters(bus):
    mgr = dbus.Interface(bus.get_object(BUS_NAME, "/"), "org.freedesktop.DBus.ObjectManager")
    for path, ifaces in mgr.GetManagedObjects().items():
        if ADAPTER_IFACE in ifaces:
            yield path


def _reassert(bus):
    """Powered, pairable and discoverable, with no timeout. Re-run on a timer, not once at boot."""
    for path in _adapters(bus):
        try:
            props = dbus.Interface(bus.get_object(BUS_NAME, path), PROPS_IFACE)
            # Alias, not Name: BlueZ 5.x derives what a phone SEES from Alias, which defaults to
            # the system hostname -- so main.conf's `Name` is quietly ignored and the speaker shows
            # up as "antinode" in lower case. Setting Alias is the setting that has an effect.
            wanted_alias = ALIAS
            if wanted_alias and props.Get(ADAPTER_IFACE, "Alias") != wanted_alias:
                props.Set(ADAPTER_IFACE, "Alias", dbus.String(wanted_alias))
            for name, value in (("Powered", dbus.Boolean(True)),
                                ("Pairable", dbus.Boolean(True)),
                                ("PairableTimeout", dbus.UInt32(0)),
                                ("DiscoverableTimeout", dbus.UInt32(0)),
                                ("Discoverable", dbus.Boolean(True))):
                if props.Get(ADAPTER_IFACE, name) != value:
                    props.Set(ADAPTER_IFACE, name, value)
        except Exception as e:
            _log(f"could not configure {path}: {e}")
    return True                                   # keep the GLib timer running


def main():
    dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
    bus = dbus.SystemBus()
    Agent(bus, AGENT_PATH)
    mgr = dbus.Interface(bus.get_object(BUS_NAME, "/org/bluez"), "org.bluez.AgentManager1")
    mgr.RegisterAgent(AGENT_PATH, CAPABILITY)
    mgr.RequestDefaultAgent(AGENT_PATH)
    _log(f"registered as the default agent ({CAPABILITY}) -- pairing is open")
    _reassert(bus)
    GLib.timeout_add_seconds(REASSERT_S, _reassert, bus)
    GLib.MainLoop().run()


if __name__ == "__main__":
    try:
        main()
    except Exception as e:                        # systemd restarts us; say why first
        _log(f"fatal: {e}")
        sys.exit(1)
