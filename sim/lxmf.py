#!/usr/bin/env python3
"""Real LXMF messages between simulated Xara stations. Set AIRLAB to the built airlab program.

lxmf.py NAME SIMMODE PORT RADIO ACCESS [--gateway [--net-bitrate N]]
--gateway: the sender has no radio. It reaches the radio station through a TCP connection to a transport node.
--net-bitrate: set "bitrate" on the sender's TCP interface, so that it allows for the slow radio hop it can't see.
               It needs fixed_mtu too: RNS 1.6.1 leaves the packet size unset at low bitrates, and the connection fails.

Three messages: a short one with no known path, one big enough to need a resource transfer, and a short one with a path.
"""
import base64, os, shutil, subprocess, sys, tempfile, time
here = os.path.dirname(os.path.abspath(__file__))
sys.path[0] = os.path.join(here, "nothing")      # this file has the same name as the LXMF package on macOS
import RNS

def node(role, work):
    import LXMF
    t0 = float(os.environ["T0"])
    def log(*a): print(f"{time.time()-t0:7.1f} {role}:", *a, flush=True)
    RNS.Reticulum(f"{work}/{role}")
    count = {}
    def counted(i):
        send = i.process_outgoing
        def f(data):
            raw = bytes(data)
            kind = ("data", "announce", "link request", "proof")[raw[0] & 3]
            if raw[2:18] == RNS.Transport.path_request_destination.hash: kind = "path request"
            count[kind] = count.get(kind, 0) + 1
            send(data)
        i.process_outgoing = f
    for i in list(RNS.Transport.interfaces):
        if "Xarticulium" in str(i) or "TCP" in str(i): counted(i)
    while not all(i.online for i in RNS.Transport.interfaces): time.sleep(0.2)
    log("online, LXMF", LXMF.__version__)
    if role == "gateway":
        while True: time.sleep(1)
    router = LXMF.LXMRouter(storagepath=f"{work}/{role}/lxmf")
    me = RNS.Identity.from_file(f"{work}/{role}.id")
    mine = router.register_delivery_identity(me, display_name=role)
    if role == "receiver":
        router.register_delivery_callback(lambda m: log("GOT", m.title_as_string(), len(m.content), "bytes"))
        while True: time.sleep(1)
    time.sleep(5)
    them = RNS.Identity.from_file(f"{work}/receiver.id")
    to = RNS.Destination(them, RNS.Destination.OUT, RNS.Destination.SINGLE, "lxmf", "delivery")
    RNS.Identity.remember(b"", to.hash, them.get_public_key())
    names = {v: k for k, v in vars(LXMF.LXMessage).items() if k in ("GENERATING", "OUTBOUND", "SENDING", "SENT", "DELIVERED", "REJECTED", "CANCELLED", "FAILED")}
    for title, size, method in (("short, no path", 60, LXMF.LXMessage.OPPORTUNISTIC), ("large", 3000, LXMF.LXMessage.DIRECT), ("short, path known", 60, LXMF.LXMessage.OPPORTUNISTIC)):
        count.clear(); start = time.time()
        m = LXMF.LXMessage(to, mine, base64.b64encode(os.urandom(size))[:size].decode(), title, desired_method=method)
        log("sending", title, "- path known:", RNS.Transport.has_path(to.hash))
        router.handle_outbound(m)
        while time.time() < start + 2400 and names.get(m.state) not in ("DELIVERED", "REJECTED", "CANCELLED", "FAILED"): time.sleep(0.2)
        queued = sum(len(q.queue.items) for i in RNS.Transport.interfaces for q in [i] if hasattr(i, "queue"))
        log("RESULT", "ok" if names.get(m.state) == "DELIVERED" else "FAIL", f"{title}: {names.get(m.state)} in {time.time()-start:.0f}s, {m.delivery_attempts} attempts,", f"{queued} still queued, sent", count)
        time.sleep(3)
    time.sleep(120)      # anything arriving late shows in the receiver's log
    os._exit(0)

if len(sys.argv) == 3: node(sys.argv[1], sys.argv[2])

a = sys.argv[1:]
gateway = "--gateway" in a
if gateway: a.remove("--gateway")
net = []
if "--net-bitrate" in a: i = a.index("--net-bitrate"); net = [f"bitrate = {a[i+1]}", "fixed_mtu = 4096"]; del a[i:i+2]
name, mode, port, radio, access = a[0], a[1], int(a[2]), a[3], a[4]
work = os.path.join(tempfile.gettempdir(), "xara-sim", name); shutil.rmtree(work, ignore_errors=True); os.makedirs(work)
radios = ["gateway" if gateway else "sender", "receiver"]
roles = radios + (["sender"] if gateway else [])
calls, ids = ["N0CALL", "N1CALL"], [RNS.Identity() for _ in radios]
for r in ("sender", "receiver"): RNS.Identity().to_file(f"{work}/{r}.id")
for r in roles:
    d = f"{work}/{r}"; os.makedirs(d + "/storage"); os.makedirs(d + "/interfaces")
    lines = []
    if r in radios:
        i = radios.index(r); p = port + 10 * i
        shutil.copy(here + "/../XarticuliumInterface.py", d + "/interfaces/"); ids[i].to_file(d + "/storage/transport_identity")
        lines += ["[[Radio]]", "type = XarticuliumInterface", "enabled = yes", f"radio = {radio}", f"access = {access}", f"callsign = {calls[i]}", f"port = {p}", f"kiss_port = {p+2}"]
        if access == "link": lines += [f"[[[{radios[1-i]}]]]", f"callsign = {calls[1-i]}", f"hash = {ids[1-i].hash.hex()}"]
    if r == "gateway": lines += ["[[Net]]", "type = TCPServerInterface", "enabled = yes", "mode = gateway", "listen_ip = 127.0.0.1", f"listen_port = {port+35}"]
    if r == "sender" and gateway: lines += ["[[Net]]", "type = TCPClientInterface", "enabled = yes", "target_host = 127.0.0.1", f"target_port = {port+35}"] + net
    open(d + "/config", "w").write(f"[reticulum]\nenable_transport = {'Yes' if r == 'gateway' else 'No'}\nshare_instance = No\n[stamps]\ndestination_cost = 1\ndestination_value = 1\npr_cost = 1\n[logging]\nloglevel = 6\n[interfaces]\n" + "\n".join(lines) + "\n")
air = subprocess.Popen([os.environ["AIRLAB"], mode, "0.02", str(port), "2"], stdout=open(work + "/air.log", "w"))
time.sleep(1)
env = dict(os.environ, T0=str(time.time()))
ps = [subprocess.Popen([sys.executable, "-u", os.path.abspath(__file__), r, work], stdout=open(f"{work}/{r}.log", "w"), stderr=subprocess.STDOUT, env=env) for r in roles]
ps[roles.index("sender")].wait()
for p in ps + [air]: p.kill()
print("==", name)
for r in ("sender", "receiver"):
    for l in open(f"{work}/{r}.log"):
        if any(k in l for k in ("RESULT", "sending", "GOT", "Error", "Traceback")): print(l.rstrip())
print(open(work + "/air.log").read().splitlines()[-1], flush=True)
