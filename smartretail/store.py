"""Local SQLite storage: sales, refunds, sold items, book stock, stock snapshots and an audit log.

* Sales are numbered S-000001..., refunds R-000001... A refund points to its original sale (ref)
  and stores negative quantities and amounts, so totals and revenue are always net of returns.
* Each sale or refund stores a SHA-256 hash of its content chained to the previous record's hash,
  so changing or deleting an old receipt breaks the chain and is detected by verify_chain().
* Book stock: the admin sets how many units are on the shelf; every sale lowers the expected
  number and every return raises it again. Comparing it with what the camera sees shows missing items.
* No camera image is ever stored.
"""

import csv
import hashlib
import io
import json
import sqlite3
import threading
from datetime import datetime, timedelta

SCHEMA = """
CREATE TABLE IF NOT EXISTS sales (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    number TEXT UNIQUE NOT NULL,
    created_at TEXT NOT NULL,
    total REAL NOT NULL,
    items_count INTEGER NOT NULL,
    payment TEXT NOT NULL,
    cash_given REAL,
    change_due REAL,
    prev_hash TEXT NOT NULL,
    hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sale_items (
    sale_id INTEGER NOT NULL REFERENCES sales(id),
    label TEXT NOT NULL,
    name TEXT NOT NULL,
    qty INTEGER NOT NULL,
    unit_price REAL NOT NULL,
    subtotal REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS inventory (
    label TEXT PRIMARY KEY,
    qty INTEGER NOT NULL,
    set_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS stock_snapshots (
    ts TEXT NOT NULL,
    label TEXT NOT NULL,
    count INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_snap_ts ON stock_snapshots(ts);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    detail TEXT
);
"""

GENESIS = "0" * 64


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _record_hash(number, created_at, items, total, payment, cash_given, change_due, prev_hash, ref=None) -> str:
    payload = {
        "number": number, "created_at": created_at, "total": round(total, 2), "payment": payment,
        "cash_given": None if cash_given is None else round(cash_given, 2),
        "change_due": None if change_due is None else round(change_due, 2),
        "items": [[i["label"], i["name"], i["qty"], round(i["unit_price"], 2)] for i in items],
        "prev_hash": prev_hash,
    }
    if ref:  # only refunds carry a reference, so hashes of older sales stay unchanged
        payload["ref"] = ref
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


class Store:
    def __init__(self, path):
        self.lock = threading.Lock()
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        with self.lock:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.executescript(SCHEMA)
            cols = {r["name"] for r in self.db.execute("PRAGMA table_info(sales)")}
            if "ref" not in cols:  # upgrade a v2.0 database in place
                self.db.execute("ALTER TABLE sales ADD COLUMN ref TEXT")
            self.db.commit()

    # ------------------------------------------------------------------ writing sales and refunds
    def _insert(self, prefix, items, payment, cash_given, change_due, ref=None) -> str:
        """items: [{label, name, qty, unit_price}] (negative qty for refunds). Caller holds the lock."""
        total = round(sum(i["qty"] * i["unit_price"] for i in items), 2)
        last = self.db.execute("SELECT hash FROM sales ORDER BY id DESC LIMIT 1").fetchone()
        prev_hash = last["hash"] if last else GENESIS
        n = self.db.execute("SELECT COUNT(*) FROM sales WHERE number LIKE ?", (prefix + "-%",)).fetchone()[0]
        number = f"{prefix}-{n + 1:06d}"
        created_at = now_iso()
        digest = _record_hash(number, created_at, items, total, payment, cash_given, change_due, prev_hash, ref)
        cur = self.db.execute(
            "INSERT INTO sales (number, created_at, total, items_count, payment, cash_given, change_due, prev_hash, hash, ref)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (number, created_at, total, sum(i["qty"] for i in items), payment, cash_given, change_due, prev_hash, digest, ref))
        for i in items:
            self.db.execute("INSERT INTO sale_items VALUES (?,?,?,?,?,?)",
                            (cur.lastrowid, i["label"], i["name"], i["qty"], i["unit_price"], round(i["qty"] * i["unit_price"], 2)))
        self.db.commit()
        return number

    def add_sale(self, items: list[dict], payment: str, cash_given=None, change_due=None) -> dict:
        with self.lock:
            number = self._insert("S", items, payment, cash_given, change_due)
        return self.sale(number)

    def returnable(self, number: str) -> list[dict]:
        """Items of a sale that can still be returned: [{label, name, unit_price, sold, returned, left}]."""
        sale = self.sale(number)
        if not sale or not number.startswith("S-"):
            return []
        with self.lock:
            back = {r["label"]: -r["q"] for r in self.db.execute(
                "SELECT si.label, SUM(si.qty) q FROM sale_items si JOIN sales s ON s.id=si.sale_id WHERE s.ref=? GROUP BY si.label",
                (number,))}
        out = []
        for i in sale["items"]:
            returned = back.get(i["label"], 0)
            out.append({"label": i["label"], "name": i["name"], "unit_price": i["unit_price"], "sold": i["qty"],
                        "returned": returned, "left": i["qty"] - returned})
        return out

    def add_refund(self, number: str, quantities: dict, method: str) -> dict:
        """Refund part or all of sale `number`. quantities: {label: qty to return}. method: 'cash' or 'card'."""
        lines = {r["label"]: r for r in self.returnable(number)}
        items = []
        for label, qty in quantities.items():
            qty = int(qty)
            if qty <= 0:
                continue
            if label not in lines or qty > lines[label]["left"]:
                raise ValueError(f"Cannot return {qty} × {label}: only {lines.get(label, {}).get('left', 0)} left on {number}.")
            items.append({"label": label, "name": lines[label]["name"], "qty": -qty, "unit_price": lines[label]["unit_price"]})
        if not items:
            raise ValueError("Choose at least one item to return.")
        with self.lock:
            refund = self._insert("R", items, method, None, None, ref=number)
        return self.sale(refund)

    # ------------------------------------------------------------------ reading
    def sale(self, number: str):
        with self.lock:
            s = self.db.execute("SELECT * FROM sales WHERE number=?", (number,)).fetchone()
            if not s:
                return None
            items = self.db.execute("SELECT * FROM sale_items WHERE sale_id=? ORDER BY rowid", (s["id"],)).fetchall()
            refunds = [r["number"] for r in self.db.execute("SELECT number FROM sales WHERE ref=? ORDER BY id", (number,))]
        return {**dict(s), "items": [dict(i) for i in items], "refunds": refunds}

    def sales(self, day_from=None, day_to=None, limit=500) -> list[dict]:
        q, args = "SELECT * FROM sales WHERE 1=1", []
        if day_from:
            q += " AND created_at >= ?"; args.append(day_from)
        if day_to:
            q += " AND created_at < ?"; args.append((datetime.fromisoformat(day_to) + timedelta(days=1)).date().isoformat())
        q += " ORDER BY id DESC LIMIT ?"; args.append(limit)
        with self.lock:
            return [dict(r) for r in self.db.execute(q, args).fetchall()]

    def summary(self, day=None) -> dict:
        day = day or datetime.now().date().isoformat()
        nxt = (datetime.fromisoformat(day) + timedelta(days=1)).date().isoformat()
        with self.lock:
            r = self.db.execute(
                "SELECT SUM(number LIKE 'S-%') n, SUM(number LIKE 'R-%') refunds,"
                " COALESCE(SUM(CASE WHEN number LIKE 'R-%' THEN -total END),0) refunded,"
                " COALESCE(SUM(total),0) revenue, COALESCE(SUM(items_count),0) items"
                " FROM sales WHERE created_at >= ? AND created_at < ?", (day, nxt)).fetchone()
            top = self.db.execute(
                "SELECT si.name, SUM(si.qty) qty, SUM(si.subtotal) revenue FROM sale_items si JOIN sales s ON s.id=si.sale_id"
                " WHERE s.created_at >= ? AND s.created_at < ? GROUP BY si.label HAVING qty > 0 ORDER BY qty DESC LIMIT 5",
                (day, nxt)).fetchall()
        return {"day": day, "sales": r["n"] or 0, "refunds": r["refunds"] or 0, "refunded": round(r["refunded"], 2),
                "revenue": round(r["revenue"], 2), "items": r["items"], "top": [dict(t) for t in top]}

    def daily_revenue(self, days=7) -> list[dict]:
        start = (datetime.now().date() - timedelta(days=days - 1)).isoformat()
        with self.lock:
            rows = {r["d"]: dict(r) for r in self.db.execute(
                "SELECT substr(created_at,1,10) d, SUM(number LIKE 'S-%') n, SUM(total) revenue FROM sales"
                " WHERE created_at >= ? GROUP BY d", (start,))}
        out = []
        for k in range(days):
            d = (datetime.now().date() - timedelta(days=days - 1 - k)).isoformat()
            r = rows.get(d, {"n": 0, "revenue": 0})
            out.append({"day": d, "sales": r["n"] or 0, "revenue": round(r["revenue"] or 0, 2)})
        return out

    def verify_chain(self) -> dict:
        """Recompute every record hash; report the first one that was changed, if any."""
        with self.lock:
            sales = self.db.execute("SELECT * FROM sales ORDER BY id").fetchall()
            items = {}
            for i in self.db.execute("SELECT * FROM sale_items ORDER BY rowid"):
                items.setdefault(i["sale_id"], []).append(dict(i))
        prev = GENESIS
        for s in sales:
            expected = _record_hash(s["number"], s["created_at"], items.get(s["id"], []), s["total"], s["payment"],
                                    s["cash_given"], s["change_due"], prev, s["ref"])
            if s["prev_hash"] != prev or s["hash"] != expected:
                return {"ok": False, "checked": len(sales), "first_bad": s["number"]}
            prev = s["hash"]
        return {"ok": True, "checked": len(sales), "first_bad": None}

    def sales_csv(self, day_from=None, day_to=None) -> str:
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["receipt", "type", "refers_to", "date_time", "item", "qty", "unit_price", "subtotal", "receipt_total", "payment"])
        for s in reversed(self.sales(day_from, day_to, limit=100000)):
            full = self.sale(s["number"])
            kind = "refund" if s["number"].startswith("R-") else "sale"
            for i in full["items"]:
                w.writerow([s["number"], kind, s["ref"] or "", s["created_at"], i["name"], i["qty"], f'{i["unit_price"]:.2f}',
                            f'{i["subtotal"]:.2f}', f'{s["total"]:.2f}', s["payment"]])
        return buf.getvalue()

    # ------------------------------------------------------------------ book stock
    def set_inventory(self, label: str, qty) -> None:
        with self.lock:
            if qty is None:
                self.db.execute("DELETE FROM inventory WHERE label=?", (label,))
            else:
                self.db.execute("INSERT INTO inventory VALUES (?,?,?) ON CONFLICT(label) DO UPDATE SET qty=excluded.qty, set_at=excluded.set_at",
                                (label, int(qty), now_iso()))
            self.db.commit()

    def book_stock(self) -> dict:
        """{label: {set, sold, returned, expected, set_at}} for products with a stock level set by the admin."""
        with self.lock:
            inv = self.db.execute("SELECT * FROM inventory").fetchall()
            out = {}
            for row in inv:
                r = self.db.execute(
                    "SELECT COALESCE(SUM(CASE WHEN si.qty > 0 THEN si.qty END),0) sold,"
                    " COALESCE(SUM(CASE WHEN si.qty < 0 THEN -si.qty END),0) returned"
                    " FROM sale_items si JOIN sales s ON s.id=si.sale_id WHERE si.label=? AND s.created_at >= ?",
                    (row["label"], row["set_at"])).fetchone()
                out[row["label"]] = {"set": row["qty"], "sold": r["sold"], "returned": r["returned"],
                                     "expected": row["qty"] - r["sold"] + r["returned"], "set_at": row["set_at"]}
        return out

    # ------------------------------------------------------------------ stock history
    def add_snapshot(self, counts: dict) -> None:
        ts = now_iso()
        with self.lock:
            self.db.executemany("INSERT INTO stock_snapshots VALUES (?,?,?)", [(ts, k, int(v)) for k, v in counts.items()])
            self.db.commit()

    def stock_history(self, hours=24) -> dict:
        since = (datetime.now() - timedelta(hours=hours)).isoformat(timespec="seconds")
        with self.lock:
            rows = self.db.execute("SELECT ts, label, count FROM stock_snapshots WHERE ts >= ? ORDER BY ts", (since,)).fetchall()
        series: dict[str, list] = {}
        for r in rows:
            series.setdefault(r["label"], []).append((r["ts"], r["count"]))
        return series

    # ------------------------------------------------------------------ audit
    def audit(self, actor: str, action: str, detail: str = "") -> None:
        with self.lock:
            self.db.execute("INSERT INTO audit (ts, actor, action, detail) VALUES (?,?,?,?)", (now_iso(), actor, action, detail))
            self.db.commit()

    def audit_log(self, limit=300) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.db.execute("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,))]
