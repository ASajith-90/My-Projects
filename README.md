# SeatLock — limited-capacity event booking

Flask + PostgreSQL (SQLite for local dev). Plain-JS UI at `/`. API under `/api`.

## Run locally
```
pip install flask            # (or: pip install -r requirements.txt)
python app.py                # http://localhost:8000  (SQLite file seatlock.db)
python tests/test_guarantees.py          # 10 tests: G1–G5, concurrency, validation
python loadtest.py http://localhost:8000 200 20   # 200 users race for 20 seats
```
Production: set `DATABASE_URL` (Postgres). Optional: `HOLD_TTL_SECONDS` (default 120), `MAX_SEATS_PER_HOLD` (10).

## Deploy (Render, free)
Push to GitHub → Render → New → Blueprint → pick repo (`render.yaml` creates web service + Postgres). Open the URL, then run `python loadtest.py <url> 200 20`.

## How each guarantee is enforced
| | Mechanism |
|---|---|
| G1 no oversell | `UPDATE events SET available = available - :n WHERE id=:id AND available >= :n` (row lock, atomic) + `CHECK (available >= 0 AND available <= capacity)`. No if-check in Python decides anything. |
| G2 expiry | Lazy sweep on every list/hold/my-bookings call: `held→expired` status flip, seats returned only if that UPDATE changed 1 row (so release happens once). Confirm also requires `expires_at > now` in SQL. |
| G3 idempotency | `idempotency(user_id, key)` PRIMARY KEY inserted in the same transaction as the confirm. Replays return the stored booking (200); concurrent duplicates hit the PK and re-read. Same key on a different hold → 422. |
| G4 owners only | Every confirm/cancel checks `reservation.user_id == token user` server-side → 403. All endpoints need a Bearer token → 401. |
| G5 reconcile | `GET /api/reconcile` recomputes `capacity − held − confirmed` from reservation rows and compares to `events.available`. |

## API
`POST /api/signup|login` · `POST /api/events {name,capacity}` · `GET /api/events` · `POST /api/events/:id/holds {seats}` ·
`POST /api/holds/:id/confirm` (header `Idempotency-Key`) · `POST /api/reservations/:id/cancel` · `GET /api/me/reservations` · `GET /api/reconcile`

## Known trade-offs
Lazy expiry (no background job) — correct but writes happen on reads. Cancelling a confirmed booking is allowed and refunds seats. Tokens don't expire (fine for this scope).
