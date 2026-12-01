"""200-member rush against a live URL:  python loadtest.py https://your-app.onrender.com [users=200] [capacity=20]
Proves: exactly `capacity` winners, idempotent confirms, books reconcile. Stdlib only."""
import sys, json, threading, uuid, time, urllib.request, urllib.error
BASE = sys.argv[1].rstrip("/"); N = int(sys.argv[2]) if len(sys.argv) > 2 else 200; CAP = int(sys.argv[3]) if len(sys.argv) > 3 else 20
def call(method, path, body=None, token=None, headers=None):
    h = {"Content-Type": "application/json", **(headers or {})}
    if token: h["Authorization"] = "Bearer " + token
    req = urllib.request.Request(BASE + path, method=method, headers=h, data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(req, timeout=120) as r: return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e: return e.code, json.loads(e.read() or b"{}")
tag = uuid.uuid4().hex[:6]
_, org = call("POST", "/api/signup", dict(name="Org", email=f"org{tag}@lt.com", password="secret1")); ot = org["token"]
_, ev = call("POST", "/api/events", dict(name=f"Rush {tag}", capacity=CAP), ot); eid = ev["id"]
print(f"event {eid}: capacity {CAP}, {N} users"); bar = threading.Barrier(N); res = [None] * N
def user(i):
    s, d = call("POST", "/api/signup", dict(name=f"U{i}", email=f"u{i}_{tag}@lt.com", password="secret1")); t = d["token"]
    bar.wait()                                                         # everyone fires at the same instant
    s, h = call("POST", f"/api/events/{eid}/holds", {"seats": 1}, t); out = {"hold": s}
    if s == 201:
        k = {"Idempotency-Key": str(uuid.uuid4())}; hid = h["hold"]["id"]
        s1, b1 = call("POST", f"/api/holds/{hid}/confirm", token=t, headers=k); s2, b2 = call("POST", f"/api/holds/{hid}/confirm", token=t, headers=k)
        out.update(c1=s1, c2=s2, same=b1["booking"]["id"] == b2["booking"]["id"])
    res[i] = out
t0 = time.time(); ts = [threading.Thread(target=user, args=(i,)) for i in range(N)]; [t.start() for t in ts]; [t.join() for t in ts]
won = [r for r in res if r["hold"] == 201]; lost = [r for r in res if r["hold"] == 409]
_, ev = call("GET", "/api/events", token=ot); e = next(x for x in ev["events"] if x["id"] == eid); _, rc = call("GET", "/api/reconcile", token=ot)
checks = {f"exactly {min(CAP, N)} winners": len(won) == min(CAP, N), "everyone else got 409": len(lost) == N - len(won),
          "confirm retry idempotent": all(r["c1"] == 201 and r["c2"] == 200 and r["same"] for r in won),
          "confirmed == winners": e["confirmed"] == len(won), "available == capacity - confirmed": e["available"] == CAP - len(won) and e["held"] == 0,
          "reconcile ok": rc["ok"]}
print(f"winners={len(won)} losers={len(lost)} other={N-len(won)-len(lost)} time={time.time()-t0:.1f}s event={e}")
for k, v in checks.items(): print(("PASS " if v else "FAIL ") + k)
print("ALL PASS" if all(checks.values()) else "SOME FAILED"); sys.exit(0 if all(checks.values()) else 1)
