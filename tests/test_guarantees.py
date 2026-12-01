import os, sys, tempfile, threading, time, unittest, uuid
os.environ["SQLITE_PATH"] = os.path.join(tempfile.mkdtemp(), "t.db")
os.environ["HOLD_TTL_SECONDS"] = "2"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as A

def client(): return A.app.test_client()
def signup(c=None):
    c = c or client(); e = f"{uuid.uuid4().hex[:10]}@t.com"
    r = c.post("/api/signup", json=dict(name="T", email=e, password="secret1")); assert r.status_code == 201, r.json
    return {"Authorization": "Bearer " + r.json["token"]}
def mkevent(h, cap):
    return client().post("/api/events", json=dict(name="E", capacity=cap), headers=h).json["id"]
def avail(h, eid): return next(e for e in client().get("/api/events", headers=h).json["events"] if e["id"] == eid)
def parallel(fns):
    out, bar = [None] * len(fns), threading.Barrier(len(fns))
    def run(i):
        bar.wait(); out[i] = fns[i]()
    ts = [threading.Thread(target=run, args=(i,)) for i in range(len(fns))]
    [t.start() for t in ts]; [t.join() for t in ts]; return out

class T(unittest.TestCase):
    def test_g1_no_oversell(self):
        org = signup(); eid = mkevent(org, 5); users = [signup() for _ in range(40)]
        res = parallel([lambda h=h: client().post(f"/api/events/{eid}/holds", json={"seats": 1}, headers=h).status_code for h in users])
        self.assertEqual(res.count(201), 5); self.assertEqual(res.count(409), 35)
        self.assertEqual(avail(org, eid)["available"], 0)

    def test_g1_last_seat_mixed_sizes(self):
        org = signup(); eid = mkevent(org, 7); users = [signup() for _ in range(30)]
        res = parallel([lambda h=h, n=(i % 3) + 1: client().post(f"/api/events/{eid}/holds", json={"seats": n}, headers=h) for i, h in enumerate(users)])
        taken = sum(r.json["hold"]["qty"] for r in res if r.status_code == 201)
        self.assertLessEqual(taken, 7); self.assertEqual(avail(org, eid)["available"], 7 - taken)

    def test_g2_expiry_releases(self):
        org = signup(); eid = mkevent(org, 2); a, b = signup(), signup()
        self.assertEqual(client().post(f"/api/events/{eid}/holds", json={"seats": 2}, headers=a).status_code, 201)
        self.assertEqual(client().post(f"/api/events/{eid}/holds", json={"seats": 1}, headers=b).status_code, 409)
        time.sleep(2.3)
        self.assertEqual(avail(org, eid)["available"], 2)
        self.assertEqual(client().post(f"/api/events/{eid}/holds", json={"seats": 1}, headers=b).status_code, 201)

    def test_g2_cannot_confirm_expired(self):
        org = signup(); eid = mkevent(org, 2)
        hid = client().post(f"/api/events/{eid}/holds", json={"seats": 1}, headers=org).json["hold"]["id"]; time.sleep(2.3)
        r = client().post(f"/api/holds/{hid}/confirm", headers={**org, "Idempotency-Key": "k"}); self.assertEqual(r.status_code, 409)

    def test_g3_idempotent_confirm_concurrent(self):
        org = signup(); eid = mkevent(org, 3)
        hid = client().post(f"/api/events/{eid}/holds", json={"seats": 2}, headers=org).json["hold"]["id"]
        hh = {**org, "Idempotency-Key": "same-key"}
        res = parallel([lambda: client().post(f"/api/holds/{hid}/confirm", headers=hh) for _ in range(12)])
        self.assertTrue(all(r.status_code in (200, 201) for r in res), [r.json for r in res])
        self.assertEqual({r.json["booking"]["id"] for r in res}, {hid}); self.assertEqual(sum(r.status_code == 201 for r in res), 1)
        self.assertEqual(avail(org, eid)["confirmed"], 2)
        r = client().post(f"/api/holds/{hid}/confirm", headers={**org, "Idempotency-Key": "other"}); self.assertEqual(r.status_code, 409)

    def test_g3_key_reuse_other_hold(self):
        org = signup(); eid = mkevent(org, 5); h = {**org, "Idempotency-Key": "k1"}
        a = client().post(f"/api/events/{eid}/holds", json={"seats": 1}, headers=org).json["hold"]["id"]
        b = client().post(f"/api/events/{eid}/holds", json={"seats": 1}, headers=org).json["hold"]["id"]
        self.assertEqual(client().post(f"/api/holds/{a}/confirm", headers=h).status_code, 201)
        self.assertEqual(client().post(f"/api/holds/{b}/confirm", headers=h).status_code, 422)
        self.assertEqual(client().post(f"/api/holds/{b}/confirm", headers=org).status_code, 400)

    def test_g4_owners_only(self):
        org = signup(); eid = mkevent(org, 5); other = signup()
        hid = client().post(f"/api/events/{eid}/holds", json={"seats": 1}, headers=org).json["hold"]["id"]
        self.assertEqual(client().post(f"/api/holds/{hid}/confirm", headers={**other, "Idempotency-Key": "x"}).status_code, 403)
        self.assertEqual(client().post(f"/api/reservations/{hid}/cancel", headers=other).status_code, 403)
        self.assertEqual(client().get("/api/events").status_code, 401)
        self.assertEqual(avail(org, eid)["held"], 1)

    def test_cancel_releases_once(self):
        org = signup(); eid = mkevent(org, 4)
        hid = client().post(f"/api/events/{eid}/holds", json={"seats": 3}, headers=org).json["hold"]["id"]
        client().post(f"/api/holds/{hid}/confirm", headers={**org, "Idempotency-Key": "z"})
        res = parallel([lambda: client().post(f"/api/reservations/{hid}/cancel", headers=org).status_code for _ in range(8)])
        self.assertEqual(res.count(200), 1); self.assertEqual(avail(org, eid)["available"], 4)

    def test_validation(self):
        org = signup(); eid = mkevent(org, 3)
        for bad in (0, -1, 11, "2", 1.5, None, True):
            self.assertEqual(client().post(f"/api/events/{eid}/holds", json={"seats": bad}, headers=org).status_code, 400, bad)
        self.assertEqual(client().post("/api/events", json={"name": "x", "capacity": 0}, headers=org).status_code, 400)
        self.assertEqual(client().post(f"/api/events/nope/holds", json={"seats": 1}, headers=org).status_code, 404)

    def test_g5_reconcile_after_chaos(self):
        import random; org = signup(); eid = mkevent(org, 20); users = [signup() for _ in range(25)]
        def act(h):
            r = client().post(f"/api/events/{eid}/holds", json={"seats": random.randint(1, 3)}, headers=h)
            if r.status_code == 201:
                hid = r.json["hold"]["id"]; c = random.random()
                if c < .4: client().post(f"/api/holds/{hid}/confirm", headers={**h, "Idempotency-Key": hid})
                elif c < .7: client().post(f"/api/reservations/{hid}/cancel", headers=h)
        parallel([lambda h=h: act(h) for h in users]); time.sleep(2.3)
        rc = client().get("/api/reconcile", headers=org).json; self.assertTrue(rc["ok"], rc)
        e = avail(org, eid); self.assertEqual(e["available"], e["capacity"] - e["held"] - e["confirmed"]); self.assertGreaterEqual(e["available"], 0)

if __name__ == "__main__": unittest.main(verbosity=2)
