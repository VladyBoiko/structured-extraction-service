"""The orders database: built from data/agent/orders.yaml, opened read-only by the server.

The server never writes: the connection is opened with SQLite's `mode=ro` and `PRAGMA query_only`, and it runs only
the fixed, parameterised queries below. Return requests (the agent's one write action) live in another database.
"""

import sqlite3
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "data" / "agent" / "orders.yaml"
DB = ROOT / "data" / "agent" / "orders.db"

SCHEMA = """
CREATE TABLE customers (customer_id TEXT PRIMARY KEY, name TEXT NOT NULL, region TEXT NOT NULL, language TEXT NOT NULL);
CREATE TABLE orders (
    order_id TEXT PRIMARY KEY, customer_id TEXT NOT NULL REFERENCES customers, region TEXT NOT NULL,
    status TEXT NOT NULL, ordered_at TEXT NOT NULL, delivered_at TEXT, payment_method TEXT NOT NULL,
    total REAL NOT NULL, currency TEXT NOT NULL);
CREATE TABLE order_items (
    order_id TEXT NOT NULL REFERENCES orders, line INTEGER NOT NULL, sku TEXT NOT NULL, product TEXT NOT NULL,
    category TEXT NOT NULL, quantity INTEGER NOT NULL, price REAL NOT NULL, PRIMARY KEY (order_id, line));
CREATE TABLE shipments (
    tracking_number TEXT PRIMARY KEY, order_id TEXT NOT NULL REFERENCES orders, carrier TEXT NOT NULL,
    status TEXT NOT NULL, last_city TEXT);
"""


def seed(source: Path = SOURCE, db: Path = DB) -> Path:
    """(Re)build the database from the YAML source."""
    data = yaml.safe_load(source.read_text(encoding="utf-8"))
    db.parent.mkdir(parents=True, exist_ok=True)
    db.unlink(missing_ok=True)
    con = sqlite3.connect(db)
    try:
        con.executescript(SCHEMA)
        customers = data["customers"]
        for cid, c in customers.items():
            con.execute("INSERT INTO customers VALUES (?, ?, ?, ?)", (cid, c["name"], c["region"], c["language"]))
        for o in data["orders"]:
            region = customers[o["customer"]]["region"]
            currency = "UAH" if region == "UA" else "EUR"
            price_key = "price_uah" if currency == "UAH" else "price_eur"
            items = [data["products"][sku] | {"sku": sku} for sku in o["items"]]
            total = sum(i[price_key] for i in items)
            con.execute("INSERT INTO orders VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (o["order_id"], o["customer"], region, o["status"], str(o["ordered"]),
                         str(o["delivered"]) if o["delivered"] else None, o["payment"], total, currency))
            for n, i in enumerate(items, 1):
                con.execute("INSERT INTO order_items VALUES (?, ?, ?, ?, ?, 1, ?)",
                            (o["order_id"], n, i["sku"], i["name"], i["category"], i[price_key]))
            if s := o.get("shipment"):
                con.execute("INSERT INTO shipments VALUES (?, ?, ?, ?, ?)",
                            (str(s["tracking"]), o["order_id"], s["carrier"], s["status"], s.get("city")))
        con.commit()
    finally:
        con.close()
    return db


def connect_readonly(db: Path = DB) -> sqlite3.Connection:
    """A connection that cannot write: the file is opened read-only and queries are limited to reads."""
    if not db.exists():
        seed(db=db)
    con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, check_same_thread=False)
    con.execute("PRAGMA query_only = ON")
    con.row_factory = sqlite3.Row
    return con


# The only queries the server runs. Every one is filtered by the session's customer, so another customer's data is
# never read into the server's answer; ownership is checked separately to tell "not found" from "access denied".
OWNER_OF_ORDER = "SELECT customer_id FROM orders WHERE order_id = ?"
ORDER = "SELECT * FROM orders WHERE order_id = ? AND customer_id = ?"
ORDER_ITEMS = "SELECT product, sku, category, quantity, price FROM order_items WHERE order_id = ? ORDER BY line"
ORDER_SHIPMENTS = "SELECT tracking_number, carrier, status, last_city FROM shipments WHERE order_id = ?"
ORDERS_OF_CUSTOMER = "SELECT * FROM orders WHERE customer_id = ? ORDER BY ordered_at DESC"
OWNER_OF_SHIPMENT = ("SELECT o.customer_id FROM shipments s JOIN orders o ON o.order_id = s.order_id "
                     "WHERE s.tracking_number = ?")
SHIPMENT = ("SELECT s.tracking_number, s.order_id, s.carrier, s.status, s.last_city FROM shipments s "
            "JOIN orders o ON o.order_id = s.order_id WHERE s.tracking_number = ? AND o.customer_id = ?")
