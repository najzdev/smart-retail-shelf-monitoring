"""YOLOv8 detection with frame skipping, stable counts and live speed measurement."""

import statistics
import time
from collections import deque

from ultralytics import YOLO


class Detector:
    def __init__(self, model_path: str, imgsz: int = 640, skip: int = 1, history: int = 10):
        self.model = YOLO(model_path)
        self.names = self.model.names
        self.imgsz = imgsz
        self.skip = max(1, skip)
        self.frame_index = 0
        self.last_results = None
        self.last_counts: dict[str, int] = {}
        self.history: deque[dict] = deque(maxlen=history)
        # speed measurement (exponential moving averages)
        self.infer_ms = 0.0
        self.video_fps = 0.0
        self.detect_fps = 0.0
        self._last_frame_t = None
        self._last_detect_t = None

    def process(self, frame):
        """Run (or reuse) detection on a 640x480 BGR frame. Returns the annotated frame."""
        now = time.perf_counter()
        if self._last_frame_t:
            self.video_fps = _ema(self.video_fps, 1 / max(now - self._last_frame_t, 1e-6))
        self._last_frame_t = now
        if self.last_results is None or self.frame_index % self.skip == 0:
            t0 = time.perf_counter()
            self.last_results = self.model(frame, imgsz=self.imgsz, verbose=False)
            self.infer_ms = _ema(self.infer_ms, (time.perf_counter() - t0) * 1000)
            if self._last_detect_t:
                self.detect_fps = _ema(self.detect_fps, 1 / max(t0 - self._last_detect_t, 1e-6))
            self._last_detect_t = t0
            counts: dict[str, int] = {}
            for cls in self.last_results[0].boxes.cls:
                label = self.names[int(cls)]
                counts[label] = counts.get(label, 0) + 1
            self.last_counts = counts
            self.history.append(counts)
        self.frame_index += 1
        return self.last_results[0].plot(img=frame)

    def stable_counts(self) -> dict[str, int]:
        """Median count per class over the recent detections, so one bad frame never changes a result."""
        labels = {k for c in self.history for k in c}
        out = {}
        for label in labels:
            n = round(statistics.median(c.get(label, 0) for c in self.history))
            if n > 0:
                out[label] = n
        return out


def _ema(prev: float, value: float, alpha: float = 0.15) -> float:
    return value if prev == 0 else prev + alpha * (value - prev)
