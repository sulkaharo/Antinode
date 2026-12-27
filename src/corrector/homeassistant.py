"""Publish the appliance to Home Assistant over MQTT, discovered rather than configured.

Point it at a broker and an **Antinode** device appears in Home Assistant with its transport,
master level, correction profile and programme, with nothing to add to `configuration.yaml`. That
is the whole design goal: this is an appliance, and an appliance that needs sixty lines of YAML to
show up is not one.

**Why MQTT and not a REST sensor or a custom integration.** Home Assistant's MQTT integration
supports *discovery* -- a retained JSON message describes the device and HA creates the entities.
Nothing else in HA does that without writing an integration and asking the user to install it. The
cost is a broker, which every HA install that talks to anything already has.

**There is no MQTT `media_player`**, checked rather than assumed: HA's MQTT discovery covers
sensor, switch, number, select, binary_sensor and about twenty more, and `media_player` is not
among them. So this publishes the *controls* -- a switch, a number, two selects -- under one HA
device, which is what actually gets used. A media card, if wanted, is a `universal` media_player in
YAML composing these entities, and that is a choice for whoever wants it rather than something the
appliance should presume. Track titles are better taken from shairport-sync's own MQTT output than
invented here.

**The ownership rule applies to Home Assistant exactly as it does to the desktop.** HA becomes a
third client after the Mac and the phone remote, and the rule that makes a third client safe is the
one the other two now follow: the appliance owns the value, a client REFLECTS it, and writes only
when a person actually asks for something. So this publishes state on a slow tick and acts only on
a command topic. It never pushes a cached value on connect -- doing that from the desktop is what
once dropped the Pi to near-silence a second after the app opened.

**It must not become the fault.** Nothing here touches the audio path, the filesystem, or the
engine's threads: one background thread, a five-second tick, and the same `/api`-level calls the
web remote makes. `paho-mqtt` is an OPTIONAL dependency and its absence is a "not available", never
an error -- an appliance whose music stops because a broker went away would be a worse appliance
than one with no Home Assistant support at all.

**Broker discovery, in the style of `discover.py`.** No `zeroconf` dependency, for the licence
reason recorded there. `--mqtt` names a broker explicitly; without it this tries the conventional
`.local` names the operating system already resolves, and gives up quietly.
"""
from __future__ import annotations

import json
import threading

#: Where HA listens for discovery. Configurable in HA, almost never changed.
DISCOVERY_PREFIX = "homeassistant"

#: Tried in order when no broker is named. `homeassistant.local` is what the Mosquitto add-on
#: answers to on a stock HA OS install; the rest are what a hand-rolled broker is usually called.
#: Same argument as `discover.py`: the OS resolves `.local` already, so this costs no dependency.
DEFAULT_BROKERS = ("homeassistant.local", "mqtt.local", "mosquitto.local", "localhost")
DEFAULT_PORT = 1883

#: How often state is republished. Slow on purpose -- HA is a dashboard, not a meter, and the
#: appliance already has a real telemetry path for anything that needs to move faster.
TICK_S = 5.0

#: How long `start()` waits for the broker's CONNACK before reporting what it knows. Short: this
#: runs during service startup and must not hold the appliance's boot on a network round trip.
CONNECT_TIMEOUT_S = 4.0

#: The master fader's usable range, in dB, and the step the HA slider moves in. Published as dB
#: rather than as a 0-1 fraction so there is ONE owner for what a level means: a fraction would put
#: the dB-to-linear curve in HA's YAML as a second opinion, and two opinions about a level is the
#: bug this project keeps paying for.
VOLUME_MIN_DB, VOLUME_MAX_DB, VOLUME_STEP_DB = -60.0, 0.0, 0.5


def _slug(text: str) -> str:
    """A topic-safe token. MQTT topics may not contain `+`, `#` or a leading `$`."""
    return "".join(c if (c.isalnum() or c in "-_") else "_" for c in str(text)).strip("_") or "x"


class Bridge:
    """One MQTT connection, publishing this appliance and acting on what HA sends back.

    Constructed with callables rather than importing `remote`, so it can be tested without a
    server, a broker or an engine -- and so it cannot reach past the API surface a client is
    supposed to use. That is the same boundary the phone remote has.
    """

    def __init__(self, node: str, state, command, host: str = "", port: int = DEFAULT_PORT,
                 username: str = "", password: str = "") -> None:
        self.node = _slug(node)
        self.state = state              # () -> dict, the /api/state payload
        self.command = command          # (kind, value) -> str; "" or why not
        self.host, self.port = host, int(port)
        self.username, self.password = username, password
        self.client = None
        self.error = ""
        self._connected = threading.Event()
        self._last: dict = {}
        self._announced_profiles: list = []
        self._stop = threading.Event()

    # ---- topics ---------------------------------------------------------------------------
    @property
    def base(self) -> str:
        return f"antinode/{self.node}"

    @property
    def availability(self) -> str:
        return f"{self.base}/available"

    def topic(self, leaf: str) -> str:
        return f"{self.base}/{leaf}"

    # ---- the discovery payload ------------------------------------------------------------
    def discovery(self, profiles: list | None = None) -> dict:
        """The single retained message that makes HA create every entity.

        Device-based discovery (`homeassistant/device/<node>/config`): one message, one device,
        several components. The older per-component form works too and sends five messages that
        each have to repeat the device block -- five chances for them to disagree about what the
        device is called.

        Keys are the short forms HA documents (`dev`, `o`, `cmps`, `p`) because that is what its
        own examples use; the long names are accepted but nobody reading HA's docs will recognise
        them.
        """
        profiles = list(profiles or [])
        uid = f"antinode_{self.node}"

        def cmp(platform: str, key: str, name: str, **rest) -> dict:
            out = {"p": platform, "name": name, "unique_id": f"{uid}_{key}",
                   "state_topic": self.topic(key)}
            out.update(rest)
            return out

        return {
            "dev": {
                "ids": uid,
                "name": "Antinode",
                "mf": "Antinode",
                "mdl": "Room correction appliance",
                "cu": f"http://{self.node}:8080/",
            },
            # HA shows this as "provided by", and it is how a support URL reaches whoever is
            # looking at a misbehaving entity at midnight.
            "o": {"name": "antinode", "url": "https://github.com/sulkaharo/Antinode"},
            "avty_t": self.availability,
            "cmps": {
                "transport": cmp(
                    "switch", "transport", "Playback",
                    command_topic=self.topic("transport/set"),
                    payload_on="ON", payload_off="OFF", icon="mdi:speaker"),
                "volume": cmp(
                    "number", "volume", "Master volume",
                    command_topic=self.topic("volume/set"),
                    min=VOLUME_MIN_DB, max=VOLUME_MAX_DB, step=VOLUME_STEP_DB,
                    unit_of_measurement="dB", mode="slider", icon="mdi:volume-high"),
                "profile": cmp(
                    "select", "profile", "Correction profile",
                    command_topic=self.topic("profile/set"),
                    # HA refuses a select whose current value is not in its options, and an
                    # appliance with no profiles yet is a legitimate state rather than an error.
                    options=profiles or ["(none)"], icon="mdi:tune-variant"),
                "mode": cmp(
                    "select", "mode", "Correction",
                    command_topic=self.topic("mode/set"),
                    options=["corrected", "passthrough"], icon="mdi:waveform"),
                "programme": cmp(
                    "sensor", "programme", "Programme", icon="mdi:surround-sound"),
                "source": cmp(
                    "sensor", "source", "Source", icon="mdi:import"),
                "problem": cmp(
                    "binary_sensor", "problem", "Signal path",
                    device_class="problem", payload_on="ON", payload_off="OFF"),
            },
        }

    # ---- what HA is shown -----------------------------------------------------------------
    def snapshot(self) -> dict:
        """{topic-leaf: payload} for the current state. Pure, so it can be tested directly."""
        s = self.state() or {}
        running = str(s.get("running") or "")
        prog = s.get("programme") or {}
        return {
            "transport": "ON" if running else "OFF",
            # The dB the appliance is actually at. Rounded to the step HA offers, or the slider
            # jitters against a value it cannot express.
            "volume": f"{round(float(s.get('volume') or 0.0) / VOLUME_STEP_DB) * VOLUME_STEP_DB:g}",
            "profile": str(s.get("profile") or "(none)"),
            "mode": running or "passthrough",
            "programme": str(prog.get("playing") or prog.get("name") or "-"),
            "source": str(s.get("source") or prog.get("name") or "-"),
            "problem": "ON" if (s.get("path_problems") or s.get("error")) else "OFF",
        }

    # ---- what HA sends back ---------------------------------------------------------------
    #: Command topic leaf -> the `command` kind it maps to. A table rather than a chain of ifs so
    #: the set of things Home Assistant may do to the stereo is one readable list.
    COMMANDS = {"transport/set": "transport", "volume/set": "volume",
                "profile/set": "profile", "mode/set": "mode"}

    def on_command(self, leaf: str, payload: str) -> str:
        """Act on one command topic. Returns "" or why not; never raises.

        Everything HA can do is here, and it is deliberately short. A command topic is the only
        path by which Home Assistant may change anything -- the state tick is read-only, so a
        dashboard merely being open cannot move the room.
        """
        kind = self.COMMANDS.get(leaf)
        if not kind:
            return f"unknown command topic {leaf!r}"
        text = (payload or "").strip()
        try:
            if kind == "volume":
                db = float(text)
                if not VOLUME_MIN_DB <= db <= VOLUME_MAX_DB:
                    return f"{db} dB is outside the published range"
                return self.command("volume", db)
            if kind == "transport":
                return self.command("transport", text.upper() == "ON")
            if kind == "mode":
                if text not in ("corrected", "passthrough"):
                    return f"unknown mode {text!r}"
                return self.command("mode", text)
            if kind == "profile":
                return "" if text == "(none)" else self.command("profile", text)
        except (TypeError, ValueError) as e:
            return f"{leaf}: {e}"
        return ""

    # ---- the connection -------------------------------------------------------------------
    def _resolve(self) -> tuple:
        """(host, port) of a reachable broker, or ("", 0). Named broker first, then convention.

        A plain TCP connect, not an MQTT handshake: this only has to answer "is something
        listening", and a broker that listens but rejects the credentials is a different failure
        with a different message.
        """
        import socket

        candidates = [(self.host, self.port)] if self.host else \
            [(h, DEFAULT_PORT) for h in DEFAULT_BROKERS]
        for host, port in candidates:
            try:
                with socket.create_connection((host, port), timeout=1.5):
                    return host, int(port)
            except OSError:
                # DELIBERATELY silent, and not an oversight (docs/agent-todo.md G8). This is a
                # PROBE across candidate brokers: "no broker here" is the normal answer for every
                # host but one, and reporting it would print two failures on every successful
                # discovery. The caller reports the outcome -- ("", 0) -- which is the fact that
                # matters. Absence is only worth a line when something expected it to be present.
                continue
        return "", 0

    def start(self) -> str:
        """Connect and serve in the background. "" or why not -- never raises, never blocks long.

        Absence is not failure. No `paho-mqtt`, no broker, no credentials: each returns a sentence
        that `/agent/*` can report, and the appliance goes on playing music. That is the whole
        reason this is a separate thread with its own error string rather than something `run()`
        depends on.
        """
        try:
            import paho.mqtt.client as mqtt
        except ImportError:
            self.error = ("paho-mqtt is not installed, so Home Assistant discovery is off "
                          "(pip install 'antinode[ha]')")
            return self.error
        host, port = self._resolve()
        if not host:
            self.error = ("no MQTT broker found -- tried " + ", ".join(DEFAULT_BROKERS)
                          if not self.host else f"no MQTT broker at {self.host}:{self.port}")
            return self.error

        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                        client_id=f"antinode-{self.node}")
        if self.username:
            c.username_pw_set(self.username, self.password)
        # The appliance's own funeral notice. Without it HA shows the last state it saw forever,
        # and a stereo that is off but reads "playing" is worse than one that reads "unavailable".
        c.will_set(self.availability, "offline", retain=True)
        c.on_connect = self._on_connect
        c.on_message = self._on_message
        try:
            c.connect_async(host, port, keepalive=60)
            c.loop_start()
        except OSError as e:
            self.error = f"could not reach the MQTT broker at {host}:{port}: {e}"
            return self.error
        self.client, self.host, self.port = c, host, port

        # WAIT for the CONNACK before claiming anything. `connect_async` only opens a socket, so it
        # succeeds against a broker that is about to refuse the credentials -- and the first version
        # of this returned "" there and printed "published to homeassistant.local:1883" while the
        # broker was answering "Not authorized". **Announcing success before the thing has
        # succeeded is this project's signature failure**, and writing it into a brand new module
        # is how it keeps coming back. The reconnect loop stays running either way: a broker that
        # is down at boot and up ten minutes later should just start working.
        if not self._connected.wait(CONNECT_TIMEOUT_S):
            self.error = self.error or (
                f"the MQTT broker at {host}:{port} did not answer within {CONNECT_TIMEOUT_S:g}s")
        threading.Thread(target=self._tick, daemon=True).start()
        return self.error

    def stop(self) -> None:
        self._stop.set()
        if self.client:
            try:
                self.client.publish(self.availability, "offline", retain=True)
                self.client.loop_stop()
                self.client.disconnect()
            except Exception:
                pass

    def _on_connect(self, client, _userdata, _flags, reason, _props=None) -> None:
        if getattr(reason, "is_failure", False):
            # "Not authorized" is what a stock Home Assistant Mosquitto says to an anonymous
            # client, and it is the answer most people will get first. Name the fix in the message
            # rather than the code: nobody reads a module docstring at boot.
            self.error = (f"the MQTT broker refused the connection: {reason}. Set "
                          f"ANTINODE_MQTT_USER and ANTINODE_MQTT_PASS (a Home Assistant user "
                          f"account works) in the service environment.")
            self._connected.set()
            return
        self.error = ""
        self._connected.set()
        self._announce(force=True)
        for leaf in self.COMMANDS:
            client.subscribe(self.topic(leaf), qos=1)
        client.publish(self.availability, "online", retain=True)

    def _on_message(self, _client, _userdata, msg) -> None:
        leaf = msg.topic[len(self.base) + 1:]
        why = self.on_command(leaf, msg.payload.decode("utf-8", "replace"))
        if why:
            print(f"  home assistant: {leaf} refused -- {why}", flush=True)
        # Answer with the state the appliance ACTUALLY reached, not with what was asked for. An
        # optimistic echo is how a slider ends up showing a level the room is not playing at.
        self._publish(force=True)

    def _announce(self, force: bool = False) -> None:
        """(Re)publish discovery. Retained, so HA rebuilds the device after its own restart.

        Republished when the profile list changes, because the profile `select`'s options are part
        of the discovery payload -- a profile saved from the desktop should appear in HA without
        anyone restarting anything.
        """
        profiles = list((self.state() or {}).get("profiles") or [])
        if not force and profiles == self._announced_profiles:
            return
        self._announced_profiles = profiles
        self.client.publish(f"{DISCOVERY_PREFIX}/device/{self.node}/config",
                            json.dumps(self.discovery(profiles)), retain=True)

    def _publish(self, force: bool = False) -> None:
        """Publish what changed. Retained, so a restarted HA sees the truth before the next tick.

        Only the differences: this runs every five seconds forever, and a broker is a shared
        resource on somebody's home network. Same instinct as aggregating the tee's log lines.
        """
        try:
            now = self.snapshot()
        except Exception as e:
            self.error = f"could not read the appliance state: {e}"
            return
        for leaf, value in now.items():
            if force or self._last.get(leaf) != value:
                self.client.publish(self.topic(leaf), value, retain=True)
        self._last = now

    def _tick(self) -> None:
        while not self._stop.wait(TICK_S):
            try:
                self._announce()
                self._publish()
            except Exception as e:                # a broker hiccup must never end the loop
                self.error = str(e)
