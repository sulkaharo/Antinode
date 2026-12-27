"""Find the Antinode playback host on the local network.

The split setup is: a headless Pi runs the correction, and a desktop measures and designs
against it. That only feels good if the desktop can find the Pi without anyone reading an
IP address off a router page, so this is the discovery half of the `remote.py` agent.

Three mechanisms, cheapest first, and deliberately **no new dependency**:

1. **A remembered address.** Almost every session after the first. Confirmed with one HTTP
   request, so a stale entry degrades to the next step rather than hanging.
2. **`antinode.local`, resolved by the operating system.** macOS resolves `.local` through
   mDNSResponder, Windows 10 1703+ and 11 resolve it natively, and Raspberry Pi OS ships
   avahi to answer. This costs nothing and needs no library — which is the whole argument
   for it. It does require the Pi to be *named* `antinode`, which nothing here does for you:
   it needs root, so it is a documented one-liner (`sudo hostnamectl set-hostname antinode`)
   rather than something the installer does behind your back. Step 3 is what makes discovery
   work when nobody has run it.
3. **A UDP broadcast probe.** For networks where mDNS is filtered (plenty of corporate and
   some mesh wifi), for a Pi that was renamed, and for the case `.local` cannot express at
   all: *several* hosts, listed for the user to choose from.

⚠️ Not used: the `zeroconf` package. It is LGPL-2.1, which would put a licence obligation
into an Apache-2.0 project for something the OS already does in step 2; it is another wheel
inside the frozen Windows exe; and step 3 covers the cases step 2 misses with about twenty
lines and no dependency at all. The Pi still *advertises* over mDNS via a static avahi
service file, so any Bonjour browser sees it — that side is free.

The probe is intentionally trivial and unauthenticated. It reveals a hostname and port on
the local broadcast domain, which is the same thing mDNS does by design; nothing here grants
access, and the HTTP API is the thing that would need auth if it ever leaves a home LAN.
"""
from __future__ import annotations

import json
import socket
import threading

#: The conventional name for the playback host — what `push --host` has always suggested.
#: Only resolves if someone set the Pi's hostname to match; see the module docstring.
DEFAULT_HOST = "antinode.local"
DEFAULT_PORT = 8080

#: The probe. A question and an answer, both one datagram, on the same port number as the
#: HTTP server — UDP and TCP ports are separate namespaces, so reusing it keeps the whole
#: thing to a single number the user might have to change.
PROBE = b"ANTINODE?"
_REPLY_PREFIX = b"ANTINODE "


def resolve(host: str, timeout: float = 1.5) -> str | None:
    """Resolve a hostname to an IP, giving up after `timeout`.

    `getaddrinfo` has no timeout parameter and blocks in C, so it cannot be interrupted —
    it is run on a throwaway daemon thread and abandoned if it is slow. That matters for
    `.local` names specifically: an unanswered mDNS query can sit for seconds, which would
    otherwise be seconds of frozen GUI on a network with no Pi on it.
    """
    out: list[str] = []

    def go():
        try:
            out.append(socket.getaddrinfo(host, None, socket.AF_INET)[0][4][0])
        except (OSError, IndexError):
            pass

    t = threading.Thread(target=go, daemon=True)
    t.start()
    t.join(timeout)
    return out[0] if out else None


def describe(host: str, port: int = DEFAULT_PORT, timeout: float = 1.5) -> dict | None:
    """Ask one host whether it is an Antinode agent. Its `/agent/hello`, or None.

    This is what makes a remembered address trustworthy: it distinguishes "the Pi is there"
    from "something answers on port 8080", which on a home network could be any number of
    other appliances.
    """
    import urllib.error
    import urllib.request
    # Connect to the IPv4 address, not the name. A `.local` (and other) name resolves to an
    # IPv6 record too, and the HTTP client tries IPv6 first -- which on a v4-only LAN hangs
    # until the timeout, then falls back to IPv4, so a remembered host took seconds to confirm
    # on boot. gethostbyname returns only the A record, so this connects straight to IPv4.
    ip = host
    if not (all(ch in "0123456789." for ch in host) or ":" in host):
        try:
            ip = socket.gethostbyname(host)
        except OSError:
            ip = host
    url = f"http://{ip}:{port}/agent/hello"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            d = json.load(r)
    except (urllib.error.URLError, OSError, ValueError, TimeoutError):
        return None
    if not isinstance(d, dict) or d.get("app") != "antinode":
        return None
    d["host"] = host
    d["port"] = int(d.get("port") or port)
    d["address"] = f"{host}:{d['port']}"
    return d


def lan_ip() -> str:
    """This machine's LAN address, via a UDP socket that is never actually sent on.

    `gethostbyname(gethostname())` returns 127.0.0.1 on plenty of systems, so the usual
    trick is used instead: ask the routing table which local address *would* be used to
    reach the internet.
    """
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except OSError:
        return ""
    finally:
        s.close()


#: Addresses used only to ask the routing table "what source address would you use for
#: this?" — a connected UDP socket sends no packet. Several, because one is not enough on a
#: machine running a VPN: Tailscale and friends capture the default route *and* routes for
#: the RFC1918 ranges, so every one of those probes returns the VPN's address and the real
#: LAN interface stays invisible. 169.254.0.0/16 is the one that cannot be captured — a VPN
#: has no reason to route link-local — so it is what reveals the LAN address on a machine
#: where everything else points at the tunnel. Measured on this project's own Mac, where the
#: first four all return the Tailscale address and only the last returns 192.168.x.
_ROUTE_PROBES = ("8.8.8.8", "169.254.1.1", "192.168.0.1", "10.0.0.1", "172.16.0.1")


def local_addresses() -> list[str]:
    """Every local IPv4 address we can find, without a dependency.

    The standard library has no interface-enumeration API, so this asks the routing table
    for the source address it would use towards each of `_ROUTE_PROBES` and returns the
    union. Not guaranteed complete — that would need `getifaddrs`, which means either a C
    extension or parsing `ifconfig` — but it finds the addresses that matter: the default
    route's, and the LAN's even when a VPN owns the default route.
    """
    out: list[str] = []
    for probe in _ROUTE_PROBES:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect((probe, 9))
            ip = s.getsockname()[0]
        except OSError:
            continue
        finally:
            s.close()
        if ip and ip != "0.0.0.0" and not ip.startswith("127.") and ip not in out:
            out.append(ip)
    return out


def _probe_targets(port: int) -> list[tuple[str | None, str]]:
    """(bind address, destination) pairs to probe; bind None = do not bind.

    More than one, because no single strategy works everywhere:

    * **unbound to 255.255.255.255** — the textbook broadcast. Works on Linux and Windows.
    * **bound to each local address, to 255.255.255.255** — required on macOS, where the
      unbound send fails immediately with EADDRNOTAVAIL: the kernel will not choose an
      interface for a limited broadcast. Measured, not guessed — on this project's Mac the
      unbound form raises and the bound form gets a reply. One per address, since binding to
      a VPN address broadcasts into the tunnel and reaches no Pi.
    * **127.0.0.1** — an agent on this same machine, a real setup (one desktop that both
      designs and plays) that no broadcast reaches: macOS loops back neither a limited nor a
      subnet broadcast to a local socket.

    Notably absent: the subnet broadcast address (192.168.x.255). It needs a netmask, which
    the standard library will not provide without parsing `ifconfig`, and it was measured to
    draw no reply on macOS anyway — so it would be both fragile and useless on the platform
    that most needs the help.
    """
    out: list[tuple[str | None, str]] = [(None, "255.255.255.255")]
    out += [(ip, "255.255.255.255") for ip in local_addresses()]
    out.append((None, "127.0.0.1"))
    return out


def _probe_one(bind: str | None, target: str, port: int, timeout: float,
               found: dict, lock: threading.Lock) -> None:
    """Send one probe and collect replies until the deadline. Never raises."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.settimeout(0.2)
        if bind:
            s.bind((bind, 0))
        s.sendto(PROBE, (target, port))
    except OSError:
        s.close()
        return                  # this strategy is unavailable here; the others may work
    try:
        deadline = _monotonic_deadline(timeout)
        while _monotonic_left(deadline) > 0:
            try:
                data, addr = s.recvfrom(4096)
            except (socket.timeout, TimeoutError):
                continue
            except OSError:
                return
            if not data.startswith(_REPLY_PREFIX):
                continue
            try:
                d = json.loads(data[len(_REPLY_PREFIX):].decode("utf-8", "replace"))
            except ValueError:
                continue
            if not isinstance(d, dict) or d.get("app") != "antinode":
                continue
            d["host"] = addr[0]
            d["port"] = int(d.get("port") or port)
            d["address"] = f"{d['host']}:{d['port']}"
            with lock:
                found.setdefault(d["address"], d)
    finally:
        s.close()


def broadcast_probe(port: int = DEFAULT_PORT, timeout: float = 1.0) -> list[dict]:
    """Probe the LAN and collect every agent that answers.

    Every strategy runs concurrently, so the whole thing costs one `timeout` rather than one
    per strategy, and each listens for the full duration instead of stopping at the first
    reply — finding two Pis and saying so beats silently picking one.
    """
    found: dict[str, dict] = {}
    lock = threading.Lock()
    threads = [threading.Thread(target=_probe_one,
                                args=(bind, target, port, timeout, found, lock),
                                daemon=True)
               for bind, target in _probe_targets(port)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout + 0.5)
    with lock:
        # Loopback last, so that when the same agent answers on several addresses the
        # routable one is the entry that survives dedup upstream.
        return sorted(found.values(),
                      key=lambda d: (d["host"].startswith("127."), d["address"]))


def find_agents(remembered: str = "", port: int = DEFAULT_PORT,
                timeout: float = 1.0) -> list[dict]:
    """Every agent we can find, best candidate first.

    Order is deliberate: a remembered host that still answers comes first even if a
    broadcast finds others, because the user already chose it.
    """
    out: list[dict] = []
    seen: set[tuple[str, int]] = set()

    def add(d):
        """Add unless this is a host we already have.

        Keyed on the hostname the agent reports about *itself*, not the string used to reach
        it. One machine is routinely reachable several ways — `antinode.local`, its LAN
        address, and 127.0.0.1 if it is this same computer — and listing those as three Pis
        turns discovery into a quiz. Falls back to the resolved IP when a reply carries no
        hostname.
        """
        if not d:
            return
        key = (d.get("hostname") or resolve(d["host"], 0.7) or d["host"], d["port"])
        if key in seen:
            # Same machine, different route. Keep the routable address over 127.0.0.1: the
            # loopback one cannot be handed to anyone else, cannot be shared with a phone,
            # and stops working the moment the agent moves. Not left to the caller's sort
            # order, because that made this depend on who called it.
            if d["host"].startswith("127."):
                return
            for i, prev in enumerate(out):
                if prev is not d and (prev.get("hostname") or prev["host"], prev["port"]) \
                        == key and prev["host"].startswith("127."):
                    out[i] = d
                    return
            return
        seen.add(key)
        out.append(d)

    if remembered:
        host, _, p = remembered.partition(":")
        add(describe(host, int(p) if p.isdigit() else port, timeout))
    # Report a `.local` hit under the *name*, not the address it resolved to: the name
    # survives a DHCP lease change, which is most of the reason to prefer it.
    if resolve(DEFAULT_HOST, timeout):
        add(describe(DEFAULT_HOST, port, timeout))
    for d in broadcast_probe(port, timeout):
        add(d)
    # Loopback last: discovery exists to find the host that is somewhere else, so a local
    # agent is a legitimate but less interesting answer than the Pi across the room.
    out.sort(key=lambda d: d["host"].startswith("127."))
    return out


# ---- the agent side: answer probes ------------------------------------------


def serve_probes(info_fn, port: int = DEFAULT_PORT) -> threading.Thread | None:
    """Answer broadcast probes forever on a daemon thread. Returns it, or None.

    `info_fn()` supplies the reply payload, called per probe so it can report live state.
    Failing to bind is not an error worth stopping the server for — discovery is a
    convenience, and the host is still reachable by address.
    """
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("", port))
    except OSError:
        return None

    def loop():
        while True:
            try:
                data, addr = s.recvfrom(2048)
            except OSError:
                return
            if not data.startswith(PROBE):
                continue
            try:
                payload = json.dumps(info_fn()).encode()
                s.sendto(_REPLY_PREFIX + payload, addr)
            except (OSError, ValueError, TypeError):
                continue

    t = threading.Thread(target=loop, daemon=True, name="antinode-discovery")
    t.start()
    return t


def _monotonic_deadline(timeout: float) -> float:
    import time
    return time.monotonic() + timeout


def _monotonic_left(deadline: float) -> float:
    import time
    return deadline - time.monotonic()
