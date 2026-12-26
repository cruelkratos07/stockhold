"""Race 40 checkout requests against 10 units in a disposable database."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

from stockhold import create_app


def race(client, same_key=False):
    def checkout(i):
        return client.post("/holds", json={"sku": "TEA", "units": 1},
                           headers={"Idempotency-Key": "one" if same_key else str(i)})

    with ThreadPoolExecutor(max_workers=16) as pool:
        return list(pool.map(checkout, range(40)))


if __name__ == "__main__":
    with TemporaryDirectory() as folder, TestClient(create_app(Path(folder) / "demo.db")) as client:
        codes = Counter(r.status_code for r in race(client))
        stock = client.get("/stock/TEA").json()
        print(dict(codes), stock)
        assert codes == {200: 10, 409: 30}
        assert stock == dict(capacity=10, available=0, held=10, sold=0)
