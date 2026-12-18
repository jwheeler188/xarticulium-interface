# XarticuliumInterface.py 0.1.0-beta.2 - Reticulum over the Xara (VARA-compatible) modem.
#
# Put this file in ~/.reticulum/interfaces/ and add ONE of these to the config.
#
# Shared channel: everyone on frequency hears every packet. Slow and sturdy.
#   [[Xara Shared]]
#     type = XarticuliumInterface
#     enabled = yes
#     radio = fm                 # fm or hf
#     callsign = N0CALL
#
# Link: a fast connection to one listed station at a time, made when there is traffic.
#   [[Xara Link]]
#     type = XarticuliumInterface
#     enabled = yes
#     radio = fm
#     access = link
#     callsign = N0CALL
#     [[[Alice]]]
#       callsign = N1CALL                         # where to call them
#       hash = 00112233445566778899aabbccddeeff   # who they are: this decides who gets in
#     [[[Bob]]]
#       callsign = N2CALL
#       hash = ...
#   Each station logs its own hash at startup. Give that to the others.
#
# Optional settings (defaults shown):
#     host = 127.0.0.1
#     port = 8300                # command port; link data uses port + 1
#     kiss_port = 8100
#     use_command_port = yes     # shared: "no" leaves port 8300 free for other programs
#     id_interval = 540          # shared: seconds between callsign frames, 0 = off
#     idle_timeout = 30          # link: hang up after this many quiet seconds
#     max_session = 180          # link: hang up after this long if another peer is waiting
#     bandwidth = 2300           # link, HF only: 500, 2300 or 2750. Unset = Xara's own setting
#     link_mtu = 4096            # link: largest packet, default 4096 on FM and 2048 on HF
#     max_age = 300              # drop packets that waited longer than this many seconds
#     ptt_limit = 30             # shared: Xara's --ptt-max-s (its default 30). Warns about frames that need longer
#     bitrate = ...              # only used by Reticulum for timeouts and announce limits

import math
import os
import random
import socket
import threading
import time

import RNS
from RNS.Interfaces.Interface import Interface


class PacketQueue:
    # Outgoing packets. Announces wait behind everything else, and old packets expire.
    PKT_ANNOUNCE = 0x01

    def __init__(self, iface, cv, limit, max_age):
        self.iface, self.cv, self.limit, self.max_age = iface, cv, limit, max_age
        self.items, self.bytes, self.drops = [], 0, 0      # items: [time, priority, packet]

    def add(self, data):
        data, prio = bytes(data), 0
        # With an IFAC the packet type can't be read
        if getattr(self.iface, "ifac_identity", None) is None and data and (data[0] & 0x03) == self.PKT_ANNOUNCE: prio = 1
        with self.cv:
            if any(q[2] == data for q in self.items): return      # a retry of something still waiting
            self.items.append([time.time(), prio, data])
            self.bytes += len(data)
            while self.bytes > self.limit and len(self.items) > 1:
                # full: drop the oldest announce, otherwise refuse the newest packet
                self.discard(next((q for q in self.items if q[1] == 1), self.items[-1]), "queue full")
            self.cv.notify_all()

    def discard(self, q, why):
        self.items.remove(q)
        self.bytes -= len(q[2])
        self.drops += 1
        RNS.log(f"{self.iface} dropped a {len(q[2])} byte packet: {why}", RNS.LOG_DEBUG)

    def expire(self):
        now = time.time()
        for q in [q for q in self.items if now - q[0] > self.max_age]: self.discard(q, "waited too long")

    def take(self):
        # caller holds cv
        self.expire()
        if not self.items: return None
        q = min(self.items, key=lambda q: (q[1], q[0]))
        self.items.remove(q)
        self.bytes -= len(q[2])
        return q[2]

    def clear(self):
        with self.cv: self.items, self.bytes = [], 0


class XarticuliumPeer(Interface):
    # One listed station. Reticulum sees each as its own interface, so it knows who is where.
    def __init__(self, parent, name, callsign, identity_hash):
        super().__init__()
        self.parent_interface = parent
        self.name, self.callsign, self.identity_hash = name, callsign, identity_hash
        self.IN, self.OUT = True, True
        self.bitrate, self.HW_MTU, self.FIXED_MTU = parent.bitrate, parent.HW_MTU, True
        self.queue     = PacketQueue(self, parent.cv, parent.QUEUE_BYTES, parent.max_age)
        self.failures  = 0
        self.next_call = 0.0
        self.last_session = 0.0
        self.public_key   = None      # learned at the first link; checked against the hash then

    def process_outgoing(self, data):
        if self.online: self.queue.add(data)

    def should_ingress_limit(self): return False

    def __str__(self): return f"XarticuliumPeer[{self.parent_interface.name}/{self.name}]"


class XarticuliumInterface(Interface):
    DEFAULT_IFAC_SIZE = 8

    FEND, FESC, TFEND, TFESC = 0xC0, 0xDB, 0xDC, 0xDD
    KISS_AX25, KISS_RAW = 0x00, 0x02          # Xara only carries raw data as type 2
    FLAG, ESC, ESC_MASK = 0x7E, 0x7D, 0x20    # HDLC-style framing inside a link

    # Deliberately cautious: these set Reticulum's timeouts, they are not speed limits. The shared figures
    # leave time for a packet and its answer with other traffic in between. The link figures leave time for
    # a hub to hang up, call the next station and bring back an answer.
    BITRATES = {("kiss", "fm"): 200, ("kiss", "hf"): 30, ("link", "fm"): 40, ("link", "hf"): 20}
    # At those figures Reticulum's usual 2 % would hold announces back for half an hour.
    ANNOUNCE_CAPS = {"kiss": 0.05, "link": 0.10}

    QUEUE_BYTES   = 16384
    LINK_BUFFER   = 24576     # bytes handed to the modem ahead of time on a link
    LINK_MTU      = {"fm": 4096, "hf": 2048}
    RECONNECT     = 5
    CALL_TIMEOUT  = 120
    LINK_GAP      = 12        # an idle link between two other stations is silent for up to 10 s at a time
    HELLO_TIMEOUT = {"fm": 45, "hf": 120}
    PATIENCE      = {"fm": 6, "hf": 15}     # quiet seconds before hanging up when another peer waits
    # An accepted connection proves nothing (an SSH tunnel accepts while Xara is down, and Xara accepts an 11th KISS
    # client only to close it). Xara answers VERSION at once and sends IAMALIVE every 60 s on its command port.
    VERSION_WAIT  = 10
    ALIVE_LIMIT   = 150

    def __init__(self, owner, configuration):
        super().__init__()
        c = Interface.get_config_obj(configuration)
        get = lambda k, d: c[k] if k in c else d

        self.owner  = owner
        self.name   = c["name"]
        self.radio  = str(get("radio", "")).lower()
        self.access = str(get("access", "kiss")).lower()
        if self.access == "shared": self.access = "kiss"
        if self.radio not in ("fm", "hf"):       raise ValueError("XarticuliumInterface: set radio = fm or radio = hf")
        if self.access not in ("kiss", "link"):  raise ValueError("XarticuliumInterface: access must be shared or link")

        self.callsign = str(get("callsign", "")).upper()
        if not self.callsign:                          raise ValueError("XarticuliumInterface: callsign is required")
        if "peer" in c: raise ValueError("XarticuliumInterface: list each peer as a [[[Name]]] subsection with a callsign and a hash")

        self.host         = get("host", "127.0.0.1")
        self.port         = int(get("port", 8300))
        self.kiss_port    = int(get("kiss_port", 8100))
        self.ptt_limit    = float(get("ptt_limit", 30))
        self.long_warned  = False
        self.use_cmd      = c.as_bool("use_command_port") if "use_command_port" in c else True
        self.id_interval  = float(get("id_interval", 540))
        self.idle_timeout = float(get("idle_timeout", 30))
        self.max_session  = float(get("max_session", 180))
        self.bandwidth    = get("bandwidth", None)
        self.max_age      = float(get("max_age", 300))
        if self.bandwidth is not None and str(self.bandwidth) not in ("500", "2300", "2750"):
            raise ValueError("XarticuliumInterface: bandwidth must be 500, 2300 or 2750")

        self.bitrate = self.BITRATES[(self.access, self.radio)]
        self.HW_MTU  = RNS.Reticulum.MTU
        if self.access == "link":
            # Xara delivers link data complete and in order, so big packets are safe, and they save
            # most of the turnarounds that Reticulum's small transfer windows would cost.
            self.HW_MTU, self.FIXED_MTU = int(get("link_mtu", self.LINK_MTU[self.radio])), True
            if self.HW_MTU < RNS.Reticulum.MTU: raise ValueError("XarticuliumInterface: link_mtu must be at least 500")
            self.QUEUE_BYTES = 65536
        self.IN, self.OUT = True, False
        self.online  = False

        self.cv        = threading.Condition()
        self.queue     = PacketQueue(self, self.cv, self.QUEUE_BYTES, self.max_age)
        self.cmd_sock  = None
        self.busy      = False
        self.ptt       = False
        self.tx_begun  = 0            # PENDING count
        self.tx_ended  = 0            # CANCELPENDING count
        self.busy_ours = False
        self.heard_at  = 0.0          # when other stations' traffic last went quiet
        self.quiet_at  = 0.0          # when the channel last went quiet
        self.last_id   = 0.0
        self.cmd_heard = 0.0          # when Xara last said anything on the command port
        self.cmd_ok    = False        # Xara answered VERSION on this connection
        self.tx_proven = False        # Xara reported sending one of our frames since we connected
        self.tx_warned = False
        self.sent_last = False
        # link state
        self.linked    = False
        self.calling   = False
        self.leaving   = False
        self.buffered  = 0
        self.activity  = 0.0
        self.next_call = 0.0
        self.call_at   = 0.0
        self.call_started = 0.0
        self.link_began   = 0.0
        self.peers     = []
        self.calling_peer = None      # who we are calling
        self.peer      = None         # who is linked, once proven
        self.link_out  = b""          # handshake bytes waiting to be sent
        self.link_rx   = bytearray()
        self.data_sock = None
        self.kiss_sock = None

        if self.access == "link": self.load_peers(c)

        if self.access == "kiss":
            jobs = [self.kiss_reader, self.kiss_sender]
            if self.use_cmd: jobs.append(self.command_job)
        else:
            jobs = [self.link_reader, self.link_sender]
        for j in jobs: threading.Thread(target=j, daemon=True).start()

    ### PACKETS ###

    def process_outgoing(self, data):
        # on a link the traffic goes through the peers' own interfaces
        if self.online and self.access == "kiss": self.queue.add(data)

    def flush_queue(self):
        for q in [self.queue] + [p.queue for p in self.peers]: q.clear()

    def deliver(self, data, interface):
        if len(data) > RNS.Reticulum.HEADER_MINSIZE: self.owner.inbound(data, interface)

    ### COMMAND PORT ###

    def say(self, line):
        s = self.cmd_sock
        if s: s.sendall((line + "\r").encode("ascii"))

    def read_lines(self, s, handler):
        # Reads Xara's command port until it closes or goes quiet. Every line counts as a sign of life.
        buf, asked = b"", time.time()
        self.cmd_heard, self.cmd_ok = asked, False
        s.settimeout(1)
        self.say("VERSION")
        while not self.detached:
            try: d = s.recv(4096)
            except socket.timeout: d = None
            now = time.time()
            if d == b"": return
            if d:
                buf += d
                *lines, buf = buf.split(b"\r")
                for l in lines:
                    l = l.decode("ascii", "replace").strip()
                    self.cmd_heard = now
                    if not self.cmd_ok and l.startswith("VERSION"):
                        self.cmd_ok = True
                        RNS.log(f"{self} Xara answered on its command port: {l[8:] or 'no version given'}", RNS.LOG_NOTICE)
                    handler(l)
            if not self.cmd_ok and now - asked > self.VERSION_WAIT:
                raise ConnectionError(f"Xara's command port accepted the connection but didn't answer VERSION in {self.VERSION_WAIT} s")
            if now - self.cmd_heard > self.ALIVE_LIMIT:
                raise ConnectionError(f"Xara's command port has been silent for {self.ALIVE_LIMIT} s (it sends IAMALIVE every 60 s)")

    def on_status(self, l):
        with self.cv:
            ours = self.linked or self.calling
            if   l == "BUSY ON":  self.busy, self.busy_ours = True, ours
            elif l == "BUSY OFF":
                self.busy, self.quiet_at = False, time.time()
                if not ours and not self.busy_ours: self.heard_at = self.quiet_at
            elif l == "PTT ON":   self.ptt = True
            elif l == "PTT OFF":  self.ptt, self.quiet_at = False, time.time()
            elif l == "PENDING":  self.tx_begun += 1
            elif l == "CANCELPENDING": self.tx_ended += 1
            elif l.startswith("SN "):
                try: self.r_stat_snr = float(l[3:])
                except ValueError: pass
                if self.peer: self.peer.r_stat_snr = self.r_stat_snr
            self.cv.notify_all()

    def command_job(self):
        # Optional helper for shared mode: exact transmit timing and channel-busy state.
        warned = False
        while not self.detached:
            try:
                s = socket.create_connection((self.host, self.port), timeout=5)
                s.settimeout(None)
                self.cmd_sock, warned = s, False
                self.read_lines(s, self.on_status)
            except Exception as e:
                if not warned: RNS.log(f"{self} can't use Xara's command port ({e}), pacing by estimated airtime", RNS.LOG_WARNING)
                warned = True
            self.close("cmd_sock")
            with self.cv:
                self.busy = self.ptt = False
                self.cv.notify_all()
            self.pause(30 if warned else self.RECONNECT)

    ### SHARED (KISS) ###

    def airtime(self, n):
        # Measured from Xara: FM frames carry 105 bytes in 1.86 s, HF frames 42 bytes in 4.36 s
        if self.radio == "fm": return 1.86 * (1 + max(0, math.ceil((n + 1 - 106) / 105)))
        return 1.4 + 4.36 * (1 + max(0, math.ceil((n + 1 - 43) / 42)))

    def kiss_frame(self, kind, data):
        body = data.replace(b"\xdb", b"\xdb\xdd").replace(b"\xc0", b"\xdb\xdc")
        return bytes([self.FEND, kind]) + body + bytes([self.FEND])

    def id_frame(self):
        # A standard AX.25 "CALLSIGN>ID" frame, readable by anyone with a TNC
        def addr(call, last):
            base, _, ssid = call.partition("-")
            ssid = int(ssid) if ssid.isdigit() and int(ssid) < 16 else 0
            return bytes(ord(x) << 1 for x in base[:6].ljust(6)) + bytes([0x60 | ssid << 1 | last])
        return addr("ID", 0) + addr(self.callsign, 1) + b"\x03\xf0" + f"{self.callsign} Reticulum".encode("ascii")

    def kiss_reader(self):
        warned = False
        while not self.detached:
            try:
                s = socket.create_connection((self.host, self.kiss_port), timeout=5)
                s.settimeout(None)
                s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                self.kiss_sock, self.online, warned = s, True, False
                self.tx_proven = self.tx_warned = False
                if not self.use_cmd:
                    RNS.log(f"{self} opened Xara's KISS port. Without the command port nothing can confirm that Xara is behind it", RNS.LOG_NOTICE)
                else:
                    RNS.log(f"{self} opened Xara's KISS port", RNS.LOG_VERBOSE)
                buf = b""
                while not self.detached:
                    d = s.recv(4096)
                    if not d: raise ConnectionError("Xara closed the connection")
                    *frames, buf = (buf + d).split(b"\xc0")
                    for f in frames:
                        if not f: continue
                        with self.cv: self.quiet_at, self.sent_last = time.time(), False
                        if f[0] & 0x0F == self.KISS_RAW:
                            self.deliver(f[1:].replace(b"\xdb\xdc", b"\xc0").replace(b"\xdb\xdd", b"\xdb"), self)
            except Exception as e:
                if not warned and not self.detached:
                    RNS.log(f"{self} has no connection to Xara's KISS port: {e}", RNS.LOG_WARNING)
                warned = True
            self.online = False
            self.close("kiss_sock")
            self.flush_queue()
            self.pause(self.RECONNECT)

    def wait_clear(self):
        # Wait for a quiet channel plus a random gap, so that two stations don't answer at once.
        # Xara itself only checks for a busy channel in some modes.
        # Whoever sent last waits longer, so the others get a turn.
        luck, start, warned = random.random(), time.time(), False
        with self.cv:
            while not self.detached and self.online:
                now = time.time()
                gap = 2.6 + 1.2 * luck if self.sent_last else 0.2 + 1.5 * luck
                if self.busy or self.ptt:
                    luck = random.random()
                    if not warned and now - start > 300:
                        RNS.log(f"{self} has waited 5 minutes for a clear channel", RNS.LOG_WARNING)
                        warned = True
                    self.cv.wait(1)
                elif now < self.quiet_at + gap: self.cv.wait(self.quiet_at + gap - now)
                else: return True
        return False

    def kiss_send(self, kind, data):
        with self.cv: begun, ended, self.sent_last = self.tx_begun, self.tx_ended, True
        frame = self.kiss_frame(kind, data)
        self.kiss_sock.sendall(frame)
        est = self.airtime(len(data))
        if est > self.ptt_limit and not self.long_warned:
            self.long_warned = True
            RNS.log(f"{self} sent a {len(data)}-byte frame that needs about {est:.0f} s on the air, longer than Xara's PTT limit "
                    f"({self.ptt_limit:.0f} s): Xara will cut it off and nobody can decode it. Start Xara with --ptt-max-s 60 and "
                    f"set ptt_limit = 60 here", RNS.LOG_WARNING)
        if self.cmd_sock:
            limit = time.time() + est * 1.5 + 15
            with self.cv:
                while time.time() < limit and self.cmd_sock and not self.detached and self.online:
                    if self.tx_begun > begun and self.tx_ended > ended:
                        if not self.tx_proven: RNS.log(f"{self} Xara has sent a frame from this KISS connection: both ports reach the same Xara", RNS.LOG_NOTICE)
                        self.tx_proven = True
                        return True
                    if self.busy and self.tx_begun == begun: limit = time.time() + est * 1.5 + 15
                    self.cv.wait(1)
            if self.cmd_sock:
                with self.cv: started = self.tx_begun > begun
                if started: RNS.log(f"{self} saw no end of transmission from Xara", RNS.LOG_DEBUG)
                elif not self.tx_proven and not self.tx_warned:
                    self.tx_warned = True
                    RNS.log(f"{self} Xara never reported sending our frame. The KISS port ({self.kiss_port}) may not lead to the "
                            f"same Xara as the command port ({self.port}), or Xara isn't passing KISS frames to the radio", RNS.LOG_WARNING)
                return True
        # No status available: wait out the airtime, and leave a gap for replies
        self.pause(est + 1.0)
        with self.cv: self.quiet_at = time.time()
        return True

    def kiss_sender(self):
        while not self.detached:
            with self.cv:
                while not self.queue.items and not self.detached: self.cv.wait(5)
            # choose the packet only once the channel is free, so urgent ones can pass announces
            if not self.wait_clear():
                self.pause(1)
                continue
            try:
                if self.id_interval and time.time() - self.last_id >= self.id_interval:
                    if self.kiss_send(self.KISS_AX25, self.id_frame()): self.last_id = time.time()
                    continue
                with self.cv: data = self.queue.take()
                if data is None: continue
                if self.kiss_send(self.KISS_RAW, data): self.txb += len(data)
            except Exception as e:
                RNS.log(f"{self} could not send: {e}", RNS.LOG_WARNING)
                self.pause(1)

    ### PEERS ###

    def load_peers(self, c):
        # Transport.identity is replaced at every start on nodes that aren't transport nodes.
        # The internal identity is the stored one, so its hash stays the same.
        self.identity = RNS.Transport.internal_identity()
        hashes = set()
        for name in c.sections:
            call = str(c[name].get("callsign", "")).upper()
            text = str(c[name].get("hash", "")).strip().strip("<>").lower()
            try: h = bytes.fromhex(text)
            except ValueError: h = b""
            if not call or len(h) != RNS.Reticulum.TRUNCATED_HASHLENGTH // 8:
                raise ValueError(f"XarticuliumInterface: peer {name} needs a callsign and its full 32-digit hash")
            if h in hashes: raise ValueError(f"XarticuliumInterface: peer {name} has the same hash as another peer")
            hashes.add(h)
            self.peers.append(XarticuliumPeer(self, name, call, h))
        RNS.log(f"{self} this station's hash, for other stations' peer lists: {self.identity.hash.hex()}", RNS.LOG_NOTICE)
        if not self.peers: RNS.log(f"{self} has no peers listed, so it will refuse every call", RNS.LOG_WARNING)

    def final_init(self):
        # Reticulum has now applied this interface's general settings. Peers share them.
        if self.announce_cap == RNS.Reticulum.ANNOUNCE_CAP / 100.0: self.announce_cap = self.ANNOUNCE_CAPS[self.access]
        if self.access != "link": return
        self.spawned_interfaces = self.peers
        for p in self.peers:
            for k in ("mode", "gravity", "bitrate", "hop_limiter", "recursive_prs", "announces_from_internal",
                      "announces_to_internal", "announce_cap", "announce_rate_target", "announce_rate_grace",
                      "announce_rate_penalty", "bootstrap_only", "ifac_size", "ifac_netname", "ifac_netkey",
                      "ifac_key", "ifac_identity", "ifac_signature"):
                if hasattr(self, k): setattr(p, k, getattr(self, k))
            RNS.Transport.add_interface(p)

    # Both ends prove who they are before any Reticulum packet passes:
    #   caller   -> 1, public key, random number
    #   answerer -> 2, public key, random number, signature
    #   caller   -> 3, signature, and its packets follow at once
    # A caller that has met the answerer before sends 4 instead of 1, and gets a shorter answer, 5,
    # without the public key. That saves a 5 second frame on FM.
    # Each signature covers both keys, both random numbers, both callsigns and the signer's role.

    def transcript(self, role):
        return b"XarticuliumInterface link v1\0" + role + "\0".join(self.calls).encode("ascii", "replace") + b"\0" + self.hello_1 + self.hello_2

    def begin_handshake(self):
        self.hello_1 = self.hello_2 = self.their_identity = None
        self.link_out = b""
        if self.calling_peer:
            self.hello_1 = self.identity.get_public_key() + os.urandom(16)
            self.link_out = self.link_frame((b"\x04" if self.calling_peer.public_key else b"\x01") + self.hello_1)

    def refuse(self, why):
        RNS.log(f"{self} refused {' -> '.join(self.calls)}: {why}", RNS.LOG_WARNING)
        self.leaving = True
        self.say("DISCONNECT")

    def load_key(self, public_key):
        i = RNS.Identity(create_keys=False)
        i.load_public_key(public_key)
        return i

    def handshake(self, m):
        # caller holds self.cv
        kind, body, calling = m[:1], m[1:], self.calling_peer
        if kind in (b"\x01", b"\x04") and not calling and not self.hello_1 and len(body) == 80:
            them = self.load_key(body[:64])
            if not any(p.identity_hash == them.hash for p in self.peers):
                return self.refuse(f"hash {them.hash.hex()} is not in the peer list")
            self.hello_1, self.their_identity = body, them
            self.hello_2 = self.identity.get_public_key() + os.urandom(16)
            proof = self.identity.sign(self.transcript(b"A"))
            self.link_out += self.link_frame(b"\x02" + self.hello_2 + proof if kind == b"\x01" else b"\x05" + self.hello_2[64:] + proof)
        elif calling and not self.hello_2 and (kind, len(body)) in ((b"\x02", 144), (b"\x05", 80)):
            if kind == b"\x05":
                if not calling.public_key: return self.refuse("not a valid handshake")
                body = calling.public_key + body
            them, self.hello_2 = self.load_key(body[:64]), body[:80]
            if them.hash != calling.identity_hash: return self.refuse(f"{calling.name} answered with the wrong hash, {them.hash.hex()}")
            if not them.validate(body[80:], self.transcript(b"A")): return self.refuse(f"{calling.name}'s signature is wrong")
            self.link_out += self.link_frame(b"\x03" + self.identity.sign(self.transcript(b"C")))
            self.accept(calling, them)
        elif kind == b"\x03" and self.their_identity and len(body) == 64:
            if not self.their_identity.validate(body, self.transcript(b"C")): return self.refuse("the caller's signature is wrong")
            self.accept(next(p for p in self.peers if p.identity_hash == self.their_identity.hash), self.their_identity)
        else: self.refuse("not a valid handshake")

    def accept(self, p, identity):
        self.peer, p.failures, p.next_call, p.public_key = p, 0, 0.0, identity.get_public_key()
        RNS.log(f"{self} linked with {p.name} <{p.identity_hash.hex()[:8]}> after {time.time() - self.link_began:.0f} s of checking", RNS.LOG_VERBOSE)

    def others_waiting(self):
        now = time.time()
        return any(p.queue.items and p is not self.peer and now >= p.next_call for p in self.peers)

    ### LINK ###

    def link_reader(self):
        warned = False
        while not self.detached:
            try:
                cmd = socket.create_connection((self.host, self.port), timeout=5)
                self.cmd_sock = cmd
                data = socket.create_connection((self.host, self.port + 1), timeout=5)
                self.data_sock = data
                for s in (cmd, data):
                    s.settimeout(None)
                    s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                threading.Thread(target=self.link_data, args=(data,), daemon=True).start()
                for l in (f"MYCALL {self.callsign}", "CHAT OFF", "COMPRESSION OFF", "P2P SESSION"): self.say(l)
                if self.radio == "hf" and self.bandwidth: self.say(f"BW{self.bandwidth}")
                self.say("LISTEN ON")
                self.online, warned = True, False
                for p in self.peers: p.online = True
                RNS.log(f"{self} opened Xara's command and data ports", RNS.LOG_VERBOSE)
                self.read_lines(cmd, self.on_link_status)
                raise ConnectionError("Xara closed the connection")
            except Exception as e:
                if not warned and not self.detached:
                    RNS.log(f"{self} has no connection to Xara: {e} (only one program can use port {self.port})", RNS.LOG_WARNING)
                warned = True
            self.online = False
            self.close("cmd_sock")
            self.close("data_sock")
            with self.cv:
                self.linked = self.calling = self.leaving = self.busy = self.ptt = False
                self.peer = self.calling_peer = None
            for p in self.peers: p.online = False
            self.flush_queue()
            self.pause(self.RECONNECT)

    def on_link_status(self, l):
        self.on_status(l)
        now = time.time()
        with self.cv:
            if l.startswith("CONNECTED "):
                self.calls = l.split()[1:3]
                self.linked, self.leaving, self.peer = True, False, None
                if not self.calling or self.calls[0] != self.callsign: self.calling_peer = None    # they called us
                self.calling = False
                self.buffered, self.link_rx = 0, bytearray()
                self.activity = self.link_began = now
                self.begin_handshake()
            elif l == "DISCONNECTED":
                p = self.calling_peer
                if p and self.peer is None:
                    p.failures += 1
                    RNS.log(f"{self} could not link with {p.name} at {p.callsign}", RNS.LOG_VERBOSE)
                    p.next_call = now + min(300, 10 * 2 ** p.failures) * random.uniform(0.7, 1.5)
                elif self.peer: RNS.log(f"{self} link with {self.peer.name} closed", RNS.LOG_VERBOSE)
                # random, so that stations don't call each other at the same moment
                # The one with other peers waiting goes first.
                self.next_call = now + (random.uniform(0.5, 1.5) if self.peer and self.others_waiting() else random.uniform(2, 7))
                self.linked = self.calling = self.leaving = False
                self.peer = self.calling_peer = None
            elif l.startswith("BUFFER "):
                try: n = int(l[7:])
                except ValueError: n = 0
                if n != self.buffered: self.activity = now
                self.buffered = n
            self.cv.notify_all()

    def link_data(self, s):
        try:
            while not self.detached:
                d = s.recv(4096)
                if not d: return
                got = []
                with self.cv:
                    if not self.linked or self.leaving and not self.peer: continue
                    self.activity = time.time()
                    self.link_rx += d
                    *frames, rest = bytes(self.link_rx).split(bytes([self.FLAG]))
                    # a broken frame can't be longer than this
                    self.link_rx = bytearray(rest[-4 * self.HW_MTU:])
                    for f in frames:
                        if not f: continue
                        f = f.replace(b"\x7d\x5e", b"\x7e").replace(b"\x7d\x5d", b"\x7d")
                        if self.peer: got.append((f, self.peer))
                        elif not self.leaving: self.handshake(f)
                    self.cv.notify_all()
                for f, p in got: self.deliver(f, p)
        except OSError: pass

    def link_frame(self, data):
        return b"\x7e" + data.replace(b"\x7d", b"\x7d\x5d").replace(b"\x7e", b"\x7d\x5e") + b"\x7e"

    def link_sender(self):
        while not self.detached:
            try:
                with self.cv:
                    self.cv.wait(0.5)
                    now = time.time()
                    if not self.online: continue
                    out = b""
                    if self.linked and not self.leaving:
                        out, self.link_out = self.link_out, b""
                        waiting = self.others_waiting()
                        over = waiting and now - self.link_began > self.max_session
                        while self.peer and not over and self.buffered + len(out) < self.LINK_BUFFER:
                            d = self.peer.queue.take()
                            if d is None: break
                            self.peer.txb += len(d)
                            self.txb += len(d)
                            out += self.link_frame(d)
                        # the station that called hangs up first, so that both don't do it at once
                        quiet = now - self.activity - (0 if self.calling_peer or waiting else 10)
                        if out:
                            self.buffered += len(out)
                            self.activity = now
                        elif not self.peer:
                            if now - self.link_began > self.HELLO_TIMEOUT[self.radio]: self.refuse("no proof of identity in time")
                        elif not self.buffered and (over or quiet > (min(self.PATIENCE[self.radio], self.idle_timeout) if waiting else self.idle_timeout)):
                            self.leaving = True
                            self.say("DISCONNECT")
                    elif self.calling:
                        if now - self.call_started > self.CALL_TIMEOUT: self.say("ABORT")
                    else:
                        for p in self.peers: p.queue.expire()
                        clear = not self.busy and not self.ptt and now > self.quiet_at + 0.5 and now > self.heard_at + self.LINK_GAP
                        ready = [p for p in self.peers if p.queue.items and now >= p.next_call]
                        if not ready or not clear: self.call_at = now + random.uniform(0, 4)    # two may be ready at once
                        elif not self.leaving and now >= max(self.next_call, self.call_at):
                            p = min(ready, key=lambda p: p.last_session)      # whoever waited longest for a turn
                            self.calling, self.calling_peer, self.call_started, p.last_session = True, p, now, now
                            self.say(f"CONNECT {self.callsign} {p.callsign}")
                if out: self.data_sock.sendall(out)
            except Exception as e:
                RNS.log(f"{self} link error: {e}", RNS.LOG_WARNING)
                self.pause(1)

    ### HOUSEKEEPING ###

    def close(self, which):
        s = getattr(self, which)
        setattr(self, which, None)
        if s:
            try: s.close()
            except OSError: pass

    def pause(self, seconds):
        end = time.time() + seconds
        while not self.detached and time.time() < end: time.sleep(min(0.25, max(0, end - time.time())))

    def detach(self):
        self.detached, self.online = True, False
        for s in ("kiss_sock", "cmd_sock", "data_sock"): self.close(s)
        with self.cv: self.cv.notify_all()

    def should_ingress_limit(self): return False

    def __str__(self):
        return f"XarticuliumInterface[{self.name}]"


interface_class = XarticuliumInterface
