"""Bounded JPEG frames for a separate TLS video connection."""

import socket
import struct
import time

HEADER = struct.Struct("!4sI")
MAGIC = b"RV01"
MAX_FRAME_BYTES = 4 * 1024 * 1024


class VideoError(ValueError):
    """The peer sent an unsupported or incomplete video frame."""


def receive_exact(connection, count, deadline, clean_eof=False):
    data = bytearray()
    while len(data) < count:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("video frame read timed out")
        connection.settimeout(remaining)
        chunk = connection.recv(count - len(data))
        if not chunk:
            if clean_eof and not data:
                return None
            raise VideoError("connection ended during a video frame")
        data.extend(chunk)
    return bytes(data)


def send_frame(connection, jpeg, timeout=5.0):
    if not 0 < len(jpeg) <= MAX_FRAME_BYTES:
        raise VideoError("JPEG exceeds the frame size limit or is empty")
    previous = connection.gettimeout()
    try:
        connection.settimeout(timeout)
        connection.sendall(HEADER.pack(MAGIC, len(jpeg)) + jpeg)
    finally:
        connection.settimeout(previous)


def receive_frame(connection, timeout=5.0):
    previous = connection.gettimeout()
    deadline = time.monotonic() + timeout
    try:
        header = receive_exact(connection, HEADER.size, deadline, clean_eof=True)
        if header is None:
            return None
        magic, size = HEADER.unpack(header)
        if magic != MAGIC or not 0 < size <= MAX_FRAME_BYTES:
            raise VideoError("unsupported header or invalid video frame size")
        return receive_exact(connection, size, deadline)
    except socket.timeout:
        raise TimeoutError("video frame read timed out") from None
    finally:
        connection.settimeout(previous)
