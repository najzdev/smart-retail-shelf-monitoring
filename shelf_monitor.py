"""Real-time shelf stock monitoring and self-checkout using YOLOv8, with a Tkinter dashboard."""

import argparse
import json
import logging
import shutil
import statistics
import subprocess
import sys
import threading
import time
import tkinter as tk
from collections import deque
from datetime import datetime
from pathlib import Path
from tkinter import messagebox, ttk

import cv2
import numpy as np
from PIL import Image, ImageTk
from ultralytics import YOLO

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
logger = logging.getLogger(__name__)

FRAME_SIZE = (640, 480)
UPDATE_INTERVAL_MS = 30
SCAN_HISTORY = 10  # detections averaged when scanning, so one flickery frame doesn't change the count
RECEIPTS_DIR = Path("receipts")

# Starting prices for the retail-type classes of the stock YOLOv8 (COCO) model.
# Anything set to null in prices.json (people, cars, furniture...) is never added to the cart.
# Prices in Moroccan dirhams (MAD).
DEFAULT_CURRENCY = "MAD"
DEFAULT_COCO_PRICES = {
    "bottle": 6.00, "wine glass": 35.00, "cup": 25.00, "fork": 10.00, "knife": 15.00, "spoon": 8.00,
    "bowl": 30.00, "banana": 2.50, "apple": 3.00, "sandwich": 25.00, "orange": 2.00, "broccoli": 12.00,
    "carrot": 1.00, "hot dog": 20.00, "pizza": 60.00, "donut": 10.00, "cake": 120.00, "book": 90.00,
    "clock": 150.00, "vase": 120.00, "scissors": 35.00, "teddy bear": 150.00, "toothbrush": 20.00,
    "cell phone": 1999.00, "remote": 80.00, "mouse": 120.00, "keyboard": 250.00, "backpack": 300.00,
    "umbrella": 90.00, "handbag": 350.00, "tie": 120.00, "sports ball": 100.00, "frisbee": 60.00,
    "hair drier": 250.00,
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source",
        "--video",
        dest="source",
        default="0",
        help="Camera index (e.g. 0 for a laptop/USB webcam), 'picam' for the Raspberry Pi ribbon "
        "camera module, or path to a video file (default: %(default)s)",
    )
    parser.add_argument(
        "--model", default="yolov8n.pt", help="Path to the YOLOv8 model weights (default: %(default)s)"
    )
    parser.add_argument(
        "--threshold",
        type=int,
        default=3,
        help="Item count at or below which stock is flagged as low (default: %(default)s)",
    )
    parser.add_argument(
        "--imgsz",
        type=int,
        default=640,
        help="YOLO inference size; use 320 on a Raspberry Pi for more speed (default: %(default)s)",
    )
    parser.add_argument(
        "--skip",
        type=int,
        default=1,
        help="Run detection every N frames (e.g. 3 on a Raspberry Pi); others reuse the last result (default: %(default)s)",
    )
    parser.add_argument(
        "--prices",
        default="prices.json",
        help="Price list for self-checkout; created with defaults if missing (default: %(default)s)",
    )
    return parser.parse_args()


def load_prices(path: Path, class_names: dict) -> tuple[str, dict]:
    """Load (currency, {label: price or None}); write a starter file for the model's classes if needed."""
    if not path.exists():
        is_coco = "person" in class_names.values() and "bottle" in class_names.values()
        items = {
            name: (DEFAULT_COCO_PRICES.get(name) if is_coco else 1.00)
            for name in class_names.values()
        }
        path.write_text(json.dumps({"currency": DEFAULT_CURRENCY, "items": items}, indent=2))
        logger.info("Created price list %s - edit it to set your own prices", path)

    data = json.loads(path.read_text())
    return data.get("currency", DEFAULT_CURRENCY).strip(), data.get("items", {})


class PiCameraReader:
    """Raspberry Pi ribbon (CSI) camera, read through the system's rpicam-vid tool.

    Works the same on Pi 4 and Pi 5 and needs no Python camera bindings. A background thread
    always keeps the newest frame, so slow detection never builds up a delay.
    Offers the same read()/isOpened()/release() interface as cv2.VideoCapture.
    """

    def __init__(self, size: tuple[int, int], fps: int = 15):
        exe = shutil.which("rpicam-vid") or shutil.which("libcamera-vid")
        if not exe:
            raise RuntimeError("rpicam-vid not found - install it with: sudo apt install rpicam-apps")
        self.width, self.height = size
        self.frame_bytes = self.width * self.height * 3 // 2  # YUV420 (I420)
        self.frame = None
        self.lock = threading.Lock()
        self.errors: deque[str] = deque(maxlen=15)

        cmd = [
            exe, "-t", "0", "--nopreview", "--codec", "yuv420",
            "--width", str(self.width), "--height", str(self.height),
            "--framerate", str(fps), "-o", "-",
        ]
        logger.info("Starting Pi camera: %s", " ".join(cmd))
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
        threading.Thread(target=self._read_frames, daemon=True).start()
        threading.Thread(target=self._read_errors, daemon=True).start()

    def _read_errors(self) -> None:
        for line in self.proc.stderr:
            self.errors.append(line.decode(errors="replace").rstrip())

    def _read_frames(self) -> None:
        while True:
            buf = bytearray()
            while len(buf) < self.frame_bytes:
                chunk = self.proc.stdout.read(self.frame_bytes - len(buf))
                if not chunk:
                    return  # camera process ended
                buf += chunk
            yuv = np.frombuffer(bytes(buf), np.uint8).reshape(self.height * 3 // 2, self.width)
            bgr = cv2.cvtColor(yuv, cv2.COLOR_YUV2BGR_I420)
            with self.lock:
                self.frame = bgr

    def isOpened(self) -> bool:
        deadline = time.time() + 10  # the camera takes a few seconds to start
        while time.time() < deadline:
            if self.frame is not None:
                return True
            if self.proc.poll() is not None:
                break
            time.sleep(0.1)
        logger.error("Pi camera did not start. rpicam-vid said:\n%s", "\n".join(self.errors) or "(nothing)")
        return False

    def read(self):
        if self.proc.poll() is not None:
            return False, None
        with self.lock:
            return (self.frame is not None), (None if self.frame is None else self.frame.copy())

    def release(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()


class ShelfMonitorApp:
    """Tkinter dashboard: live YOLOv8 detections, a stock report and a self-checkout cart."""

    def __init__(
        self,
        source: str,
        model_path: str,
        low_stock_threshold: int,
        imgsz: int = 640,
        skip: int = 1,
        prices_path: str = "prices.json",
    ):
        self.low_stock_threshold = low_stock_threshold
        self.paused = False
        self.is_camera = source.isdigit() or source == "picam"
        self.imgsz = imgsz
        self.skip = max(1, skip)
        self.frame_index = 0
        self.last_results = None
        self.recent_counts: deque[dict] = deque(maxlen=SCAN_HISTORY)
        self.cart: dict[str, int] = {}

        logger.info("Loading YOLOv8 model from %s", model_path)
        self.model = YOLO(model_path)
        self.currency, self.prices = load_prices(Path(prices_path), self.model.names)

        if source == "picam":
            self.cap = PiCameraReader(FRAME_SIZE)
        elif self.is_camera:
            logger.info("Opening camera %s", source)
            if sys.platform.startswith("linux"):
                # V4L2 is the native Linux backend (USB webcams on Raspberry Pi included).
                self.cap = cv2.VideoCapture(int(source), cv2.CAP_V4L2)
                # MJPG keeps USB bandwidth/CPU low; 640x480 is what the model needs anyway.
                self.cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
                self.cap.set(cv2.CAP_PROP_FRAME_WIDTH, FRAME_SIZE[0])
                self.cap.set(cv2.CAP_PROP_FRAME_HEIGHT, FRAME_SIZE[1])
                self.cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)  # always show the newest frame
            else:
                self.cap = cv2.VideoCapture(int(source))
        else:
            logger.info("Opening video file %s", source)
            self.cap = cv2.VideoCapture(source)
        if not self.cap.isOpened():
            raise FileNotFoundError(f"Could not open video source: {source}")

        self._build_ui()

    # ------------------------------------------------------------------ UI

    def _build_ui(self) -> None:
        self.root = tk.Tk()
        self.root.title("Smart Retail IISE 2026")
        self.root.geometry("1400x850")
        try:
            self.root.attributes("-zoomed", True)  # start maximized (Linux)
        except tk.TclError:
            self.root.state("zoomed")  # Windows
        self.root.protocol("WM_DELETE_WINDOW", self.quit_app)

        sidebar = tk.Frame(self.root, width=380)
        sidebar.pack(side="right", fill="y", padx=6, pady=6)

        # Fixed-size container that fills the remaining space; the video is scaled to fit it.
        self.video_area = tk.Frame(self.root, bg="black")
        self.video_area.pack(side="left", fill="both", expand=True)
        self.video_area.pack_propagate(False)
        self.video_label = tk.Label(self.video_area, bg="black")
        self.video_label.pack(fill="both", expand=True)

        bottom = tk.Frame(sidebar)
        bottom.pack(side="bottom", fill="x", pady=5)
        self.pause_btn = tk.Button(bottom, text="Pause", command=self.toggle_pause)
        self.pause_btn.pack(side="left", expand=True, fill="x", padx=2)
        tk.Button(bottom, text="Quit", command=self.quit_app).pack(side="left", expand=True, fill="x", padx=2)

        tabs = ttk.Notebook(sidebar)
        tabs.pack(side="top", fill="both", expand=True)

        stock_tab = tk.Frame(tabs)
        checkout_tab = tk.Frame(tabs)
        tabs.add(stock_tab, text="  Stock Report  ")
        tabs.add(checkout_tab, text="  Self-Checkout  ")

        # --- Stock report tab
        tk.Label(stock_tab, text="Report", font=("Arial", 16, "bold")).pack(pady=10)
        self.product_text = tk.Text(stock_tab, width=40, height=30, font=("Arial", 12))
        self.product_text.pack(fill="both", expand=True)

        # --- Self-checkout tab
        tk.Label(checkout_tab, text="Self-Checkout", font=("Arial", 16, "bold")).pack(pady=(10, 2))
        tk.Label(
            checkout_tab,
            text="Place your items in front of the camera\nand press Scan Items (or Space).",
            font=("Arial", 10),
            fg="gray30",
        ).pack(pady=(0, 6))

        self.scan_btn = tk.Button(
            checkout_tab, text="Scan Items", font=("Arial", 14, "bold"),
            bg="#1f6feb", fg="white", activebackground="#1158c7", command=self.scan_items,
        )
        self.scan_btn.pack(fill="x", padx=8, pady=4)

        self.scan_status = tk.Label(checkout_tab, text="", font=("Arial", 10), fg="gray30")
        self.scan_status.pack()

        # Pack the footer (pay button, total, +/- row) from the bottom first, so it stays visible
        # on small screens; the cart list then takes whatever height is left.
        tk.Button(
            checkout_tab, text="Pay & Print Receipt", font=("Arial", 14, "bold"),
            bg="#2da44e", fg="white", activebackground="#218838", command=self.checkout,
        ).pack(side="bottom", fill="x", padx=8, pady=(0, 8))

        self.total_label = tk.Label(checkout_tab, text="", font=("Arial", 20, "bold"))
        self.total_label.pack(side="bottom", pady=8)

        edit_row = tk.Frame(checkout_tab)
        edit_row.pack(side="bottom", fill="x", padx=8)
        tk.Button(edit_row, text="+1", width=4, command=lambda: self.change_selected(+1)).pack(side="left", padx=2)
        tk.Button(edit_row, text="-1", width=4, command=lambda: self.change_selected(-1)).pack(side="left", padx=2)
        tk.Button(edit_row, text="Clear Cart", command=self.clear_cart).pack(side="right", padx=2)

        columns = ("item", "qty", "price", "subtotal")
        self.cart_view = ttk.Treeview(checkout_tab, columns=columns, show="headings", height=12)
        for col, title, width, anchor in (
            ("item", "Item", 130, "w"),
            ("qty", "Qty", 45, "center"),
            ("price", "Price", 75, "e"),
            ("subtotal", "Subtotal", 85, "e"),
        ):
            self.cart_view.heading(col, text=title)
            self.cart_view.column(col, width=width, anchor=anchor)
        self.cart_view.pack(fill="both", expand=True, padx=8, pady=4)

        self.root.bind("<space>", lambda _e: self.scan_items())
        self._refresh_cart()

    def toggle_pause(self) -> None:
        self.paused = not self.paused
        self.pause_btn.config(text="Play" if self.paused else "Pause")

    def quit_app(self) -> None:
        self.cap.release()
        self.root.destroy()

    # ------------------------------------------------------------ stock

    def _count_products(self, results) -> dict:
        counts: dict[str, int] = {}
        for cls in results[0].boxes.cls:
            label = self.model.names[int(cls)]
            counts[label] = counts.get(label, 0) + 1
        return counts

    def _render_stock_report(self, product_counts: dict) -> None:
        self.product_text.delete("1.0", tk.END)
        for product, count in product_counts.items():
            # red = out of stock, orange = low stock, green = OK
            color = "red" if count == 0 else "dark orange" if count <= self.low_stock_threshold else "green4"
            # The tag is attached while inserting, so the color always covers the line.
            self.product_text.tag_config(color, foreground=color)
            self.product_text.insert(tk.END, f"{product}: {count}\n", (color,))

    # --------------------------------------------------------- checkout

    def _price(self, label: str):
        return self.prices.get(label)

    def _money(self, amount: float) -> str:
        return f"{amount:,.2f} {self.currency}"  # e.g. "12.00 MAD"

    def _stable_counts(self) -> dict:
        """Median count per item over the last few detections, to ignore one-frame glitches."""
        labels = {label for counts in self.recent_counts for label in counts}
        stable = {}
        for label in labels:
            n = round(statistics.median(c.get(label, 0) for c in self.recent_counts))
            if n > 0:
                stable[label] = n
        return stable

    def scan_items(self) -> None:
        if not self.recent_counts:
            self.scan_status.config(text="Camera not ready yet - try again.", fg="orange")
            return

        added, not_for_sale = [], []
        for label, qty in sorted(self._stable_counts().items()):
            if self._price(label) is None:
                not_for_sale.append(label)
                continue
            self.cart[label] = self.cart.get(label, 0) + qty
            added.append(f"{qty} x {label}")

        if added:
            self.scan_status.config(text="Added: " + ", ".join(added), fg="green")
        else:
            self.scan_status.config(text="No sellable items detected.", fg="red")
        if not_for_sale:
            logger.info("Ignored (no price set): %s", ", ".join(not_for_sale))
        self._refresh_cart()

    def change_selected(self, delta: int) -> None:
        selected = self.cart_view.selection()
        if not selected:
            self.scan_status.config(text="Select an item in the cart first.", fg="orange")
            return
        label = selected[0]
        self.cart[label] = self.cart.get(label, 0) + delta
        if self.cart[label] <= 0:
            del self.cart[label]
        self._refresh_cart(select=label)

    def clear_cart(self) -> None:
        if self.cart and messagebox.askyesno("Clear cart", "Remove all items from the cart?"):
            self.cart.clear()
            self.scan_status.config(text="")
            self._refresh_cart()

    def _cart_total(self) -> float:
        return sum(self._price(label) * qty for label, qty in self.cart.items())

    def _refresh_cart(self, select: str | None = None) -> None:
        self.cart_view.delete(*self.cart_view.get_children())
        for label, qty in sorted(self.cart.items()):
            price = self._price(label)
            self.cart_view.insert(
                "", tk.END, iid=label,
                values=(label, qty, self._money(price), self._money(price * qty)),
            )
        if select and self.cart_view.exists(select):
            self.cart_view.selection_set(select)
        items = sum(self.cart.values())
        self.total_label.config(text=f"Total: {self._money(self._cart_total())}  ({items} items)")

    def checkout(self) -> None:
        if not self.cart:
            messagebox.showinfo("Self-Checkout", "Your cart is empty. Scan some items first.")
            return

        now = datetime.now()
        lines = ["SMART RETAIL - RECEIPT", now.strftime("%Y-%m-%d %H:%M:%S"), "-" * 50]
        for label, qty in sorted(self.cart.items()):
            price = self._price(label)
            lines.append(f"{label[:16]:<16} {qty:>3} x {self._money(price):>12} {self._money(price * qty):>13}")
        lines += ["-" * 50, f"{'TOTAL':<34}{self._money(self._cart_total()):>16}", "", "Thank you for shopping!"]
        receipt = "\n".join(lines)

        if not messagebox.askyesno("Confirm payment", receipt + "\n\nConfirm payment?"):
            return

        RECEIPTS_DIR.mkdir(exist_ok=True)
        receipt_path = RECEIPTS_DIR / f"receipt_{now:%Y%m%d_%H%M%S}.txt"
        receipt_path.write_text(receipt + "\n")
        logger.info("Saved receipt to %s", receipt_path)

        self.cart.clear()
        self._refresh_cart()
        self.scan_status.config(text=f"Paid. Receipt saved: {receipt_path}", fg="green")

    # ------------------------------------------------------------ video

    def _render_frame(self, frame) -> None:
        area_w, area_h = self.video_area.winfo_width(), self.video_area.winfo_height()
        if area_w > 1 and area_h > 1:
            h, w = frame.shape[:2]
            scale = min(area_w / w, area_h / h)
            frame = cv2.resize(frame, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_LINEAR)
        frame_rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        imgtk = ImageTk.PhotoImage(image=Image.fromarray(frame_rgb))
        self.video_label.imgtk = imgtk  # keep a reference so it isn't garbage-collected
        self.video_label.configure(image=imgtk)

    def update_frame(self) -> None:
        if not self.paused:
            ret, frame = self.cap.read()
            if ret:
                frame = cv2.resize(frame, FRAME_SIZE)
                if self.last_results is None or self.frame_index % self.skip == 0:
                    self.last_results = self.model(frame, imgsz=self.imgsz, verbose=False)
                    counts = self._count_products(self.last_results)
                    self.recent_counts.append(counts)
                    self._render_stock_report(counts)
                self.frame_index += 1
                # Draw the latest detections on the current frame (fresh image, cached boxes).
                self._render_frame(self.last_results[0].plot(img=frame))
            elif not self.is_camera:
                self.cap.set(cv2.CAP_PROP_POS_FRAMES, 0)  # loop video file

        self.video_label.after(UPDATE_INTERVAL_MS, self.update_frame)

    def run(self) -> None:
        self.update_frame()
        self.root.mainloop()


def main() -> int:
    args = parse_args()

    if not args.source.isdigit() and args.source != "picam" and not Path(args.source).exists():
        logger.error("Video file not found: %s", args.source)
        return 1

    try:
        app = ShelfMonitorApp(args.source, args.model, args.threshold, args.imgsz, args.skip, args.prices)
    except Exception:
        logger.exception("Failed to start the shelf monitor")
        return 1

    app.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
