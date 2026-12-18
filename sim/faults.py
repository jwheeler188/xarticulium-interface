# Failure cases, driving two interface objects directly. Usage: faults.py AIRLAB_BINARY [link|shared]
import os, sys, time, socket, subprocess, tempfile
import RNS
air = sys.argv[1]; here = os.path.dirname(os.path.abspath(__file__))
cfg = tempfile.mkdtemp(); open(cfg + "/config", "w").write("[reticulum]\nshare_instance = No\nenable_transport = No\n[logging]\nloglevel = 5\n[interfaces]\n")
RNS.Reticulum(cfg)
g = {}; exec(open(here + "/../XarticuliumInterface.py").read(), g); X = g["XarticuliumInterface"]
class Owner:
    def __init__(s): s.got = []
    def inbound(s, d, i): s.got.append(bytes(d))
def start(mode, port, n=2):
    p = subprocess.Popen([air, mode, "0.02", str(port), str(n)], stdout=open(f"{cfg}/air{port}.log", "a")); time.sleep(1); return p
mine = None
RNS.Transport.internal_identity = staticmethod(lambda: mine)      # each test station needs its own
def make(access, port, i, ident=None, peers={}, call=None, **kw):
    global mine
    mine = ident; o = Owner()
    c = {"name": f"{access}{i}", "radio": "fm", "access": access, "callsign": call or f"N{i}CALL", "port": str(port+10*i), "kiss_port": str(port+10*i+2)}; c.update(kw)
    for n, (cs, h) in peers.items(): c[n] = {"callsign": cs, "hash": h.hex()}
    x = X(o, g["Interface"].get_config_obj(c)); RNS.Reticulum.get_instance()._add_interface(x); return x, o
def wait(f, s):
    e = time.time() + s
    while time.time() < e:
        if f(): return True
        time.sleep(0.1)
    return False
def check(name, ok, note=""): print("CHECK", "ok  " if ok else "FAIL", name, note, flush=True)
pk = lambda n, t=0: bytes([t]) + os.urandom(n - 1)
special = bytes([0]) + bytes([0xC0, 0xDB, 0xDC, 0xDD, 0x7E, 0x7D, 0x5E, 0x5D] * 20)

class Thief:
    """Shows someone else's public key, but can't sign for it. May reuse a signature it recorded earlier."""
    def __init__(s, victim, recorded): s.pub, s.rec, s.hash = victim.get_public_key(), recorded, victim.hash
    def get_public_key(s): return s.pub
    def sign(s, m): return s.rec

if "shared" not in sys.argv:
    P = 18600; a1 = start("fm-wide", P, 3)
    H, A, B, E = [RNS.Identity() for _ in range(4)]
    up = lambda *x: wait(lambda: all(i.online for i in x), 15) and (time.sleep(3) or True)
    idle = lambda *x: wait(lambda: not any(i.linked or i.calling for i in x), 120)
    hub, oh = make("link", P, 0, H, {"alice": ("N1CALL-5", A.hash), "bob": ("N2CALL-7", B.hash)}, idle_timeout="12", max_session="45")
    al, oa = make("link", P, 1, A, {"hub": ("N0CALL", H.hash)}, "N1CALL-5", idle_timeout="12")
    bo, ob = make("link", P, 2, B, {"hub": ("N0CALL", H.hash)}, "N2CALL-7", idle_timeout="12")
    up(hub, al, bo); ha, hb = hub.peers
    t = time.time(); x, y = pk(300), pk(300); al.peers[0].process_outgoing(x); bo.peers[0].process_outgoing(y); al.peers[0].process_outgoing(special)
    check("two peers call the hub at once, both served", wait(lambda: {x, y, special} <= set(oh.got), 240), f"{time.time()-t:.0f}s")
    idle(hub, al, bo)
    # a long transfer to one peer must not lock the other out
    for _ in range(50): ha.process_outgoing(pk(1200))
    y = pk(300); time.sleep(8); t = time.time(); hb.process_outgoing(y)
    for _ in range(50): ha.process_outgoing(pk(1200))
    check("hub leaves a busy peer to serve a waiting one", wait(lambda: y in ob.got, 240), f"{time.time()-t:.0f}s, {len(oa.got)} packets sent to the busy one, {len(ha.queue.items)} still waiting")
    ha.queue.clear(); idle(hub, al, bo)
    ha.process_outgoing(pk(400)); wait(lambda: hub.linked, 60); a1.kill(); a1.wait()
    check("notices the modem is gone", wait(lambda: not hub.online and not ha.online and not al.online, 10))
    a1 = start("fm-wide", P, 3); check("reconnects to the modem", wait(lambda: hub.online and al.online and bo.online, 40)); time.sleep(3)
    x = pk(400); bo.peers[0].process_outgoing(x); check("works after the restart", wait(lambda: x in oh.got, 90))
    idle(hub, al, bo); recorded = A.sign(b"an older session"); al.detach(); bo.detach(); time.sleep(3)

    def intruder(name, ident, call, send=None):
        # an intruder that calls the hub with a given key and callsign, and then pushes a packet at it
        n, t = len(oh.got), time.time()
        e, oe = make("link", P, 2, ident, {"hub": ("N0CALL", H.hash)}, call, idle_timeout="12"); up(e)
        if send is not None: e.begin_handshake = lambda: setattr(e, "link_out", send)
        keys = []; was = hub.handshake
        hub.handshake = lambda m: (was(m), keys.append(hub.hello_2 is not None))
        e.peers[0].process_outgoing(pk(200)); linked = wait(lambda: hub.linked, 60); shut = wait(lambda: not hub.linked, 90)
        hub.handshake = was
        check(name, linked and shut and len(oh.got) == n and hub.peer is None, f"refused in {time.time()-t:.0f}s, hub {'showed' if any(keys) else 'did not show'} its key")
        e.detach(); idle(hub); time.sleep(8)
    intruder("unlisted hash is refused", E, "N9BAD")
    intruder("listed callsign with the wrong key is refused", E, "N1CALL-5")
    intruder("copied hash and key, replayed signature, is refused", Thief(A, recorded), "N1CALL-5")
    intruder("packet sent instead of a handshake is refused", E, "N1CALL-5", hub.link_frame(pk(200)))
    intruder("silent caller is dropped", E, "N1CALL-5", b"")

    for who, ident in (("the wrong key", E), ("a copied key", Thief(A, recorded))):
        im, oi = make("link", P, 2, ident, {"hub": ("N0CALL", H.hash)}, "N1CALL-5", idle_timeout="12"); up(im)
        x = pk(333); ha.next_call = 0; ha.process_outgoing(x); wait(lambda: hub.linked, 90); wait(lambda: not hub.linked, 90)
        check(f"hub calls a peer, an impostor with {who} answers: gets nothing", not oi.got and hub.peer is None and ha.failures > 0, f"{ha.failures} failures")
        ha.queue.clear(); im.detach(); time.sleep(8)
    al, oa = make("link", P, 2, A, {"hub": ("N0CALL", H.hash)}, "N7NEW", idle_timeout="12"); up(al)
    x = pk(300); al.peers[0].process_outgoing(x)
    check("listed hash from another callsign is accepted", wait(lambda: x in oh.got, 120))
    al.detach(); hub.detach(); print(open(f"{cfg}/air{P}.log").read().splitlines()[-1], flush=True); a1.kill()
    if "link" in sys.argv: os._exit(0)

a2 = start("fm-wide", 18700); (a, oa), (b, ob) = make("shared", 18700, 0), make("shared", 18700, 1)
wait(lambda: a.online and b.online, 10); time.sleep(3)
ann, urgent = [pk(400, 1) for _ in range(60)], pk(100, 0)
for p in ann: a.process_outgoing(p)
a.process_outgoing(ann[-1]); a.process_outgoing(special); a.process_outgoing(urgent)
check("shared: flood keeps the queue bounded", a.queue.bytes <= a.QUEUE_BYTES, f"{a.queue.bytes} bytes, {a.queue.drops} dropped")
check("shared: urgent packets pass waiting announces", wait(lambda: urgent in ob.got and special in ob.got, 60) and len(ob.got) <= 4, f"{len(ob.got)} received by then")
got = 0
for _ in range(4):
    x = pk(200); t = time.time(); b.process_outgoing(x); got += wait(lambda: x in oa.got, 60)
check("shared: the other station gets a turn during a flood", got == 4, f"{got}/4 within 60 s each")
check("shared: Xara answered VERSION and confirmed sending our frames", a.cmd_ok and a.tx_proven and b.cmd_ok and b.tx_proven)

import threading
class Fake:
    """Accepts connections like a tunnel or a busy Xara would, and then answers VERSION only if told to, and nothing else."""
    def __init__(s, port, version=False):
        s.n, s.version = 0, version
        s.l = socket.socket(); s.l.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.l.bind(("127.0.0.1", port)); s.l.listen(5)
        threading.Thread(target=s.run, daemon=True).start()
    def run(s):
        while True:
            c, _ = s.l.accept(); s.n += 1
            threading.Thread(target=s.serve, args=(c,), daemon=True).start()
    def serve(s, c):
        try:
            while True:
                d = c.recv(4096)
                if not d: return
                if s.version and b"VERSION" in d: c.sendall(b"VERSION fake\r")
        except OSError: pass
P = 18750; fc, fk = Fake(P), Fake(P + 2)
q, oq = make("shared", P, 0)
check("silent command port: not trusted, tried again", wait(lambda: fc.n >= 2, 60) and not q.cmd_ok, f"{fc.n} connections in 60 s (it waits 30 s after a failure)")
q.detach(); time.sleep(2)
P = 18760; fc2, fk2 = Fake(P, version=True), Fake(P + 2)
q, oq = make("shared", P, 0); q.ALIVE_LIMIT = 6
check("command port that answers once and then goes quiet: tried again", wait(lambda: q.cmd_ok, 10) and wait(lambda: fc2.n >= 2, 50), f"{fc2.n} connections")
q.detach(); time.sleep(2)
P = 18770; fk3 = Fake(P + 2)      # the KISS port leads nowhere useful, the command port is a real Xara
a.detach(); time.sleep(3)          # Xara takes one command-port client at a time: free station A's
c = {"name": "mismatch", "radio": "fm", "callsign": "N5CALL", "port": "18700", "kiss_port": str(P + 2), "id_interval": "0"}
o = Owner(); q = X(o, g["Interface"].get_config_obj(c)); RNS.Reticulum.get_instance()._add_interface(q)
wait(lambda: q.online and q.cmd_ok, 15); q.process_outgoing(pk(100))
check("KISS port that doesn't reach the commanded Xara: warned", wait(lambda: q.tx_warned, 60) and not q.tx_proven)
q.ptt_limit = 5; q.process_outgoing(pk(100))
check("short frame under Xara's PTT limit: no warning", not wait(lambda: q.long_warned, 5))
q.process_outgoing(pk(400))
check("frame longer than Xara's PTT limit: warned", wait(lambda: q.long_warned, 90))
q.detach()
print(open(f"{cfg}/air18700.log").read().splitlines()[-1], flush=True); a2.kill(); b.detach(); os._exit(0)
