"""Cart and receipt logic for the self-checkout (no GUI code here)."""

from collections import OrderedDict


class Cart:
    def __init__(self, catalog):
        self.catalog = catalog
        self.items: "OrderedDict[str, int]" = OrderedDict()

    def add_counts(self, counts: dict) -> tuple[list[str], list[str]]:
        """Add detected items. Returns (added descriptions, ignored non-sellable labels)."""
        added, ignored = [], []
        for label, qty in sorted(counts.items()):
            if not self.catalog.sellable(label):
                ignored.append(label)
                continue
            self.items[label] = self.items.get(label, 0) + qty
            added.append(f"{qty} × {self.catalog.name(label)}")
        return added, ignored

    def change(self, label: str, delta: int) -> None:
        self.items[label] = self.items.get(label, 0) + delta
        if self.items[label] <= 0:
            del self.items[label]

    def remove(self, label: str) -> None:
        self.items.pop(label, None)

    def clear(self) -> None:
        self.items.clear()

    def lines(self) -> list[dict]:
        out = []
        for label, qty in self.items.items():
            price = self.catalog.price(label) or 0.0
            out.append({"label": label, "name": self.catalog.name(label), "qty": qty,
                        "unit_price": price, "subtotal": round(price * qty, 2)})
        return out

    def total(self) -> float:
        return round(sum(line["subtotal"] for line in self.lines()), 2)

    def count(self) -> int:
        return sum(self.items.values())


def preview(catalog, counts: dict) -> list[dict]:
    """What would be added if the customer scanned now (sellable items only)."""
    out = []
    for label, qty in sorted(counts.items()):
        price = catalog.price(label)
        if price is not None:
            out.append({"label": label, "name": catalog.name(label), "qty": qty, "unit_price": price,
                        "subtotal": round(price * qty, 2)})
    return out


def format_receipt(sale: dict, store_name: str, money) -> str:
    width = 46
    refund = sale["number"].startswith("R-")
    lines = [store_name.upper().center(width), ("REFUND RECEIPT" if refund else "SELF-CHECKOUT RECEIPT").center(width), "",
             f"{'Refund' if refund else 'Receipt'}  {sale['number']}"]
    if refund:
        lines.append(f"For sale {sale['ref']}")
    lines += [f"Date     {sale['created_at'].replace('T', ' ')}", "-" * width]
    for i in sale["items"]:
        qty = abs(i["qty"])
        lines.append(f"{i['name'][:22]:<22} {qty:>3} x {i['unit_price']:>8.2f}")
        lines.append(f"{'':<22} {money(abs(i['subtotal'])):>23}")
    lines.append("-" * width)
    if refund:
        how = "in cash" if sale["payment"] == "cash" else "to card (sim.)"
        lines += [f"{'REFUNDED ' + how:<26}{money(abs(sale['total'])):>20}",
                  "Returned items are added back to the stock."]
    else:
        lines.append(f"{'TOTAL':<20}{money(sale['total']):>26}")
        payment = "Cash" if sale["payment"] == "cash" else "Card (simulated)"
        lines.append(f"{'Payment':<20}{payment:>26}")
        if sale["payment"] == "cash" and sale.get("cash_given") is not None:
            lines.append(f"{'Cash given':<20}{money(sale['cash_given']):>26}")
            lines.append(f"{'Change':<20}{money(sale['change_due']):>26}")
    lines += ["-" * width, f"Check code  {sale['hash'][:16]}", "",
              ("Refund completed." if refund else "Thank you for shopping with us!").center(width)]
    return "\n".join(lines)
