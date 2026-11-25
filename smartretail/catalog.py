"""Product catalogue: which detected classes are for sale, their display name and price (MAD).

prices.json accepts, per class:
  6.0                                  -> price, display name derived from the class
  {"name": "Water 1.5 L", "price": 6}  -> custom display name
  null                                 -> not for sale (people, tables, cars...)
"""

import json
import logging
import threading
from pathlib import Path

logger = logging.getLogger(__name__)

DEFAULT_CURRENCY = "MAD"
# A café / snack-bar menu for the generic COCO model, in dirhams.
# Only what a customer actually buys is priced: drinks and food. Tableware (spoon, fork, knife,
# table...) and customers' own things (phone, bag, laptop...) are never billed (they are null).
# The generic model cannot tell water from soda or tea from coffee: train a custom model for that.
DEFAULT_COCO_PRICES = {
    "bottle": {"name": "Water / soda", "price": 10.00},
    "cup": {"name": "Coffee", "price": 12.00},
    "bowl": {"name": "Coffee (glass)", "price": 12.00},
    "wine glass": {"name": "Juice", "price": 15.00},
    "sandwich": {"name": "Sandwich", "price": 25.00},
    "hot dog": {"name": "Hot dog", "price": 20.00},
    "pizza": {"name": "Pizza", "price": 45.00},
    "donut": {"name": "Donut", "price": 10.00},
    "cake": {"name": "Cake slice", "price": 18.00},
    "banana": {"name": "Banana", "price": 3.00},
    "apple": {"name": "Apple", "price": 3.00},
    "orange": {"name": "Orange", "price": 2.50},
}


class Catalog:
    def __init__(self, path: Path, class_names: dict):
        self.path = Path(path)
        self.lock = threading.Lock()
        if not self.path.exists():
            names = list(class_names.values())
            is_coco = "person" in names and "bottle" in names
            items = {n: (DEFAULT_COCO_PRICES.get(n) if is_coco else {"name": n.capitalize(), "price": 1.00}) for n in names}
            self.path.write_text(json.dumps({"currency": DEFAULT_CURRENCY, "items": items}, indent=2))
            logger.info("Created price list %s - edit it (or use the admin portal) to set your prices", self.path)
        self.reload()

    def reload(self) -> None:
        data = json.loads(self.path.read_text())
        with self.lock:
            self.currency = str(data.get("currency", DEFAULT_CURRENCY)).strip()
            self._items = {}
            for label, value in data.get("items", {}).items():
                if isinstance(value, dict):
                    self._items[label] = {"name": value.get("name") or label.capitalize(), "price": value.get("price")}
                else:
                    self._items[label] = {"name": label.capitalize(), "price": value}

    def price(self, label: str):
        with self.lock:
            item = self._items.get(label)
            return None if item is None else item["price"]

    def name(self, label: str) -> str:
        with self.lock:
            item = self._items.get(label)
            return item["name"] if item else label.capitalize()

    def sellable(self, label: str) -> bool:
        return self.price(label) is not None

    def items(self) -> list[dict]:
        with self.lock:
            return [{"label": k, **v} for k, v in sorted(self._items.items())]

    def money(self, amount: float) -> str:
        return f"{amount:,.2f} {self.currency}"

    def update(self, changes: dict) -> None:
        """changes: {label: {"name": str, "price": float|None}} -> saved to prices.json."""
        with self.lock:
            for label, item in changes.items():
                if label in self._items:
                    self._items[label] = item
            out = {}
            for label, item in self._items.items():
                default_name = label.capitalize()
                if item["price"] is not None and item["name"] != default_name:
                    out[label] = {"name": item["name"], "price": item["price"]}
                else:
                    out[label] = item["price"]
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"currency": self.currency, "items": out}, indent=2))
            tmp.replace(self.path)
