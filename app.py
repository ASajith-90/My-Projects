"""SeatLock - limited-capacity event booking backend.
Oversell protection lives in the DATABASE:
  * events.available has CHECK(available >= 0 AND available <= capacity)
  * holds use a single atomic  UPDATE events SET available = available - :n WHERE id=:id AND available >= :n
  * seats are returned only when a reservation row wins a status transition (held->expired/cancelled), so release happens exactly once
Works on PostgreSQL (DATABASE_URL set, production) or SQLite (local dev/tests).
"""
import os, time, uuid, secrets, sqlite3
from functools import wraps
from flask import Flask, request, jsonify, g, send_from_directory
from werkzeug.security import generate_password_hash, check_password_hash

DATABASE_URL = os.environ.get("DATABASE_URL")
PG = bool(DATABASE_URL)
SQLITE_PATH = os.environ.get("SQLITE_PATH", "seatlock.db")
ttl = lambda: int(os.environ.get("HOLD_TTL_SECONDS", "120"))
MAX_PER_HOLD = int(os.environ.get("MAX_SEATS_PER_HOLD", "10"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY, email TEXT UNIQUE NOT NULL, name TEXT NOT NULL, pw TEXT NOT NULL, created DOUBLE PRECISION NOT NULL);
CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id));
CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY, name TEXT NOT NULL, capacity INTEGER NOT NULL CHECK(capacity > 0),
  available INTEGER NOT NULL CHECK(available >= 0 AND available <= capacity),
  organiser_id TEXT NOT NULL REFERENCES users(id), created DOUBLE PRECISION NOT NULL);
CREATE TABLE IF NOT EXISTS reservations(id TEXT PRIMARY KEY, event_id TEXT NOT NULL REFERENCES events(id),
  user_id TEXT NOT NULL REFERENCES users(id), qty INTEGER NOT NULL CHECK(qty > 0),
  status TEXT NOT NULL CHECK(status IN ('held','confirmed','cancelled','expired')),
  expires_at DOUBLE PRECISION NOT NULL, created DOUBLE PRECISION NOT NULL);
CREATE INDEX IF NOT EXISTS ix_res_event ON reservations(event_id, status);
CREATE INDEX IF NOT EXISTS ix_res_user ON reservations(user_id);
CREATE TABLE IF NOT EXISTS idempotency(user_id TEXT NOT NULL, key TEXT NOT NULL, reservation_id TEXT NOT NULL, PRIMARY KEY(user_id, key));
"""

class ApiError(Exception):
    def __init__(self, code, msg, **extra): self.code, self.msg, self.extra = code, msg, extra

def is_integrity(e): return any(c.__name__ == "IntegrityError" for c in type(e).__mro__)

class Tx:
    """One DB transaction. SQLite: BEGIN IMMEDIATE (single writer). Postgres: READ COMMITTED + row locks from UPDATE."""
    def __init__(self, write=True): self.write = write
    def __enter__(self):
        if PG:
            import psycopg; from psycopg.rows import dict_row
            self.c = psycopg.connect(DATABASE_URL, row_factory=dict_row)
        else:
            self.c = sqlite3.connect(SQLITE_PATH, timeout=60, isolation_level=None)
            self.c.row_factory = sqlite3.Row
            self.c.execute("BEGIN IMMEDIATE" if self.write else "BEGIN")
        return self
    def __exit__(self, et, ev, tb):
        try:
            if PG: (self.c.rollback if et else self.c.commit)()
            else: self.c.execute("ROLLBACK" if et else "COMMIT")
        finally: self.c.close()
    def run(self, sql, args=()):
        return self.c.execute(sql.replace("?", "%s") if PG else sql, args)

def init_db():
    with Tx() as tx:
        if PG: tx.run("SELECT pg_advisory_xact_lock(424242)")
        for stmt in SCHEMA.split(";"):
            if stmt.strip(): tx.run(stmt)

def sweep(tx, event_id=None):
    """Lazy expiry (G2): every expired hold flips held->expired and returns its seats exactly once."""
    sql, args = "SELECT id, event_id, qty FROM reservations WHERE status='held' AND expires_at <= ?", [time.time()]
    if event_id: sql += " AND event_id = ?"; args.append(event_id)
    for r in tx.run(sql + " ORDER BY id", args).fetchall():
        if tx.run("UPDATE reservations SET status='expired' WHERE id=? AND status='held'", (r["id"],)).rowcount == 1:
            tx.run("UPDATE events SET available = available + ? WHERE id=?", (r["qty"], r["event_id"]))

app = Flask(__name__, static_folder="static")
init_db()

@app.errorhandler(ApiError)
def _api_err(e): return jsonify(error=e.msg, **e.extra), e.code
@app.errorhandler(404)
def _404(e): return jsonify(error="not found"), 404
@app.errorhandler(405)
def _405(e): return jsonify(error="method not allowed"), 405

def auth(f):
    @wraps(f)
    def w(*a, **k):
        h = request.headers.get("Authorization", "")
        with Tx(False) as tx:
            u = tx.run("SELECT u.id, u.name, u.email FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?",
                       (h[7:] if h.startswith("Bearer ") else "",)).fetchone()
        if not u: raise ApiError(401, "authentication required")
        g.user = dict(u)
        return f(*a, **k)
    return w

def as_int(v, name, lo, hi):
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        raise ApiError(400, f"{name} must be an integer between {lo} and {hi}")
    return v

def view(r):
    r = dict(r); now = time.time()
    if r["status"] == "held" and r["expires_at"] <= now: r["status"] = "expired"
    r["ttl_remaining"] = max(0, round(r["expires_at"] - now, 1)) if r["status"] == "held" else 0
    return r

def new_token(tx, uid):
    t = secrets.token_urlsafe(32); tx.run("INSERT INTO tokens(token,user_id) VALUES(?,?)", (t, uid)); return t

# ---------- accounts ----------
@app.post("/api/signup")
def signup():
    b = request.get_json(silent=True) or {}
    name, email, pw = str(b.get("name", "")).strip(), str(b.get("email", "")).strip().lower(), str(b.get("password", ""))
    if not name or "@" not in email or len(pw) < 6: raise ApiError(400, "name, valid email and password (min 6 chars) required")
    uid = str(uuid.uuid4())
    try:
        with Tx() as tx:
            tx.run("INSERT INTO users VALUES(?,?,?,?,?)", (uid, email, name, generate_password_hash(pw, method="pbkdf2:sha256:150000"), time.time()))
            tok = new_token(tx, uid)
    except Exception as e:
        if is_integrity(e): raise ApiError(409, "email already registered")
        raise
    return jsonify(token=tok, user=dict(id=uid, name=name, email=email)), 201

@app.post("/api/login")
def login():
    b = request.get_json(silent=True) or {}
    with Tx() as tx:
        u = tx.run("SELECT * FROM users WHERE email=?", (str(b.get("email", "")).strip().lower(),)).fetchone()
        if not u or not check_password_hash(u["pw"], str(b.get("password", ""))): raise ApiError(401, "invalid email or password")
        tok = new_token(tx, u["id"])
    return jsonify(token=tok, user=dict(id=u["id"], name=u["name"], email=u["email"]))

# ---------- events ----------
EV_SQL = """SELECT e.id, e.name, e.capacity, e.available, e.organiser_id,
 (SELECT COALESCE(SUM(qty),0) FROM reservations r WHERE r.event_id=e.id AND r.status='held') AS held,
 (SELECT COALESCE(SUM(qty),0) FROM reservations r WHERE r.event_id=e.id AND r.status='confirmed') AS confirmed
 FROM events e"""

@app.post("/api/events")
@auth
def create_event():
    b = request.get_json(silent=True) or {}
    name = str(b.get("name", "")).strip()
    if not name or len(name) > 120: raise ApiError(400, "name required (max 120 chars)")
    cap = as_int(b.get("capacity"), "capacity", 1, 100000)
    eid = str(uuid.uuid4())
    with Tx() as tx:
        tx.run("INSERT INTO events VALUES(?,?,?,?,?,?)", (eid, name, cap, cap, g.user["id"], time.time()))
    return jsonify(id=eid, name=name, capacity=cap, available=cap), 201

@app.get("/api/events")
@auth
def list_events():
    with Tx() as tx:
        sweep(tx)
        rows = tx.run(EV_SQL + " ORDER BY e.created DESC").fetchall()
    return jsonify(events=[dict(r) for r in rows], hold_ttl_seconds=ttl(), max_seats_per_hold=MAX_PER_HOLD)

@app.get("/api/reconcile")
@auth
def reconcile():
    """G5: available == capacity - active_holds - confirmed for every event."""
    with Tx() as tx:
        sweep(tx)
        rows = [dict(r) for r in tx.run(EV_SQL).fetchall()]
    for r in rows: r["expected_available"] = r["capacity"] - r["held"] - r["confirmed"]; r["ok"] = r["expected_available"] == r["available"]
    return jsonify(ok=all(r["ok"] for r in rows), events=rows)

# ---------- hold / confirm / cancel ----------
@app.post("/api/events/<eid>/holds")
@auth
def hold(eid):
    b = request.get_json(silent=True) or {}
    n = as_int(b.get("seats"), "seats", 1, MAX_PER_HOLD)
    rid, now = str(uuid.uuid4()), time.time()
    with Tx() as tx:
        sweep(tx, eid)
        if not tx.run("SELECT 1 FROM events WHERE id=?", (eid,)).fetchone(): raise ApiError(404, "event not found")
        # G1: atomic conditional decrement - the database decides, never application code
        if tx.run("UPDATE events SET available = available - ? WHERE id=? AND available >= ?", (n, eid, n)).rowcount != 1:
            av = tx.run("SELECT available FROM events WHERE id=?", (eid,)).fetchone()["available"]
            raise ApiError(409, f"only {av} seat(s) left", available=av)
        tx.run("INSERT INTO reservations VALUES(?,?,?,?,?,?,?)", (rid, eid, g.user["id"], n, "held", now + ttl(), now))
        r = tx.run("SELECT * FROM reservations WHERE id=?", (rid,)).fetchone()
    return jsonify(hold=view(r)), 201

@app.post("/api/holds/<rid>/confirm")
@auth
def confirm(rid):
    key = (request.headers.get("Idempotency-Key") or "").strip()
    if not key or len(key) > 200: raise ApiError(400, "Idempotency-Key header required")
    for _ in range(4):
        try: return _confirm(rid, key)
        except ApiError: raise
        except Exception as e:
            if is_integrity(e): continue   # concurrent retry with same key lost the insert race -> re-read stored result
            raise
    raise ApiError(503, "busy, please retry")

def _confirm(rid, key):
    uid = g.user["id"]
    with Tx() as tx:
        r = tx.run("SELECT * FROM reservations WHERE id=?", (rid,)).fetchone()
        if not r: raise ApiError(404, "hold not found")
        if r["user_id"] != uid: raise ApiError(403, "not your hold")                       # G4
        prev = tx.run("SELECT reservation_id FROM idempotency WHERE user_id=? AND key=?", (uid, key)).fetchone()
        if prev:                                                                             # G3: replay
            if prev["reservation_id"] != rid: raise ApiError(422, "Idempotency-Key was already used for a different hold")
            return jsonify(booking=view(r), idempotent_replay=True), 200
        tx.run("INSERT INTO idempotency VALUES(?,?,?)", (uid, key, rid))                    # PK(user,key) = DB-level dedupe
        if tx.run("UPDATE reservations SET status='confirmed' WHERE id=? AND user_id=? AND status='held' AND expires_at > ?",
                  (rid, uid, time.time())).rowcount != 1:
            raise ApiError(409, "hold has expired" if r["status"] == "held" else f"hold is already {r['status']}")
        r = tx.run("SELECT * FROM reservations WHERE id=?", (rid,)).fetchone()
        return jsonify(booking=view(r), idempotent_replay=False), 201

@app.post("/api/reservations/<rid>/cancel")
@auth
def cancel(rid):
    uid = g.user["id"]
    with Tx() as tx:
        r = tx.run("SELECT * FROM reservations WHERE id=?", (rid,)).fetchone()
        if not r: raise ApiError(404, "not found")
        if r["user_id"] != uid: raise ApiError(403, "not your reservation")                 # G4
        if tx.run("UPDATE reservations SET status='cancelled' WHERE id=? AND user_id=? AND status IN ('held','confirmed')", (rid, uid)).rowcount != 1:
            raise ApiError(409, f"already {r['status']}")
        tx.run("UPDATE events SET available = available + ? WHERE id=?", (r["qty"], r["event_id"]))   # released exactly once
        r = tx.run("SELECT * FROM reservations WHERE id=?", (rid,)).fetchone()
    return jsonify(reservation=view(r))

@app.get("/api/me/reservations")
@auth
def mine():
    with Tx() as tx:
        sweep(tx)
        rows = tx.run("SELECT r.*, e.name AS event_name FROM reservations r JOIN events e ON e.id=r.event_id WHERE r.user_id=? ORDER BY r.created DESC",
                      (g.user["id"],)).fetchall()
    return jsonify(reservations=[view(r) for r in rows])

@app.get("/health")
def health(): return jsonify(ok=True)

@app.get("/")
def index(): return send_from_directory("static", "index.html")

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8000)), threaded=True)
