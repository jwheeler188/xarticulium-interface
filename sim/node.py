# One Reticulum test node. Usage: node.py hub|server|client CONFIGDIR [sizes...]
import os, sys, time, threading
import RNS
role, cfg, sizes = sys.argv[1], sys.argv[2], [int(x) for x in sys.argv[3:]]
t0 = time.time()
def log(*a): print(f"{time.time()-t0:7.1f} {role}:", *a, flush=True)
RNS.Reticulum(cfg)
iface = [i for i in RNS.Transport.interfaces if "Xarticulium" in str(i)][0]
while not iface.online: time.sleep(0.2)
log("online", iface, "bitrate", iface.bitrate)
hf = os.path.join(os.path.dirname(cfg), "dest")
if role == "hub":
    while True: time.sleep(1)
if role == "server":
    ident = RNS.Identity()
    dest = RNS.Destination(ident, RNS.Destination.IN, RNS.Destination.SINGLE, "xara", "test")
    dest.set_proof_strategy(RNS.Destination.PROVE_ALL)
    dest.set_packet_callback(lambda d, p: log("got single packet", len(d)))
    blobs = {}
    def get(path, data, request_id, link_id, remote_identity, requested_at):
        n = int(data); log("request for", n, "bytes"); return os.urandom(n)
    dest.register_request_handler("/get", get, allow=RNS.Destination.ALLOW_ALL)
    open(hf, "w").write(dest.hash.hex())
    dest.announce(); log("announced")
    while True: time.sleep(1)
def wait(f, s):
    e = time.time() + s
    while time.time() < e:
        if f(): return True
        time.sleep(0.1)
    return False
wait(lambda: os.path.exists(hf) and os.path.getsize(hf) == 32, 60)
h = bytes.fromhex(open(hf).read())
if not wait(lambda: RNS.Transport.has_path(h), 120): log("no announce yet, requesting path"); RNS.Transport.request_path(h)
if not wait(lambda: RNS.Transport.has_path(h), 600): log("RESULT FAIL no path"); sys.exit(1)
log("path known")
d = RNS.Destination(RNS.Identity.recall(h), RNS.Destination.OUT, RNS.Destination.SINGLE, "xara", "test")
a = time.time(); r = RNS.Packet(d, b"hello").send()
ok = wait(lambda: r.status in (RNS.PacketReceipt.DELIVERED, RNS.PacketReceipt.FAILED), 400)
log("RESULT", "ok" if r.status == RNS.PacketReceipt.DELIVERED else "FAIL", f"single packet delivered and proved in {time.time()-a:.1f}s")
for tries in range(3):
    a = time.time(); l = RNS.Link(d)
    wait(lambda: l.status in (RNS.Link.ACTIVE, RNS.Link.CLOSED), 300)
    if l.status == RNS.Link.ACTIVE: log(f"RESULT ok link up in {time.time()-a:.1f}s rtt {l.rtt:.1f}s"); break
    log(f"link attempt failed after {time.time()-a:.1f}s")
else: log("RESULT FAIL no link"); sys.exit(1)
for n in sizes:
    a = time.time(); done = []
    l.request("/get", str(n).encode(), response_callback=lambda rr: done.append(len(rr.response)), failed_callback=lambda rr: done.append(-1), timeout=900)
    wait(lambda: done or l.status == RNS.Link.CLOSED, 1200)
    el = time.time() - a
    log("RESULT", "ok" if done == [n] else f"FAIL {done} link={l.status}", f"{n} bytes in {el:.1f}s = {n*8/el:.0f} bps")
l.teardown(); time.sleep(5)
log(f"stats sent {iface.txb} received {iface.rxb} dropped {sum(q.queue.drops for q in [iface] + iface.peers)}")
os._exit(0)
