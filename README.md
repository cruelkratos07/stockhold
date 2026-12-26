# Stockhold

What happens when 40 checkouts compete for the last 10 items? Run the race locally with FastAPI and SQLite. A second test simulates 40 retries of a single checkout.

## Run with Python 3.13

From this directory in an active virtual environment:

    python -m pip install -r requirements.txt
    python -m unittest -v
    python demo.py
    python -m uvicorn stockhold:create_app --factory

The demo uses a temporary database and 16 client threads. Expect 10 successes, 30 conflicts and zero units available. The API server keeps its own stock.db with 10 TEA and 3 MUG units.

## Try a checkout

Open [interactive API docs](http://127.0.0.1:8000/docs). Send POST /holds with the Idempotency-Key header set to cart-42 and this body:

    {"sku":"MUG","units":2,"ttl":60}

1. Repeat the request. The same ID comes back. GET /stock/MUG shows one available.
2. Change the quantity under the same key to get a 409 conflict. Only successful reservations consume keys.
3. POST /holds/{id}/confirm before the 60 seconds end to sell both mugs. Alternatively, POST /holds/{id}/release restores availability. Repeating the same action is safe.
4. If neither action happens, the next request at or after the deadline treats the hold as expired. GET /holds/{id} shows the state. Start a new checkout with a fresh key.

## Why it works

Each write takes a SQLite write lock with BEGIN IMMEDIATE before reading the clock. Expiry, the stock check and insertion share one transaction. A second writer sees the first one's committed allocation. Availability is capacity minus held and sold units. A unique key binds each successful request to its original SKU, units and TTL.

GET requests compute expiry without taking the writer lock. The database retains historical holds. It suits a single machine and a small catalog. A busy store would need contention measurements, retention rules and access controls. Keep this unauthenticated demo on localhost. All inventory is synthetic.

[commercetools inventory reservations](https://docs.commercetools.com/api/releases/2026-03-16-inventory-reservations-feature-available-in-public-beta) describes the checkout problem behind this exercise.
