import sqlite3
from contextlib import closing
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

from demo import race
from stockhold import create_app


class Checkout(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "test.db"
        self.now = 100
        self.client = self.open_client()

    def open_client(self):
        client = TestClient(create_app(self.path, lambda: self.now))
        self.addCleanup(client.close)
        return client

    def book(self, key="a", **kwargs):
        return self.client.post("/holds", headers={"Idempotency-Key": key},
                                json={"sku": "MUG", "units": 2, "ttl": 5} | kwargs)

    def stock(self):
        return self.client.get("/stock/MUG").json()

    def test_parallel_retries(self):
        results = race(self.client, same_key=True)
        self.assertEqual(len({r.json()["id"] for r in results}), 1)
        self.assertEqual(self.client.get("/stock/TEA").json()["held"], 1)

    def test_restart(self):
        original = self.book().json()
        self.client.close()
        self.client = self.open_client()
        self.assertEqual(self.book().json(), original)
        self.assertEqual(self.stock()["available"], 1)

    def test_conflict(self):
        self.book()
        self.assertEqual(self.book(ttl=6).status_code, 409)
        self.assertEqual(self.book("b").status_code, 409)
        self.assertEqual(self.book("b", units=1).status_code, 200)

    def test_reads_during_write(self):
        uid = self.book().json()["id"]
        with closing(sqlite3.connect(self.path)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            self.assertEqual(self.stock()["available"], 1)
            self.now += 5
            self.assertEqual(self.stock()["available"], 3)
            self.assertEqual(self.client.get(f"/holds/{uid}").json()["state"], "expired")

    def test_exact_deadline(self):
        uid = self.book().json()["id"]
        self.now += 5
        self.assertEqual(self.client.post(f"/holds/{uid}/confirm").status_code, 409)
        self.assertEqual(self.book().json()["state"], "expired")
        self.assertEqual(self.book("new", units=3).status_code, 200)

    def test_sale(self):
        url = "/holds/" + self.book().json()["id"]
        for _ in range(2):
            self.assertEqual(self.client.post(url + "/confirm").json()["state"], "sold")
        self.now += 60
        self.assertEqual(self.client.post(url + "/release").status_code, 409)
        self.assertEqual(self.stock(), dict(capacity=3, held=0, available=1, sold=2))

    def test_release(self):
        url = "/holds/" + self.book().json()["id"]
        for _ in range(2):
            self.assertEqual(self.client.post(url + "/release").status_code, 200)
        self.assertEqual(self.client.post(url + "/confirm").status_code, 409)
        self.assertEqual(self.stock()["available"], 3)

    def test_validation(self):
        for value in [True, 0, -1, "2", 10001]:
            self.assertEqual(self.book(units=value).status_code, 422)
        self.assertEqual(self.book(sku="UNKNOWN").status_code, 404)
        self.assertEqual(self.client.get("/holds/missing").status_code, 404)
        self.assertEqual(self.client.post("/holds", json={"sku": "MUG", "units": 1}).status_code, 422)
