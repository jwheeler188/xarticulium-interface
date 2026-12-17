#!/usr/bin/env python3
"""Real Reticulum nodes on simulated Xara stations. Set AIRLAB to the built airlab program.

run.py NAME SIMMODE PORT RADIO ACCESS [--hub] [--extra "key = value"]... SIZES...
--hub: station A is a Reticulum transport node, and B fetches data from C through it (link mode).
"""
# Stamp costs are set to 1 so that computing them doesn't blur the radio timings.
import os, subprocess, sys, tempfile, time, shutil
a = sys.argv[1:]
hub = "--hub" in a
if hub: a.remove("--hub")
extra = []
while "--extra" in a: i = a.index("--extra"); extra.append(a[i+1]); del a[i:i+2]
name, mode, port, radio, access, sizes = a[0], a[1], int(a[2]), a[3], a[4], a[5:]
here = os.path.dirname(os.path.abspath(__file__))
work = os.path.join(tempfile.gettempdir(), "xara-sim", name); shutil.rmtree(work, ignore_errors=True)
import RNS
calls = ["N0CALL", "N1CALL-5", "N2CALL-7"] if hub else ["N0CALL", "N1CALL"]
roles = ["hub", "client", "server"] if hub else ["server", "client"]
ids = [RNS.Identity() for _ in calls]
for i, role in enumerate(roles):
    d = f"{work}/{role}"; os.makedirs(d + "/storage"); os.makedirs(d + "/interfaces")
    shutil.copy(here + "/../XarticuliumInterface.py", d + "/interfaces/"); ids[i].to_file(d + "/storage/transport_identity")
    p = port + 10 * i
    lines = ["type = XarticuliumInterface", "enabled = yes", f"radio = {radio}", f"access = {access}", f"callsign = {calls[i]}", f"port = {p}", f"kiss_port = {p+2}"] + extra
    if access == "link":
        for j in range(len(calls)):
            if j != i and (not hub or 0 in (i, j)): lines += [f"[[[{roles[j]}]]]", f"callsign = {calls[j]}", f"hash = {ids[j].hash.hex()}"]
    open(d + "/config", "w").write(f"[reticulum]\nenable_transport = {'Yes' if role == 'hub' else 'No'}\nshare_instance = No\n[stamps]\ndestination_cost = 1\ndestination_value = 1\npr_cost = 1\n[logging]\nloglevel = 5\n[interfaces]\n[[Xara]]\n" + "\n".join(lines) + "\n")
air = subprocess.Popen([os.environ["AIRLAB"], mode, "0.02", str(port), str(len(calls))], stdout=open(work + "/air.log", "w"))
time.sleep(1)
node = lambda r, *x: subprocess.Popen([sys.executable, "-u", here + "/node.py", r, f"{work}/{r}", *x], stdout=open(f"{work}/{r}.log", "w"), stderr=subprocess.STDOUT)
ps = [node(r) for r in roles if r != "client"]
c = node("client", *sizes); c.wait()
for p in ps + [air]: p.kill()
print("==", name)
for l in open(work + "/client.log"):
    if any(k in l for k in ("RESULT", "attempt", "stats", "Error")): print(l.rstrip())
print(open(work + "/air.log").read().splitlines()[-1], flush=True)
