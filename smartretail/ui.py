"""Desktop app (Tkinter): live view, stock report, self-checkout, sales history and project info."""

import logging
import time
import tkinter as tk
import tkinter.font as tkfont
from datetime import datetime
from pathlib import Path
from tkinter import ttk

import cv2
from PIL import Image, ImageTk

from . import PROJECT, __version__
from .camera import FRAME_SIZE
from .checkout import Cart, format_receipt, preview

logger = logging.getLogger(__name__)

C = dict(bg="#F4F3F0", card="#FFFFFF", ink="#12161C", muted="#4A5058", line="#E2E0DB", blue="#015FD8",
         blue_d="#0149A8", green="#2DA44E", green_d="#238A3F", amber="#C9831F", red="#D64545", red_d="#B53636",
         dark="#12161C", dark2="#1F2630", light="#B4BAC2", lblue="#5AA2FF", ghost="#ECEAE5")
UPDATE_MS = 30
TABLE_REFRESH_S = 0.5
STATUS_ORDER = {"out": 0, "low": 1, "ok": 2, "other": 3}
STATUS_TEXT = {"out": "Out of stock", "low": "Low stock", "ok": "OK", "other": "Not for sale"}


class App:
    def __init__(self, ctx):
        self.ctx = ctx
        self.cart = Cart(ctx.catalog)
        self.paused = False
        self.seen_sellable: set[str] = set()
        self.prev_status: dict[str, str] = {}
        self.last_table_refresh = 0.0
        self.last_snapshot = time.time()
        self.last_hist_refresh = 0.0
        self.stable: dict[str, int] = {}
        self._build()

    # ================================================================== layout
    def _build(self):
        self.root = tk.Tk()
        self.root.title(f"{PROJECT['name']} · {PROJECT['event']}")
        self.root.geometry("1400x860")
        self.root.configure(bg=C["bg"])
        try:
            self.root.attributes("-zoomed", True)
        except tk.TclError:
            self.root.state("zoomed")
        self.root.protocol("WM_DELETE_WINDOW", self.quit)

        # Scale pixel sizes with the screen density (1.0 on a normal 96 DPI monitor, 2.0 on a HiDPI laptop)
        self.s = max(1.0, float(self.root.tk.call("tk", "scaling")) / (96 / 72))
        self.px = lambda v: int(round(v * self.s))
        family = tkfont.nametofont("TkDefaultFont").actual()["family"]
        self.F = lambda size, bold=False: (family, size, "bold" if bold else "normal")
        mono = "DejaVu Sans Mono" if "DejaVu Sans Mono" in tkfont.families() else "Courier"
        self.MONO = (mono, 11)
        self.em = tkfont.Font(font=self.F(11)).measure("0")  # width of one digit: layout unit that follows the real font size
        self._style()

        # ---- header
        head = tk.Frame(self.root, bg=C["dark"], height=self.px(64))
        head.pack(side="top", fill="x")
        head.pack_propagate(False)
        tk.Label(head, text="Smart Retail", fg="white", bg=C["dark"], font=self.F(18, True)).pack(side="left", padx=(20, 6))
        tk.Label(head, text="Shelf Monitoring", fg=C["lblue"], bg=C["dark"], font=self.F(18, True)).pack(side="left")
        self.clock = tk.Label(head, fg=C["light"], bg=C["dark"], font=self.F(11))
        self.clock.pack(side="right", padx=(8, 16))
        self._button(head, "Quit", self.quit, "dark", 10, 4).pack(side="right", padx=(4, 0))
        self.pause_btn = self._button(head, "Pause", self.toggle_pause, "dark", 10, 4)
        self.pause_btn.pack(side="right", padx=(12, 0))
        self.st_portal = self._chip(head, "Portal off")
        self.st_speed = self._chip(head, "Detection –")
        self.st_source = self._chip(head, self.ctx.source_desc)

        # ---- body: sidebar (right) + video (left)
        body = tk.Frame(self.root, bg=C["bg"])
        body.pack(fill="both", expand=True)
        side = tk.Frame(body, bg=C["bg"], width=min(self.em * 52, int(self.root.winfo_screenwidth() * 0.45)))
        side.pack(side="right", fill="y", padx=(0, 14), pady=12)
        side.pack_propagate(False)
        self.video_area = tk.Frame(body, bg="black")
        self.video_area.pack(side="left", fill="both", expand=True, padx=14, pady=12)
        self.video_area.pack_propagate(False)
        self.video_label = tk.Label(self.video_area, bg="black")
        self.video_label.pack(fill="both", expand=True)

        self.tabs = ttk.Notebook(side)
        self.tabs.pack(fill="both", expand=True)
        self.t_stock, self.t_check, self.t_hist, self.t_about = (tk.Frame(self.tabs, bg=C["bg"]) for _ in range(4))
        for frame, name in ((self.t_stock, "Stock"), (self.t_check, "Checkout"), (self.t_hist, "History"), (self.t_about, "About")):
            self.tabs.add(frame, text=name)
        self._build_stock()
        self._build_checkout()
        self._build_history()
        self._build_about()
        self.tabs.bind("<<NotebookTabChanged>>", lambda e: self.refresh_history() if self.tabs.index("current") == 2 else None)
        self.root.bind("<space>", self._on_space)

    def _style(self):
        st = ttk.Style(self.root)
        st.theme_use("clam")
        st.configure("TNotebook", background=C["bg"], borderwidth=0, tabmargins=(0, 0, 0, 8))
        st.configure("TNotebook.Tab", background=C["ghost"], foreground=C["muted"], padding=(self.em, self.em // 2),
                     font=self.F(11, True), borderwidth=0)
        st.map("TNotebook.Tab", background=[("selected", C["card"])], foreground=[("selected", C["blue"])])
        st.configure("Treeview", background=C["card"], fieldbackground=C["card"], foreground=C["ink"],
                     rowheight=tkfont.Font(font=self.F(11)).metrics("linespace") + self.em // 2 + 2, font=self.F(11), borderwidth=0)
        st.configure("Treeview.Heading", background=C["card"], foreground=C["muted"], font=self.F(9, True),
                     borderwidth=0, relief="flat", padding=(4, 3))
        st.map("Treeview", background=[("selected", "#DCE8FA")], foreground=[("selected", C["ink"])])
        st.layout("Treeview", [("Treeview.treearea", {"sticky": "nswe"})])

    def _chip(self, parent, text):
        lbl = tk.Label(parent, text=text, fg="white", bg=C["dark2"], font=self.F(11), padx=12, pady=5)
        lbl.pack(side="right", padx=4)
        return lbl

    def _button(self, parent, text, cmd, kind="blue", size=12, pady=8):
        colors = {"blue": (C["blue"], C["blue_d"], "white"), "green": (C["green"], C["green_d"], "white"),
                  "red": (C["red"], C["red_d"], "white"), "ghost": (C["ghost"], C["line"], C["ink"]),
                  "dark": (C["dark2"], "#2B3440", "white")}[kind]
        return tk.Button(parent, text=text, command=cmd, bg=colors[0], activebackground=colors[1], fg=colors[2],
                         activeforeground=colors[2], font=self.F(size, True), relief="flat", bd=0, pady=pady,
                         cursor="hand2", highlightthickness=0)

    def _card(self, parent, **pack):
        f = tk.Frame(parent, bg=C["card"], highlightthickness=1, highlightbackground=C["line"], padx=self.em, pady=self.em * 3 // 4)
        f.pack(**({"fill": "x", "pady": (0, 8)} | pack))
        return f

    def _kpis(self, parent, specs):
        row = tk.Frame(parent, bg=C["bg"])
        row.pack(fill="x", pady=(0, 10))
        out = []
        for i, (label, color) in enumerate(specs):
            f = tk.Frame(row, bg=C["card"], highlightthickness=1, highlightbackground=C["line"], padx=12, pady=8)
            f.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 5, 0 if i == len(specs) - 1 else 5))
            row.columnconfigure(i, weight=1, uniform="k")
            n = tk.Label(f, text="0", fg=color, bg=C["card"], font=self.F(17, True), anchor="w")
            n.pack(fill="x")
            tk.Label(f, text=label, fg=C["muted"], bg=C["card"], font=self.F(10), anchor="w").pack(fill="x")
            out.append(n)
        return out

    def _table(self, parent, cols, height):
        tv = ttk.Treeview(parent, columns=[c[0] for c in cols], show="headings", height=height, selectmode="browse")
        for key, title, width, anchor in cols:
            tv.heading(key, text=title, anchor=anchor)
            tv.column(key, width=width * self.em, minwidth=width * self.em, anchor=anchor, stretch=key == cols[0][0])
        for tag, color in (("ok", C["green"]), ("low", C["amber"]), ("out", C["red"]), ("other", C["muted"])):
            tv.tag_configure(tag, foreground=color)
        return tv

    # ---------------------------------------------------------------- stock tab
    def _build_stock(self):
        p = self.t_stock
        self.k_view, self.k_low, self.k_out = self._kpis(p, [("Products in view", C["ink"]), ("Low stock", C["amber"]),
                                                             ("Out of stock", C["red"])])
        card = self._card(p, expand=True, fill="both")
        tk.Label(card, text="Shelf now", fg=C["ink"], bg=C["card"], font=self.F(14, True), anchor="w").pack(fill="x", pady=(0, 6))
        self.stock_view = self._table(card, [("name", "Product", 16, "w"), ("count", "Seen", 5, "center"),
                                             ("exp", "Expected", 8, "center"), ("status", "Status", 11, "w")], 8)
        self.stock_view.pack(fill="both", expand=True)
        tk.Label(card, text=(f"Seen: counted by the camera. Expected: stock set by the admin, minus sales, plus returns. "
                             f"Low stock: {self.ctx.args.threshold} or fewer."), fg=C["muted"], bg=C["card"], font=self.F(10),
                 wraplength=self.em * 48, justify="left", anchor="w").pack(fill="x", pady=(8, 0))

    # ---------------------------------------------------------------- checkout tab
    def _build_checkout(self):
        p = self.t_check
        # in view now
        card = self._card(p)
        top = tk.Frame(card, bg=C["card"])
        top.pack(fill="x")
        tk.Label(top, text="In view now", fg=C["ink"], bg=C["card"], font=self.F(14, True)).pack(side="left")
        self.preview_total = tk.Label(top, text="", fg=C["muted"], bg=C["card"], font=self.F(12, True))
        self.preview_total.pack(side="right")
        self.preview_view = self._table(card, [("name", "Item", 18, "w"), ("qty", "Qty", 5, "center"),
                                               ("sub", "Price", 13, "e")], 3)
        self.preview_view.pack(fill="x", pady=(4, 6))
        self._button(card, "Add to cart   ·   Space", self.scan, "blue", 14, 8).pack(fill="x")
        self.check_status = tk.Label(p, text="Show your items to the camera, then press Add to cart.", fg=C["muted"],
                                     bg=C["bg"], font=self.F(10), anchor="w", wraplength=self.em * 50, justify="left")
        self.check_status.pack(fill="x", pady=(0, 6))

        # footer packed first so it always stays visible
        foot = tk.Frame(p, bg=C["bg"])
        foot.pack(side="bottom", fill="x")
        pay = tk.Frame(foot, bg=C["bg"])
        pay.pack(side="bottom", fill="x")
        self._button(pay, "Pay cash", self.pay_cash, "green", 14, 8).pack(side="left", expand=True, fill="x", padx=(0, 4))
        self._button(pay, "Pay by card", self.pay_card, "blue", 14, 8).pack(side="left", expand=True, fill="x", padx=(4, 0))
        tot = tk.Frame(foot, bg=C["bg"])
        tot.pack(side="bottom", fill="x", pady=(2, 6))
        tk.Label(tot, text="Total", fg=C["muted"], bg=C["bg"], font=self.F(14, True)).pack(side="left")
        self.total_label = tk.Label(tot, text="", fg=C["ink"], bg=C["bg"], font=self.F(21, True))
        self.total_label.pack(side="right")

        # cart
        card = self._card(p, expand=True, fill="both")
        head = tk.Frame(card, bg=C["card"])
        head.pack(fill="x")
        tk.Label(head, text="Your cart", fg=C["ink"], bg=C["card"], font=self.F(14, True)).pack(side="left")
        self.cart_count = tk.Label(head, text="", fg=C["muted"], bg=C["card"], font=self.F(11))
        self.cart_count.pack(side="right")
        self.cart_view = self._table(card, [("name", "Item", 14, "w"), ("qty", "Qty", 5, "center"),
                                            ("unit", "Unit", 7, "e"), ("sub", "Subtotal", 12, "e")], 3)
        self.cart_view.pack(fill="both", expand=True, pady=(4, 6))
        row = tk.Frame(card, bg=C["card"])
        row.pack(fill="x")
        self._button(row, "+1", lambda: self.change_selected(+1), "ghost", 11, 4).pack(side="left", padx=(0, 4))
        self._button(row, "−1", lambda: self.change_selected(-1), "ghost", 11, 4).pack(side="left", padx=4)
        self._button(row, "Remove", self.remove_selected, "ghost", 11, 4).pack(side="left", padx=4)
        self._button(row, "Clear cart", self.clear_cart, "ghost", 11, 4).pack(side="right")
        self.refresh_cart()

    # ---------------------------------------------------------------- history tab
    def _build_history(self):
        p = self.t_hist
        self.k_sales, self.k_rev, self.k_items = self._kpis(p, [("Sales today", C["ink"]), ("Revenue today", C["green"]),
                                                                ("Items sold", C["ink"])])
        card = self._card(p, expand=True, fill="both")
        tk.Label(card, text="Recent sales", fg=C["ink"], bg=C["card"], font=self.F(14, True), anchor="w").pack(fill="x")
        tk.Label(card, text="Double-click to see a receipt. Select a sale and press Return items for a refund.",
                 fg=C["muted"], bg=C["card"], font=self.F(10), anchor="w", wraplength=self.em * 48,
                 justify="left").pack(fill="x", pady=(0, 6))
        self.hist_view = self._table(card, [("num", "Receipt", 9, "w"), ("time", "Time", 11, "w"),
                                            ("items", "Items", 5, "center"), ("pay", "Paid by", 7, "w"),
                                            ("total", "Total", 11, "e")], 8)
        self.hist_view.pack(fill="both", expand=True)
        self.hist_view.tag_configure("refund", foreground=C["red"])
        self.hist_view.bind("<Double-1>", self.show_selected_receipt)
        self._button(p, "Return items  ·  refund the customer", self.refund_selected, "red", 12, 6).pack(fill="x", pady=(0, 6))
        row = tk.Frame(p, bg=C["bg"])
        row.pack(fill="x")
        self._button(row, "Refresh", self.refresh_history, "ghost", 11, 4).pack(side="left", padx=(0, 4))
        self._button(row, "Export CSV", self.export_csv, "ghost", 11, 4).pack(side="left", padx=4)
        self._button(row, "Verify receipts", self.verify_receipts, "ghost", 11, 4).pack(side="left", padx=4)
        self.hist_status = tk.Label(p, text="", fg=C["muted"], bg=C["bg"], font=self.F(10), anchor="w",
                                    wraplength=self.em * 50, justify="left")
        self.hist_status.pack(fill="x", pady=(8, 0))
        self.refresh_history()

    # ---------------------------------------------------------------- about tab
    def _build_about(self):
        p = self.t_about
        card = self._card(p)
        tk.Label(card, text=PROJECT["name"], fg=C["ink"], bg=C["card"], font=self.F(15, True), anchor="w", wraplength=self.em * 48, justify="left").pack(fill="x")
        tk.Label(card, text=f"{PROJECT['course']} · {PROJECT['event']}", fg=C["blue"], bg=C["card"],
                 font=self.F(12, True), anchor="w").pack(fill="x")
        tk.Label(card, text=PROJECT["school"], fg=C["muted"], bg=C["card"], font=self.F(10), anchor="w", wraplength=self.em * 48, justify="left").pack(fill="x")
        two = tk.Frame(p, bg=C["bg"])
        two.pack(fill="x")
        for col, (title, people) in enumerate((("Supervisors", PROJECT["supervisors"]), ("Team", PROJECT["team"]))):
            f = tk.Frame(two, bg=C["card"], highlightthickness=1, highlightbackground=C["line"], padx=14, pady=12)
            f.grid(row=0, column=col, sticky="nsew", padx=(0, 5) if col == 0 else (5, 0))
            two.columnconfigure(col, weight=1, uniform="a")
            tk.Label(f, text=title, fg=C["muted"], bg=C["card"], font=self.F(10, True), anchor="w").pack(fill="x", pady=(0, 4))
            for name in people:
                tk.Label(f, text=name, fg=C["ink"], bg=C["card"], font=self.F(11), anchor="w", wraplength=self.em * 22, justify="left").pack(fill="x")
        card = self._card(p, pady=(10, 10))
        tk.Label(card, text="Admin portal", fg=C["ink"], bg=C["card"], font=self.F(14, True), anchor="w").pack(fill="x")
        if self.ctx.portal_urls:
            tk.Label(card, text="Open on a phone or computer on the same Wi-Fi and sign in with the admin password:",
                     fg=C["muted"], bg=C["card"], font=self.F(10), anchor="w", wraplength=self.em * 48, justify="left").pack(fill="x", pady=(2, 6))
            for url in self.ctx.portal_urls:
                e = tk.Entry(card, font=self.F(11, True), fg=C["blue"], bg=C["card"], relief="flat",
                             readonlybackground=C["card"], highlightthickness=0)
                e.insert(0, url)
                e.configure(state="readonly")
                e.pack(fill="x")
        else:
            tk.Label(card, text="Disabled (started with --no-portal).", fg=C["muted"], bg=C["card"], font=self.F(11),
                     anchor="w").pack(fill="x")
        card = self._card(p)
        a = self.ctx.args
        for k, v in (("Video source", self.ctx.source_desc), ("Model", f"{a.model}, {a.imgsz} px, every {a.skip} frame(s)"),
                     ("Data folder", str(Path(a.data_dir).resolve())), ("Version", __version__)):
            r = tk.Frame(card, bg=C["card"])
            r.pack(fill="x")
            tk.Label(r, text=k, fg=C["muted"], bg=C["card"], font=self.F(10), width=13, anchor="w").pack(side="left")
            tk.Label(r, text=v, fg=C["ink"], bg=C["card"], font=self.F(10), anchor="w", wraplength=self.em * 34,
                     justify="left").pack(side="left", fill="x")

    # ================================================================== stock logic
    def _stock_rows(self):
        th = self.ctx.args.threshold
        book = self.ctx.store.book_stock()
        rows = []
        for label in self.seen_sellable | set(self.stable) | set(book):
            count = self.stable.get(label, 0)
            if self.ctx.catalog.sellable(label):
                status = "out" if count == 0 else "low" if count <= th else "ok"
            else:
                status = "other"
            expected = book[label]["expected"] if label in book else None
            rows.append({"label": label, "name": self.ctx.catalog.name(label), "count": count, "status": status,
                         "expected": expected, "missing": max(0, expected - count) if expected is not None else 0})
        rows.sort(key=lambda r: (STATUS_ORDER[r["status"]], r["name"]))
        return rows

    def _track_events(self, rows):
        if len(self.ctx.detector.history) < self.ctx.detector.history.maxlen:
            return  # wait for a full window of detections before logging events
        for r in rows:
            if r["status"] == "other":
                continue
            prev = self.prev_status.get(r["label"])
            if prev and prev != r["status"]:
                if r["status"] == "low":
                    self.ctx.store.audit("camera", "low_stock", f"{r['name']}: {r['count']} left")
                elif r["status"] == "out":
                    self.ctx.store.audit("camera", "out_of_stock", r["name"])
                elif prev in ("low", "out"):
                    self.ctx.store.audit("camera", "restocked", f"{r['name']}: {r['count']}")
            self.prev_status[r["label"]] = r["status"]

    def refresh_tables(self):
        rows = self._stock_rows()
        self._track_events(rows)
        self._fill(self.stock_view, [((r["name"], r["count"], "–" if r["expected"] is None else r["expected"],
                                       STATUS_TEXT[r["status"]]), r["status"]) for r in rows])
        self.k_view.config(text=str(sum(1 for r in rows if r["count"] > 0 and r["status"] != "other")))
        self.k_low.config(text=str(sum(1 for r in rows if r["status"] == "low")))
        self.k_out.config(text=str(sum(1 for r in rows if r["status"] == "out")))
        prev = preview(self.ctx.catalog, self.stable)
        self._fill(self.preview_view, [((i["name"], i["qty"], self.ctx.catalog.money(i["subtotal"])), "") for i in prev])
        self.preview_total.config(text=self.ctx.catalog.money(sum(i["subtotal"] for i in prev)) if prev else "Nothing to scan")
        d = self.ctx.detector
        self.ctx.state.update(stock_rows=rows, counts=dict(self.stable), cart=self.cart.lines(), cart_total=self.cart.total(),
                              speed={"video_fps": round(d.video_fps, 1), "detect_fps": round(d.detect_fps, 1),
                                     "infer_ms": round(d.infer_ms, 1), "imgsz": d.imgsz, "skip": d.skip})
        self.st_speed.config(text=f"Detection {d.detect_fps:.1f} fps · {d.infer_ms:.0f} ms")
        self.clock.config(text=datetime.now().strftime("%a %d %b  %H:%M"))

    @staticmethod
    def _fill(tv, rows):
        tv.delete(*tv.get_children())
        for values, tag in rows:
            tv.insert("", "end", values=values, tags=(tag,) if tag else ())

    # ================================================================== checkout logic
    def _on_space(self, event):
        if self.tabs.index("current") == 1 and not isinstance(event.widget, tk.Entry):
            self.scan()

    def say(self, text, color="muted"):
        self.check_status.config(text=text, fg=C[color])

    def scan(self):
        if not self.ctx.detector.history:
            return self.say("The camera is still starting, try again in a second.", "amber")
        added, ignored = self.cart.add_counts(self.stable)
        if added:
            self.say("Added: " + ", ".join(added), "green")
            self.ctx.store.audit("kiosk", "cart_add", ", ".join(added))
        else:
            self.say("No product for sale in view. Hold the items closer to the camera.", "red")
        self.refresh_cart()

    def selected_label(self):
        sel = self.cart_view.selection()
        if not sel:
            self.say("Tap an item in the cart first.", "amber")
            return None
        return sel[0]

    def change_selected(self, delta):
        label = self.selected_label()
        if label is None:
            return
        if delta < 0 and not self.ask_pin(f"Remove one {self.ctx.catalog.name(label)}"):
            return
        self.cart.change(label, delta)
        self.ctx.store.audit("kiosk" if delta > 0 else "staff", "cart_plus" if delta > 0 else "cart_minus", self.ctx.catalog.name(label))
        self.refresh_cart(select=label)

    def remove_selected(self):
        label = self.selected_label()
        if label is None or not self.ask_pin(f"Remove all {self.ctx.catalog.name(label)}"):
            return
        self.cart.remove(label)
        self.ctx.store.audit("staff", "cart_remove", self.ctx.catalog.name(label))
        self.refresh_cart()

    def clear_cart(self):
        if not self.cart.items or not self.ask_pin("Clear the whole cart"):
            return
        self.ctx.store.audit("staff", "cart_clear", f"{self.cart.count()} item(s)")
        self.cart.clear()
        self.say("Cart cleared.")
        self.refresh_cart()

    def refresh_cart(self, select=None):
        self.cart_view.delete(*self.cart_view.get_children())
        for line in self.cart.lines():
            self.cart_view.insert("", "end", iid=line["label"], values=(line["name"], line["qty"],
                                  f"{line['unit_price']:.2f}", self.ctx.catalog.money(line["subtotal"])))
        if select and self.cart_view.exists(select):
            self.cart_view.selection_set(select)
        self.total_label.config(text=self.ctx.catalog.money(self.cart.total()))
        n = self.cart.count()
        self.cart_count.config(text=f"{n} item{'s' if n != 1 else ''}")

    def ask_pin(self, reason) -> bool:
        ok = PinDialog(self, reason).result
        if ok is None:
            return False
        if self.ctx.config.check_pin(ok):
            return True
        self.ctx.store.audit("kiosk", "pin_denied", reason)
        self.say("Wrong staff PIN. Ask a member of staff.", "red")
        return False

    def pay_cash(self):
        if not self._can_pay():
            return
        given = CashDialog(self, self.cart.total()).result
        if given is not None:
            self._finish("cash", given, round(given - self.cart.total(), 2))

    def pay_card(self):
        if not self._can_pay():
            return
        if ConfirmDialog(self, "Card payment (simulated)",
                         f"Charge {self.ctx.catalog.money(self.cart.total())} to the card?\n"
                         "This demo does not connect to a real payment terminal.", "Approve").result:
            self._finish("card", None, None)

    def _can_pay(self):
        if not self.cart.items:
            self.say("Your cart is empty. Add your items first.", "amber")
            return False
        return True

    def _finish(self, payment, given, change):
        sale = self.ctx.store.add_sale(self.cart.lines(), payment, given, change)
        text = format_receipt(sale, self.ctx.config.get("store_name"), self.ctx.catalog.money)
        receipts = Path(self.ctx.args.data_dir) / "receipts"
        receipts.mkdir(parents=True, exist_ok=True)
        (receipts / f"{sale['number']}.txt").write_text(text + "\n")
        self.ctx.store.audit("kiosk", "sale", f"{sale['number']} {self.ctx.catalog.money(sale['total'])} {payment}")
        self.cart.clear()
        self.refresh_cart()
        self.say(f"Paid. Receipt {sale['number']} saved.", "green")
        self.refresh_history()
        ReceiptDialog(self, text, "New customer")

    # ================================================================== history
    def refresh_history(self):
        self.last_hist_refresh = time.time()
        selected = self.hist_view.selection()
        s = self.ctx.store.summary()
        self.k_sales.config(text=str(s["sales"]))
        self.k_rev.config(text=self.ctx.catalog.money(s["revenue"]))
        self.k_items.config(text=str(s["items"]))
        self.hist_view.delete(*self.hist_view.get_children())
        for r in self.ctx.store.sales(limit=200):
            refund = r["number"].startswith("R-")
            pay = ("Refund" if refund else "") + (" cash" if r["payment"] == "cash" else " card") if refund else \
                ("Cash" if r["payment"] == "cash" else "Card")
            self.hist_view.insert("", "end", iid=r["number"], tags=("refund",) if refund else (),
                                  values=(r["number"], r["created_at"][5:16].replace("T", " "), r["items_count"], pay,
                                          self.ctx.catalog.money(r["total"])))
        keep = [i for i in selected if self.hist_view.exists(i)]
        if keep:
            self.hist_view.selection_set(keep)
        if s["refunds"]:
            self.hist_status.config(text=f"Today: {s['refunds']} refund(s), {self.ctx.catalog.money(s['refunded'])} given back. "
                                         "Revenue is shown net of refunds.", fg=C["muted"])

    def refund_selected(self):
        sel = self.hist_view.selection()
        if not sel or not sel[0].startswith("S-"):
            self.hist_status.config(text="Select a sale (S-...) in the list first.", fg=C["amber"])
            return
        number = sel[0]
        lines = [l for l in self.ctx.store.returnable(number) if l["left"] > 0]
        if not lines:
            self.hist_status.config(text=f"Everything on {number} has already been returned.", fg=C["amber"])
            return
        if not self.ask_pin(f"Refund on {number}"):
            self.hist_status.config(text="Refund cancelled: staff PIN needed.", fg=C["red"])
            return
        sale = self.ctx.store.sale(number)
        choice = RefundDialog(self, number, lines, sale["payment"]).result
        if not choice:
            return
        quantities, method = choice
        try:
            refund = self.ctx.store.add_refund(number, quantities, method)
        except ValueError as e:
            self.hist_status.config(text=str(e), fg=C["red"])
            return
        text = format_receipt(refund, self.ctx.config.get("store_name"), self.ctx.catalog.money)
        receipts = Path(self.ctx.args.data_dir) / "receipts"
        receipts.mkdir(parents=True, exist_ok=True)
        (receipts / f"{refund['number']}.txt").write_text(text + "\n")
        self.ctx.store.audit("staff", "refund", f"{refund['number']} for {number}: {self.ctx.catalog.money(-refund['total'])} {method}")
        self.refresh_history()
        self.hist_status.config(text=f"Refund {refund['number']}: give {self.ctx.catalog.money(-refund['total'])} back "
                                     f"{'in cash' if method == 'cash' else 'to the card'}. Items are back in stock.", fg=C["green"])
        ReceiptDialog(self, text, "Done")

    def show_selected_receipt(self, _event=None):
        sel = self.hist_view.selection()
        if sel:
            sale = self.ctx.store.sale(sel[0])
            ReceiptDialog(self, format_receipt(sale, self.ctx.config.get("store_name"), self.ctx.catalog.money), "Close")

    def export_csv(self):
        out = Path(self.ctx.args.data_dir) / "exports"
        out.mkdir(parents=True, exist_ok=True)
        path = out / f"sales_{datetime.now():%Y%m%d_%H%M%S}.csv"
        path.write_text(self.ctx.store.sales_csv())
        self.ctx.store.audit("staff", "export_csv", path.name)
        self.hist_status.config(text=f"Exported to {path.resolve()}", fg=C["green"])

    def verify_receipts(self):
        r = self.ctx.store.verify_chain()
        if r["ok"]:
            self.hist_status.config(text=f"All {r['checked']} receipts are intact (SHA-256 chain verified).", fg=C["green"])
        else:
            self.hist_status.config(text=f"Warning: receipt {r['first_bad']} was changed after it was saved.", fg=C["red"])

    # ================================================================== video loop
    def toggle_pause(self):
        self.paused = not self.paused
        self.pause_btn.config(text="Resume" if self.paused else "Pause")

    def _render(self, frame):
        w, h = self.video_area.winfo_width(), self.video_area.winfo_height()
        if w > 1 and h > 1:
            fh, fw = frame.shape[:2]
            s = min(w / fw, h / fh)
            frame = cv2.resize(frame, (int(fw * s), int(fh * s)), interpolation=cv2.INTER_LINEAR)
        img = ImageTk.PhotoImage(Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)))
        self.video_label.imgtk = img
        self.video_label.configure(image=img)

    def update_frame(self):
        if not self.paused:
            ok, frame = self.ctx.cap.read()
            if ok:
                frame = cv2.resize(frame, FRAME_SIZE)
                annotated = self.ctx.detector.process(frame)
                self.stable = self.ctx.detector.stable_counts()
                self.seen_sellable |= {k for k in self.stable if self.ctx.catalog.sellable(k)}
                self._render(annotated)
                self.ctx.state.maybe_encode(annotated)
                now = time.time()
                if now - self.last_table_refresh > TABLE_REFRESH_S:
                    self.last_table_refresh = now
                    self.refresh_tables()
                if self.tabs.index("current") == 2 and now - self.last_hist_refresh > 5:
                    self.refresh_history()  # picks up refunds or sales made from the web portal
                if now - self.last_snapshot > self.ctx.config.get("snapshot_interval_s", 30):
                    self.last_snapshot = now
                    snap = {k: self.stable.get(k, 0) for k in self.seen_sellable}
                    if snap:
                        self.ctx.store.add_snapshot(snap)
            elif not self.ctx.live:
                self.ctx.cap.set(cv2.CAP_PROP_POS_FRAMES, 0)  # loop video files
        self.root.after(UPDATE_MS, self.update_frame)

    def run(self):
        if self.ctx.portal_urls:
            self.st_portal.config(text=f"Portal  {self.ctx.portal_urls[0]}")
        self.update_frame()
        self.root.mainloop()

    def quit(self):
        self.ctx.cap.release()
        self.root.destroy()


# ====================================================================== dialogs
class Modal(tk.Toplevel):
    def __init__(self, app, title):
        super().__init__(app.root, bg=C["card"], padx=24, pady=20)
        self.app, self.F, self.result = app, app.F, None
        self.title(title)
        self.transient(app.root)
        self.resizable(False, False)
        tk.Label(self, text=title, fg=C["ink"], bg=C["card"], font=self.F(16, True), anchor="w").pack(fill="x", pady=(0, 10))

    def show(self):
        self.update_idletasks()
        r = self.app.root
        x = r.winfo_rootx() + (r.winfo_width() - self.winfo_width()) // 2
        y = r.winfo_rooty() + (r.winfo_height() - self.winfo_height()) // 3
        self.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        self.bind("<Escape>", lambda e: self.destroy())
        self.wait_visibility()
        self.grab_set()
        self.wait_window()


class PinDialog(Modal):
    def __init__(self, app, reason):
        super().__init__(app, "Staff PIN required")
        tk.Label(self, text=reason, fg=C["muted"], bg=C["card"], font=self.F(12), anchor="w").pack(fill="x")
        self.var = tk.StringVar()
        e = tk.Entry(self, textvariable=self.var, show="•", font=self.F(24, True), justify="center", width=10,
                     relief="flat", bg=C["bg"], highlightthickness=0)
        e.pack(fill="x", pady=12, ipady=6)
        e.focus_set()
        pad = tk.Frame(self, bg=C["card"])
        pad.pack()
        keys = ["1", "2", "3", "4", "5", "6", "7", "8", "9", "⌫", "0", "OK"]
        for i, k in enumerate(keys):
            kind = "blue" if k == "OK" else "ghost"
            b = app._button(pad, k, lambda k=k: self.press(k), kind, 16, 10)
            b.config(width=4)
            b.grid(row=i // 3, column=i % 3, padx=4, pady=4, sticky="nsew")
        self.bind("<Return>", lambda e: self.press("OK"))
        app._button(self, "Cancel", self.destroy, "ghost", 11, 6).pack(fill="x", pady=(10, 0))
        self.show()

    def press(self, k):
        if k == "OK":
            self.result = self.var.get()
            self.destroy()
        elif k == "⌫":
            self.var.set(self.var.get()[:-1])
        elif len(self.var.get()) < 8:
            self.var.set(self.var.get() + k)


class CashDialog(Modal):
    def __init__(self, app, total):
        super().__init__(app, "Pay cash")
        self.total = total
        money = app.ctx.catalog.money
        tk.Label(self, text=f"Amount due   {money(total)}", fg=C["ink"], bg=C["card"], font=self.F(14, True),
                 anchor="w").pack(fill="x")
        tk.Label(self, text="Cash received", fg=C["muted"], bg=C["card"], font=self.F(11), anchor="w").pack(fill="x", pady=(12, 2))
        self.var = tk.StringVar(value=f"{total:.2f}")
        e = tk.Entry(self, textvariable=self.var, font=self.F(22, True), justify="right", relief="flat", bg=C["bg"],
                     highlightthickness=0, width=12)
        e.pack(fill="x", ipady=6)
        e.focus_set()
        e.select_range(0, "end")
        quick = tk.Frame(self, bg=C["card"])
        quick.pack(fill="x", pady=8)
        amounts = [total] + sorted({a for a in (10, 20, 50, 100, 200, 500) if a > total})[:3]
        for a in amounts:
            label = "Exact" if a == total else f"{a:g}"
            app._button(quick, label, lambda a=a: self.var.set(f"{a:.2f}"), "ghost", 12, 6).pack(side="left", expand=True, fill="x", padx=2)
        self.change = tk.Label(self, text="", fg=C["green"], bg=C["card"], font=self.F(16, True), anchor="w")
        self.change.pack(fill="x", pady=(4, 12))
        self.ok = app._button(self, "Confirm payment", self.confirm, "green", 14, 10)
        self.ok.pack(fill="x")
        app._button(self, "Cancel", self.destroy, "ghost", 11, 6).pack(fill="x", pady=(8, 0))
        self.var.trace_add("write", lambda *a: self.update_change())
        self.bind("<Return>", lambda e: self.confirm())
        self.update_change()
        self.show()

    def given(self):
        try:
            return round(float(self.var.get().replace(",", ".")), 2)
        except ValueError:
            return None

    def update_change(self):
        g = self.given()
        money = self.app.ctx.catalog.money
        if g is None or g < self.total:
            self.change.config(text="Not enough cash" if g is not None else "Enter an amount", fg=C["red"])
            self.ok.config(state="disabled")
        else:
            self.change.config(text=f"Change to give   {money(g - self.total)}", fg=C["green"])
            self.ok.config(state="normal")

    def confirm(self):
        g = self.given()
        if g is not None and g >= self.total:
            self.result = g
            self.destroy()


class ConfirmDialog(Modal):
    def __init__(self, app, title, message, ok_text):
        super().__init__(app, title)
        tk.Label(self, text=message, fg=C["muted"], bg=C["card"], font=self.F(12), justify="left",
                 wraplength=app.px(380), anchor="w").pack(fill="x", pady=(0, 14))
        row = tk.Frame(self, bg=C["card"])
        row.pack(fill="x")
        app._button(row, "Cancel", self.destroy, "ghost", 12, 8).pack(side="left", expand=True, fill="x", padx=(0, 4))
        app._button(row, ok_text, self.approve, "blue", 12, 8).pack(side="left", expand=True, fill="x", padx=(4, 0))
        self.bind("<Return>", lambda e: self.approve())
        self.show()

    def approve(self):
        self.result = True
        self.destroy()


class RefundDialog(Modal):
    """Choose how many of each item come back, and how the money is returned."""

    def __init__(self, app, number, lines, payment):
        super().__init__(app, f"Return items from {number}")
        self.lines = lines
        money = app.ctx.catalog.money
        tk.Label(self, text="How many of each item does the customer bring back?", fg=C["muted"], bg=C["card"],
                 font=self.F(11), anchor="w").pack(fill="x", pady=(0, 8))
        grid = tk.Frame(self, bg=C["card"])
        grid.pack(fill="x")
        for col, head in enumerate(("Item", "Bought", "Return", "Unit")):
            tk.Label(grid, text=head, fg=C["muted"], bg=C["card"], font=self.F(9, True)).grid(row=0, column=col, sticky="w", padx=6)
        self.vars = {}
        for r, line in enumerate(lines, start=1):
            v = tk.IntVar(value=0)
            self.vars[line["label"]] = v
            tk.Label(grid, text=line["name"], fg=C["ink"], bg=C["card"], font=self.F(12)).grid(row=r, column=0, sticky="w", padx=6, pady=3)
            tk.Label(grid, text=str(line["sold"] - line["returned"]), fg=C["muted"], bg=C["card"], font=self.F(12)).grid(row=r, column=1, padx=6)
            tk.Spinbox(grid, from_=0, to=line["left"], textvariable=v, width=4, font=self.F(13, True), justify="center",
                       command=self.update_total, state="readonly").grid(row=r, column=2, padx=6)
            tk.Label(grid, text=money(line["unit_price"]), fg=C["muted"], bg=C["card"], font=self.F(11)).grid(row=r, column=3, sticky="e", padx=6)
        self.method = tk.StringVar(value=payment)
        how = tk.Frame(self, bg=C["card"])
        how.pack(fill="x", pady=(12, 4))
        tk.Label(how, text="Give the money back", fg=C["muted"], bg=C["card"], font=self.F(11)).pack(side="left")
        for val, text in (("cash", "in cash"), ("card", "to the card")):
            tk.Radiobutton(how, text=text, value=val, variable=self.method, bg=C["card"], font=self.F(11),
                           activebackground=C["card"], highlightthickness=0).pack(side="left", padx=6)
        self.total = tk.Label(self, text="", fg=C["red"], bg=C["card"], font=self.F(16, True), anchor="w")
        self.total.pack(fill="x", pady=(6, 12))
        self.ok = app._button(self, "Confirm refund", self.confirm, "red", 13, 8)
        self.ok.pack(fill="x")
        app._button(self, "Cancel", self.destroy, "ghost", 11, 6).pack(fill="x", pady=(8, 0))
        self.update_total()
        self.show()

    def amount(self):
        return round(sum(self.vars[l["label"]].get() * l["unit_price"] for l in self.lines), 2)

    def update_total(self):
        a = self.amount()
        self.total.config(text=f"Refund   {self.app.ctx.catalog.money(a)}" if a else "Choose the items to return")
        self.ok.config(state="normal" if a else "disabled")

    def confirm(self):
        q = {label: v.get() for label, v in self.vars.items() if v.get() > 0}
        if q:
            self.result = (q, self.method.get())
            self.destroy()


class ReceiptDialog(Modal):
    def __init__(self, app, text, button):
        super().__init__(app, "Receipt")
        t = tk.Text(self, font=app.MONO, width=48, height=min(30, text.count("\n") + 2), relief="flat",
                    bg=C["bg"], fg=C["ink"], padx=12, pady=10, highlightthickness=0)
        t.insert("1.0", text)
        t.config(state="disabled")
        t.pack()
        app._button(self, button, self.destroy, "blue", 13, 9).pack(fill="x", pady=(12, 0))
        self.bind("<Return>", lambda e: self.destroy())
        self.show()
