"""Video sources: laptop/USB webcams, video files, and the Raspberry Pi camera module."""

import logging
import shutil
import subprocess
import sys
import threading
import time
from collections import deque

import cv2
import numpy as np

logger = logging.getLogger(__name__)
FRAME_SIZE = (640, 480)


class PiCameraReader:
    """Raspberry Pi ribbon (CSI) camera, read through the system's rpicam-vid tool.

    OpenCV cannot open the camera module on a Pi 5, so we ask rpicam-vid for raw YUV420 frames
    on stdout. A background thread always keeps the newest frame, so slow detection never
    builds up a delay. Same read()/isOpened()/release() interface as cv2.VideoCapture.
    """

    def __init__(self, size=FRAME_SIZE, fps: int = 15):
        exe = shutil.which("rpicam-vid") or shutil.which("libcamera-vid")
        if not exe:
            raise RuntimeError("rpicam-vid not found - install it with: sudo apt install rpicam-apps")
        self.width, self.height = size
        self.frame_bytes = self.width * self.height * 3 // 2
        self.frame = None
        self.lock = threading.Lock()
        self.errors: deque[str] = deque(maxlen=15)
        cmd = [exe, "-t", "0", "--nopreview", "--codec", "yuv420", "--width", str(self.width),
               "--height", str(self.height), "--framerate", str(fps), "-o", "-"]
        logger.info("Starting Pi camera: %s", " ".join(cmd))
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
        threading.Thread(target=self._read_frames, daemon=True).start()
        threading.Thread(target=self._read_errors, daemon=True).start()

    def _read_errors(self):
        for line in self.proc.stderr:
            self.errors.append(line.decode(errors="replace").rstrip())

    def _read_frames(self):
        while True:
            buf = bytearray()
            while len(buf) < self.frame_bytes:
                chunk = self.proc.stdout.read(self.frame_bytes - len(buf))
                if not chunk:
                    return
                buf += chunk
            yuv = np.frombuffer(bytes(buf), np.uint8).reshape(self.height * 3 // 2, self.width)
            bgr = cv2.cvtColor(yuv, cv2.COLOR_YUV2BGR_I420)
            with self.lock:
                self.frame = bgr

    def isOpened(self) -> bool:
        deadline = time.time() + 10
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

    def release(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()


def open_source(source: str):
    """Returns (capture, is_live_camera, description)."""
    if source == "picam":
        cap, live, desc = PiCameraReader(FRAME_SIZE), True, "Pi camera module"
    elif source.isdigit():
        if sys.platform.startswith("linux"):
            cap = cv2.VideoCapture(int(source), cv2.CAP_V4L2)
            cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, FRAME_SIZE[0])
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, FRAME_SIZE[1])
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        else:
            cap = cv2.VideoCapture(int(source))
        live, desc = True, f"Camera {source}"
    else:
        cap, live, desc = cv2.VideoCapture(source), False, f"Video: {source.rsplit('/', 1)[-1]}"
    if not cap.isOpened():
        raise FileNotFoundError(f"Could not open video source: {source}")
    logger.info("Opened %s", desc)
    return cap, live, desc
