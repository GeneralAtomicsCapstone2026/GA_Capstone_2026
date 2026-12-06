"""Receive one authenticated rover video feed on the tower laptop."""

import argparse
from pathlib import Path
import socket
import threading
import time

from video_images import cv2, decode_jpeg, np, positive_number
from video_protocol import receive_frame
from security import check_rover_id, rover_identity, server_context


class VideoReceiver:
    """Receive frames in a worker while the main thread handles the window."""

    def __init__(self, args):
        self.args = args
        self.context = server_context(args.certs)
        self.lock = threading.Lock()
        self.stopping = threading.Event()
        self.image = None
        self.received_at = 0.0
        self.frames = 0
        self.status = "WAITING FOR ROVER"
        self.active = None
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self.listener.bind((args.host, args.port))
            self.listener.listen(1)
            self.listener.settimeout(0.2)
        except BaseException:
            self.listener.close()
            raise
        self.port = self.listener.getsockname()[1]
        self.thread = threading.Thread(target=self.run, daemon=True)

    def start(self):
        self.thread.start()
        print(f"Video listening on {self.args.host}:{self.port}; expected {self.args.rover_id}",
              flush=True)
        return self

    def set_status(self, text, clear=False):
        with self.lock:
            self.status = text
            if clear:
                self.image = None
                self.received_at = 0.0
        if not self.stopping.is_set():
            print(text, flush=True)

    def snapshot(self):
        with self.lock:
            return self.image, self.received_at, self.frames, self.status

    def run(self):
        while not self.stopping.is_set():
            try:
                raw, _ = self.listener.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            connection = raw
            try:
                raw.settimeout(self.args.timeout)
                with self.lock:
                    if self.stopping.is_set():
                        raw.close()
                        return
                    self.active = raw
                connection = self.context.wrap_socket(
                    raw, server_side=True, do_handshake_on_connect=False)
                with self.lock:
                    self.active = connection
                    if self.stopping.is_set():
                        return
                connection.do_handshake()
                identity = rover_identity(connection)
                if identity != self.args.rover_id:
                    raise PermissionError(f"expected {self.args.rover_id}, received {identity}")
                self.set_status(f"CONNECTED {identity} ({connection.version()}) - WAITING FOR CAMERA",
                                clear=True)
                while not self.stopping.is_set():
                    jpeg = receive_frame(connection, self.args.timeout)
                    if jpeg is None:
                        break
                    image = decode_jpeg(jpeg)
                    with self.lock:
                        self.image = image
                        self.received_at = time.monotonic()
                        self.frames += 1
                    if self.args.frames and self.frames >= self.args.frames:
                        return
            except (OSError, ValueError, cv2.error) as error:
                self.set_status(f"VIDEO CONNECTION CLOSED: {error}", clear=True)
            finally:
                connection.close()
                raw.close()
                with self.lock:
                    self.active = None
                if not (self.args.frames and self.frames >= self.args.frames):
                    self.set_status("FEED LOST - WAITING FOR ROVER", clear=True)

    def close(self):
        self.stopping.set()
        self.listener.close()
        with self.lock:
            active = self.active
        if active is not None:
            try:
                active.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        self.thread.join(timeout=self.args.timeout + 1)


def display(args, receiver):
    start = time.monotonic()
    last_report = start
    last_count = 0
    while True:
        image, received_at, count, status = receiver.snapshot()
        now = time.monotonic()
        if args.frames and count >= args.frames:
            print(f"Received {count} frames", flush=True)
            return
        if args.duration and now - start >= args.duration:
            print(f"Viewer stopped after {args.duration}s; received {count} frames", flush=True)
            return
        if now - last_report >= 2:
            fps = (count - last_count) / (now - last_report)
            print(f"Received {count} frames | {fps:.1f} FPS", flush=True)
            last_report = now
            last_count = count
        if args.headless:
            time.sleep(0.02)
            continue
        # replace stale pictures instead of leaving a frozen scene on screen
        if image is None or now - received_at > args.stale_after:
            shown = np.zeros((480, 640, 3), dtype=np.uint8)
            label = "FEED LOST" if received_at else status
        else:
            shown = image.copy()
            label = f"LIVE {args.rover_id}"
        cv2.putText(shown, label[:65], (12, 28), cv2.FONT_HERSHEY_SIMPLEX,
                    0.55, (0, 220, 255), 2)
        cv2.imshow("Encrypted rover video", shown)
        if cv2.waitKey(20) & 0xFF == ord("q"):
            return
        if cv2.getWindowProperty("Encrypted rover video", cv2.WND_PROP_VISIBLE) < 1:
            return


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1", help="use 0.0.0.0 for a remote rover")
    parser.add_argument("--port", type=int, default=8444)
    parser.add_argument("--certs", type=Path, default=Path(__file__).parent / "certs-multi")
    parser.add_argument("--rover-id", type=check_rover_id, default="rover-1",
                        help="only accept this certificate identity")
    parser.add_argument("--timeout", type=positive_number, default=5.0)
    parser.add_argument("--stale-after", type=positive_number, default=2.0)
    parser.add_argument("--headless", action="store_true", help="receive without a display window")
    parser.add_argument("--frames", type=int, default=0, help="stop after N decoded frames")
    parser.add_argument("--duration", type=float, default=0.0, help="stop after N seconds; 0 is unlimited")
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535 or args.frames < 0:
        parser.error("port must be 1-65535 and frames must not be negative")
    if args.duration:
        try:
            positive_number(args.duration)
        except ValueError as error:
            parser.error(str(error))
    return args


def main():
    args = parse_args()
    receiver = None
    try:
        receiver = VideoReceiver(args).start()
        display(args, receiver)
    except KeyboardInterrupt:
        print("\nVideo viewer stopped")
    except (OSError, ValueError, cv2.error) as error:
        raise SystemExit(f"Video viewer error: {error}") from error
    finally:
        if receiver is not None:
            receiver.close()
        if not args.headless:
            cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
