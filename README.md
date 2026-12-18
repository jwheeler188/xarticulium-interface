# Xarticulium Interface

A [Reticulum](https://reticulum.network) interface for the Xara (VARA-compatible) HF and FM modem.

**Beta.** Tested in simulation with RNS 1.6.1 and Xara 0.1.4a; first on-air tests between two stations on 40 m have begun.

It has two ways of working, and every station on a channel must use the same one:

- **Shared:** every station on frequency hears every packet. Simple, but always at Xara's slow broadcast speed.
- **Link:** a Xara connection to one listed station at a time, made when there is traffic. Much faster for anything larger
  than a short message.

## Before you connect a radio

Reticulum transmits by itself (announces, path requests, retries) and encrypts most traffic. Many countries, including the
US, restrict encrypted messages on amateur bands. Check the rules for your licence and frequency first.

## Install

1. Get Xara running with your radio. **FM stations need a patched Xara** (see below). The source in
   [yaesu-netradio](https://github.com/jwheeler188/yaesu-netradio/tree/HEAD/third_party/xara) has the patches, if you
   download it after 16 December 2026.
2. Copy `XarticuliumInterface.py` to `~/.reticulum/interfaces/`.
3. Add one of the blocks below to `~/.reticulum/config` and restart Reticulum.

### Shared

```
[[Xarticulium]]
  type = XarticuliumInterface
  enabled = yes
  radio = fm            # or hf
  callsign = N0CALL
```

### Link

```
[[Xarticulium]]
  type = XarticuliumInterface
  enabled = yes
  radio = fm            # or hf
  access = link
  callsign = N0CALL
  [[[Alice]]]
    callsign = N1CALL
    hash = 00112233445566778899aabbccddeeff
  [[[Bob]]]
    callsign = N2CALL-7
    hash = ffeeddccbbaa99887766554433221100
```

Each station logs its own hash at startup ("this station's hash, for other stations' peer lists"). Swap hashes with the
other operators, and list each other.

- **The hash decides who gets in.** Both ends sign a random challenge before any Reticulum packet passes. A station with the
  right callsign but the wrong key is refused. The callsign is only used to place the call.
- The check happens once, at the start of each link. It does not protect against someone interfering with the signal later.
- One station can list several others and act as a hub. Set `enable_transport = yes` there. It links with one station at a
  time and takes turns when several have traffic.
- Announces go to each listed station separately, so each announce can cause one call per station.

All other settings are listed at the top of `XarticuliumInterface.py`.

## FM needs a patched Xara

Stock Xara 0.1.3 hears open-squelch hiss as a busy channel, so this interface would wait and rarely transmit. Closing the
squelch should avoid that, but it is untested. HF is not affected.

To patch stock 0.1.3 yourself, run `patch -p1` in its source folder with these, in this order, then rebuild:

1. `xara-0.1.4-fm-busy.patch`, from yaesu-netradio's `third_party` folder
2. `xara-0.1.4a-fm-retune.patch`, from the same folder. Skip the file it can't find, `ABOUT-THIS-COPY.md`. This one only
   works when Xara keys the radio through rigctld.
3. `xara-fm-busy-long-signal.patch`, from this repository. Without it, FM can stick on "busy" for about a minute after a
   long run of packets.

If you can't patch, `use_command_port = no` makes shared mode work, but then it can't tell when the channel is busy.

## Speed in simulation

Clean channel, with Xara's registered speeds on. Real radios will be slower.

Raw modem, in bits per second, not counting the time to set up a link (about 2 s on FM, 8 s on HF):

| Data     | FM shared | FM link, wide | FM link, narrow | HF shared | HF link 500 | HF link 2300 | HF link 2750 |
|----------|-----------|---------------|-----------------|-----------|-------------|--------------|--------------|
| 500 B    | 430       | 559           | 559             | 75        | 262         | 253          | 253          |
| 2,000 B  | same      | 2,235         | 2,225           | same      | 660         | 810          | 803          |
| 10,000 B | same      | 6,395         | 4,484           | same      | 1,132       | 2,443        | 2,811        |
| 40,000 B | same      | 12,559        | 8,222           | same      | 1,304       | 4,484        | 5,058        |

Shared was measured with packets up to 516 bytes; its speed is fixed. With registered speeds off, links top out near 1,100
on FM and 150 on HF 2300.

Whole Reticulum transfers, including its own back-and-forth, on a link that is already up:

| Data     | FM shared  | FM link, wide | HF shared  | HF link 2300 |
|----------|------------|---------------|------------|--------------|
| 1,000 B  | 62 s       | 16 s          | 204 s      | 24 s         |
| 5,000 B  | 190 s      | 23 s          | not tested | 39 s         |
| 40,000 B | not tested | 75 s          | not tested | 145 s        |

Opening a link adds identity checking: 16 to 22 s the first time two stations meet, and about 10 s after that on FM.

Through a hub is much slower, because the hub has to hang up and call the next station for every exchange. Fetching
1,000 bytes took 75 s on FM and 151 s on HF.

## LXMF messages (Sideband, NomadNet, MeshChatX)

Tested with LXMF 1.3.1, which allows for slow links by itself. Older versions are untested and may give up too early.

Simulated delivery times, including the confirmation:

| Message                          | FM shared | FM link | HF shared | HF link 2300 |
|----------------------------------|-----------|---------|-----------|--------------|
| 60 bytes, path already known     | 20 s      | 15 s    | 92 s      | 17 s         |
| 3,000 bytes                      | 125 s     | 31 s    | 491 s     | 46 s         |

**If you reach the radio through another node**, for example over TCP to a gateway, your own node can't see the slow radio
hop and LXMF gives up after about a minute. In the simulator this lost one message in three on FM and all of them on HF. Add
these lines to the TCP interface on the node without the radio:

```
  bitrate = 20          # 40 if the radio is FM
  fixed_mtu = 4096
```

With them every test message arrived. They make that node wait longer for everything it does over that connection, and they
do not slow the data itself. Don't leave out `fixed_mtu`: with a low `bitrate` alone, RNS 1.6.1 keeps dropping the connection.

## Good to know

- Only one program at a time can use Xara's command port (8300). Link mode needs it, so Pat or VarAC can't use that Xara
  while Reticulum is running. Shared mode can give it up with `use_command_port = no`, but then it guesses at timing and can
  transmit over other stations: Xara itself only checks for a clear channel on FM and on HF at 500 Hz.
- An accepted connection doesn't prove Xara is there: an SSH tunnel accepts while Xara is down, and Xara accepts an 11th
  KISS client only to close it. So the interface asks Xara's command port for its `VERSION` and logs the answer, and
  drops and retries a command port that stays silent for 150 s (Xara sends `IAMALIVE` every 60 s). In shared mode the
  first frame Xara reports sending proves the KISS port leads to the same Xara, and if Xara never reports sending one,
  the log says so. With `use_command_port = no` none of this can be checked, and the log says that too.
- Xara's KISS port takes up to 10 programs at once; its command and data ports take one each.
- **HF shared: start Xara with `--ptt-max-s 60`.** Xara releases PTT after 30 s by default, and an announce of
  about 255 bytes or more needs 7 level-4 fragments, about 32 s. The last fragment is cut off and nobody can decode the
  frame, though the other station's Xara still shows SN lines for the fragments it did get. With `--ptt-max-s 60`, set
  `ptt_limit = 60` in the interface too; it logs a warning when a frame needs longer than `ptt_limit` (default 30).
- Shared mode sends a readable callsign frame before its first packet and then every 9 minutes while it is transmitting.
- On HF, Xara sends a Morse callsign ID from both stations at once as a link closes. That overlap is normal.
- A node that also has internet links should set `mode = boundary` on this interface, and probably a low `announce_cap`, or
  announces will fill the channel.
- Reticulum's stock KISS interface does not work with Xara. It sends KISS type 0 frames, and Xara carries raw data only as
  type 2.
- The first time a new Reticulum address announces itself, Reticulum computes a proof-of-work stamp for it. That takes from a
  few seconds to several minutes, longer on a small board, and nobody can find a path to the address until it is done. The
  result is saved, so announce once before going on the air. Leave stamps on: RNS 1.6.2 ignores announces without them.

## Simulator

`sim/airlab.rs` runs two or more Xara stations on one simulated channel, with no audio device or radio. Build steps are at
the top of the file. Then:

```
export AIRLAB=/path/to/airlab
python3 sim/run.py test1 fm-wide 18300 fm link 1000 5000          # two stations
python3 sim/run.py test2 fm-wide 18300 fm link --hub 1000         # two stations through a hub
python3 sim/lxmf.py test3 fm-wide 18300 fm link                   # LXMF messages; see the file for --gateway
python3 sim/faults.py $AIRLAB link                                # wrong keys, impostors, lost modem
python3 sim/faults.py $AIRLAB shared
```

## Licence

MIT. Not affiliated with the Reticulum, Xara or VARA projects.
