# Program sources: hardware in, AirPlay, Bluetooth, UPnP

What the user asked for: *"a user selects the hardware input and we play audio from that selected
hardware device, but automatically switch to AirPlay or Bluetooth if music is being streamed to
either, then switch back to the hardware input when streaming stops."*

## The constraint everything follows from

The bus — `hw:Loopback,0,0` written, `hw:Loopback,1,0` read — admits **exactly one writer**. The tee
reads it and fans it out to the engines and the live tap; everything downstream of the tee cares
only about the bus (see `feeder.py`).

Today shairport-sync writes the bus *directly* (`output_device = "plughw:Loopback,0,0"`), and the
feeder writes the same device when a hardware input is selected. They contend for one slot, and
whoever opens first wins. That is why a measurement has to pause the feeder, and why a probe
returns `Device or resource busy` when AirPlay happens to be holding it.

Two sources cannot be made to share the slot. So the slot needs an **owner**.

## Shape

Every producer gets its own cable. One arbiter decides which cable reaches the bus.

```
  shairport-sync   ──→ plughw:Loopback,0,6 ─┐
  bluealsa-aplay   ──→ plughw:Loopback,0,7 ─┤
  a hardware input     (read directly)      ─┤   ARBITER   ──→ plughw:Loopback,0,0   [the BUS]
                                             │  (feeder.py)
                                             ┘
  BUS ──→ tee (reads hw:Loopback,1,0) ──→ fan-outs 1, 2  → engines
                                       └─→ fan-out  3    → live tap
```

Cable budget, and it fits exactly in snd-aloop's eight subdevices:

| cable | use |
|---|---|
| 0 | the bus |
| 1, 2 | engine fan-outs (one per output card) |
| 3 | live tap |
| 4, 5 | spare engine fan-outs, for a third and fourth card (`remote._FANOUTS`) |
| 6 | AirPlay |
| 7 | Bluetooth |

**And that is why UPnP is on a second card.** The budget above fits snd-aloop's eight subdevices
exactly — which is not a coincidence, it is the reason the fan-outs and cables were numbered this
way. A third streaming source has nowhere to go, and the two ways to make room are both worse than
another card: taking a spare fan-out silently removes a future output card, and renumbering breaks
every device string written into a config, a unit or a docstring.

`linux/antinode-loopback.conf` therefore asks snd-aloop for two cards, named rather than numbered
(`Loopback`, `Loopback2`) for the reason `devices.card_id` exists — a USB DAC plugged in at boot
shuffles indices and names survive it. UPnP writes `plughw:Loopback2,0,0` and the arbiter reads
`hw:Loopback2,1,0`, which is the same contract every other cable has.

| card 2 cable | use |
|---|---|
| 0 | UPnP / DLNA (`gmediarender`) |
| 1–7 | free, for whatever the fourth streaming source turns out to be |

**The renderer is `gmediarender`, not ours.** SSDP, SOAP, AVTransport, RenderingControl and a
decoder for every container a controller might push is a protocol stack, not glue — the same
argument that says shairport-sync is not reimplemented here either. What this project adds is the
part nobody else can: putting the result on a bus that is room-corrected.

⚠️ **A controller's volume is a SOURCE TRIM, not the master.** `RenderingControl` attenuates the
stream before it reaches the bus, so it rides with this source; the appliance's master fader rides
with the room and has a physical knob on it. Two controls at two points in the chain doing two
jobs — which is why this is not an instance of "a value with two owners", and why the unit pins
gmediarender's initial volume at 0 dB rather than trying to mirror the master into it.

## Who is active

**Read from `/proc/asound/Loopback/pcm0p/sub{N}/status`.** A streaming source's writer opens its
cable when a session starts and closes it when the session ends, so `RUNNING` versus `closed` is the
activity signal — the same fact this project already reads for every other question about a device
(`devices.running`). No D-Bus, no shairport metadata pipe, no bluez internals: nothing to break when
either daemon is upgraded, and nothing to install.

Two refinements the raw open-state needs:

* **A hold.** shairport keeps the device open between tracks and for a while after a session ends.
  Switching away the instant a cable goes quiet, and back the instant it returns, would flap. A
  source stays selected for `HOLD_S` after it stops looking active.
* **Silence does not mean idle.** A paused AirPlay session still holds its cable. That is correct
  behaviour to honour — the user paused, they did not leave — so the hold is on the OPEN state, not
  on the signal level. A source that closes its cable has genuinely finished.

## Priority

1. **Measurement** — preempts everything. Already implemented as `feeder.pause()`.
2. **AirPlay**, **Bluetooth** — whichever became active most recently, so the second person to start
   streaming wins, which is what "switch to whoever is playing" means in a room with two people.
3. **The selected hardware input** — the fallback, and what plays when nothing is streaming.

A hardware input is always "available" and never "active": it cannot be asked whether anyone is
listening to the turntable, and a source that always claims to be active would never yield.

## Switching

The arbiter's answer changes; the feeder restarts its `antinode-tee` child on the new source. That
is a ~100 ms gap in the audio, which is the right trade: AirPlay and Bluetooth both buffer far more
than that before their first sample, so a listener hears the new stream start, not a glitch in it.

This reuses the supervised child `feeder.py` already runs. Nothing new copies audio; the only new
thing is the decision about what to copy, and that is pure Python, tested without hardware.

## Bluetooth

⚠️ **One owner for A2DP.** PipeWire's bluez monitor registers media endpoints with BlueZ, and so
does bluealsa; whichever registers first wins. That made Bluetooth intermittent in the worst way --
BlueZ created a transport on connect and bluealsa reported no PCM for it, so the appliance saw a
connected device that never produced a sample, and the same phone worked yesterday. The setup
script disables wireplumber's bluez monitor.

`bluez-alsa` (`bluealsa`) provides the A2DP sink and `bluealsa-aplay` writes the decoded stream to
an ALSA device — cable 7. BlueZ itself is already running on the appliance.

**Pairing for a room, not for one owner.** The appliance is a shared object, so:

* the adapter is permanently `discoverable` and `pairable` — no pairing "window" to be inside;
* an agent with `NoInputNoOutput` capability accepts pairing without a PIN ("Just Works");
* a device is `trusted` the moment it pairs, so it reconnects on its own afterwards;
* many devices stay paired; A2DP carries one at a time, and the most recent connection wins.

The trade is deliberate and worth stating: anyone within Bluetooth range can pair. For a living-room
speaker that is the point — the alternative is that a guest cannot play anything without someone
finding the admin UI. The UI lists paired devices and can forget any of them, and can turn
discoverability off for anyone who wants the stricter posture.
