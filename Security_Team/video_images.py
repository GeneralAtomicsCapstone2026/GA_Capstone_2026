"""Image helpers shared by the rover sender and laptop viewer."""

import math
import os
import threading
import time

# set the decoder limit before importing opencv
os.environ["OPENCV_IO_MAX_IMAGE_PIXELS"] = "8388608"

import cv2
import numpy as np

MAX_PIXELS = 8388608


def positive_number(value):
    value = float(value)
    if not math.isfinite(value) or value <= 0:
        raise ValueError("value must be finite and positive")
    return value


class LatestImage:
    """Replace pending images instead of building a queue."""

    def __init__(self):
        self.lock = threading.Lock()
        self.item = None

    def put(self, image):
        with self.lock:
            self.item = (time.monotonic(), image)

    def get(self):
        with self.lock:
            return self.item


def decode_jpeg(data):
    if not data.startswith(b"\xff\xd8"):
        raise ValueError("expected a JPEG image")
    image = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError("could not decode JPEG")
    if image.shape[0] * image.shape[1] > MAX_PIXELS:
        raise ValueError("decoded image exceeds pixel limit")
    return image


def encode_image(image, width, height, quality):
    if image is None or not image.size:
        raise ValueError("empty camera image")
    # preserve the camera aspect ratio and only reduce the size
    rows, cols = image.shape[:2]
    scale = min(width / cols, height / rows, 1.0)
    if scale < 1.0:
        size = (max(1, int(cols * scale)), max(1, int(rows * scale)))
        image = cv2.resize(image, size, interpolation=cv2.INTER_AREA)
    success, jpeg = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not success:
        raise ValueError("JPEG encoding failed")
    return jpeg.tobytes()
