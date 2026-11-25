"""Live state shared between the desktop app (main thread) and the web portal (server threads)."""

import threading
import time

import cv2


class LiveState:
    def __init__(self):
        self.lock = threading.Lock()
        self.started_at = time.time()
        self.source = ""
        self.counts: dict[str, int] = {}
        self.stock_rows: list[dict] = []
        self.cart: list[dict] = []
        self.cart_total = 0.0
        self.speed = {"video_fps": 0.0, "detect_fps": 0.0, "infer_ms": 0.0, "imgsz": 0, "skip": 1}
        self._jpeg = b""
        self._jpeg_id = 0
        self._last_encode = 0.0
        self.viewers = 0

    def update(self, **values) -> None:
        with self.lock:
            for k, v in values.items():
                setattr(self, k, v)

    def snapshot(self) -> dict:
        with self.lock:
            return {"source": self.source, "counts": dict(self.counts), "stock": list(self.stock_rows),
                    "cart": list(self.cart), "cart_total": self.cart_total, "speed": dict(self.speed),
                    "uptime_s": int(time.time() - self.started_at), "viewers": self.viewers}

    def maybe_encode(self, frame_bgr, max_fps: float = 8.0) -> None:
        """Encode the annotated frame as JPEG for the portal, only while someone is watching."""
        if self.viewers <= 0 or time.time() - self._last_encode < 1 / max_fps:
            return
        ok, buf = cv2.imencode(".jpg", frame_bgr, [cv2.IMWRITE_JPEG_QUALITY, 70])
        if ok:
            with self.lock:
                self._jpeg = buf.tobytes()
                self._jpeg_id += 1
                self._last_encode = time.time()

    def jpeg(self):
        with self.lock:
            return self._jpeg, self._jpeg_id
