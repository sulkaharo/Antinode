"""Paired Bluetooth devices, for the app to show and manage.

Pairing itself needs no help: the appliance advertises as a discoverable loudspeaker and the agent
(`linux/antinode-btagent.py`) accepts and trusts whoever asks, so a guest pairs from their phone and
plays. What the app adds is the other half — seeing what has accumulated, and being able to remove
it, which is the only reason anyone would open a Bluetooth page on a speaker.

Driven through `bluetoothctl` rather than D-Bus. The agent daemon runs on the SYSTEM python because
it needs python3-dbus for BlueZ's callback interface; the audio service runs in a venv that
deliberately has no D-Bus stack, and adding one so it can list four devices would be the wrong
trade. `bluetoothctl` is part of BlueZ itself, so it is present wherever bluetoothd is.
"""
from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass

#: A MAC as bluetoothctl prints it. Matched rather than split on whitespace because a device's name
#: may contain anything at all, including the word it is being separated from.
_DEV_RE = re.compile(r"^Device\s+((?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2})\s*(.*)$")


@dataclass(frozen=True)
class Device:
    mac: str
    name: str = ""
    connected: bool = False
    trusted: bool = False

    @property
    def label(self) -> str:
        return self.name or self.mac


def _run(*args, timeout: float = 6.0) -> str:
    try:
        r = subprocess.run(["bluetoothctl", *args], capture_output=True, text=True,
                           timeout=timeout)
        return (r.stdout or "") + (r.stderr or "")
    except Exception:
        return ""


def available() -> bool:
    """Is there a Bluetooth stack to talk to at all? Everything else returns empty if not."""
    return bool(_run("show").strip())


def _parse_devices(txt: str) -> list:
    out = []
    for line in txt.splitlines():
        m = _DEV_RE.match(line.strip())
        if m:
            out.append((m.group(1), m.group(2).strip()))
    return out


def paired() -> list:
    """Every device that has paired, with whether it is connected now.

    One `info` call per device, which is a handful of processes on a page nobody opens often. It is
    the honest way to get the connected/trusted flags -- `devices Paired` prints only names.
    """
    devices = []
    for mac, name in _parse_devices(_run("devices", "Paired")):
        info = _run("info", mac)
        devices.append(Device(mac=mac, name=name,
                              connected="Connected: yes" in info,
                              trusted="Trusted: yes" in info))
    return devices


def forget(mac: str) -> str:
    """Unpair a device. "" on success, else what went wrong.

    `remove` rather than `disconnect`: the point of a Forget button is that the device stops coming
    back on its own, and a merely-disconnected device is trusted and will reconnect the moment it is
    in range again.
    """
    if not _DEV_RE.match(f"Device {mac} "):
        return f"not a Bluetooth address: {mac!r}"
    out = _run("remove", mac, timeout=10.0)
    if "not available" in out or "Failed to remove" in out:
        return out.strip().splitlines()[-1] if out.strip() else "could not remove it"
    return ""


def adapter() -> dict:
    """{name, discoverable, pairable, powered} -- what a phone would find, or {} if there is none."""
    txt = _run("show")
    if not txt.strip():
        return {}

    def flag(key):
        m = re.search(rf"^\s*{key}:\s*(\w+)", txt, re.M)
        return (m.group(1) == "yes") if m else False

    # Alias before Name, and not "either": BlueZ prints both, `Name` is the system hostname and
    # `Alias` is what a phone actually shows. An alternation matches whichever comes FIRST in the
    # output, which is Name -- so the panel reported "antinode" for a speaker advertising itself as
    # "Antinode". They differ whenever anyone has named the appliance.
    m = re.search(r"^\s*Alias:\s*(.+)$", txt, re.M) or re.search(r"^\s*Name:\s*(.+)$", txt, re.M)
    return {"name": m.group(1).strip() if m else "",
            "powered": flag("Powered"), "discoverable": flag("Discoverable"),
            "pairable": flag("Pairable")}


def set_discoverable(on: bool) -> str:
    """Turn pairing on or off for anyone who wants the stricter posture. "" or why not.

    Both flags together on purpose: a speaker that is discoverable but not pairable is worse than
    invisible, because it appears in the phone's list and then refuses.
    """
    a = _run("discoverable", "on" if on else "off", timeout=8.0)
    b = _run("pairable", "on" if on else "off", timeout=8.0)
    bad = [t for t in (a, b) if "Failed" in t]
    return bad[0].strip() if bad else ""
