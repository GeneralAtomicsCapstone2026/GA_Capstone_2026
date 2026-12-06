"""Read ROS camera images and send a separate authenticated TLS video feed."""

import argparse
from pathlib import Path
import socket
import ssl
import threading
import time

from video_images import LatestImage, cv2, encode_image, np, positive_number
from video_protocol import MAX_FRAME_BYTES, send_frame
from security import authorized_tower, check_rover_id, client_context

RAW_TOPIC = "/ascamera_hp60c/camera_publisher/rgb0/image"
COMPRESSED_TOPIC = "/camera/rgb/image_raw/compressed"


class TestCamera:
    """Generate a moving image without ROS or camera hardware."""

    def __init__(self, args):
        self.args = args
        self.number = 0

    def read(self):
        image = np.zeros((self.args.height, self.args.width, 3), dtype=np.uint8)
        self.number += 1
        x = (self.number * 8) % self.args.width
        cv2.rectangle(image, (x, 80), (min(x + 50, self.args.width - 1), 140), (0, 200, 0), -1)
        cv2.putText(image, f"TEST FEED {self.number}", (12, 35),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
        return time.monotonic(), image

    def alive(self):
        return True

    def close(self):
        pass


class RosCamera:
    """Keep ROS dependencies inside the rover-only camera source."""

    def __init__(self, args, ros_args):
        import rclpy
        from cv_bridge import CvBridge
        from rclpy.node import Node
        from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy
        from sensor_msgs.msg import CompressedImage, Image

        self.rclpy = rclpy
        self.bridge = CvBridge()
        self.latest = LatestImage()
        self.last_stamp = None
        self.image_type = args.image_type
        self.failed = False
        rclpy.init(args=ros_args)
        self.node = Node("encrypted_video_sender")
        reliability = (ReliabilityPolicy.RELIABLE if args.reliability == "reliable"
                       else ReliabilityPolicy.BEST_EFFORT)
        qos = QoSProfile(depth=1, reliability=reliability,
                         durability=DurabilityPolicy.VOLATILE)
        message_type = Image if args.image_type == "raw" else CompressedImage
        self.subscription = self.node.create_subscription(
            message_type, args.topic, self.latest.put, qos)
        self.thread = threading.Thread(target=self.spin, daemon=True)
        self.thread.start()
        print(f"ROS camera: {args.topic} ({args.image_type}, {args.reliability})", flush=True)

    def spin(self):
        try:
            self.rclpy.spin(self.node)
        except Exception as error:
            if self.rclpy.ok():
                self.failed = True
                print(f"ROS camera stopped: {error}", flush=True)

    def read(self):
        item = self.latest.get()
        if item is None or item[0] == self.last_stamp:
            return None
        stamp, message = item
        self.last_stamp = stamp
        if self.image_type == "raw":
            image = self.bridge.imgmsg_to_cv2(message, desired_encoding="bgr8")
        else:
            if len(message.data) > MAX_FRAME_BYTES:
                raise ValueError("compressed camera message exceeds size limit")
            image = self.bridge.compressed_imgmsg_to_cv2(message, desired_encoding="bgr8")
        return stamp, image

    def alive(self):
        return self.rclpy.ok() and not self.failed

    def close(self):
        if self.rclpy.ok():
            self.rclpy.shutdown()
        self.thread.join(timeout=2)
        self.node.destroy_node()


def connect(args, context):
    raw = socket.create_connection((args.host, args.port), timeout=args.timeout)
    tls = None
    try:
        raw.settimeout(args.timeout)
        tls = context.wrap_socket(raw, server_hostname=args.server_name)
        if not authorized_tower(tls):
            raise PermissionError("server certificate lacks the authorized tower identity")
        return tls
    except BaseException:
        (tls if tls is not None else raw).close()
        raise


def stream(args, camera, context):
    sent = 0
    while camera.alive():
        try:
            with connect(args, context) as connection:
                print(f"Video connected: {args.rover_id}, {connection.version()}", flush=True)
                last_frame = time.monotonic()
                while camera.alive():
                    start = time.monotonic()
                    try:
                        item = camera.read()
                        if item is not None:
                            stamp, image = item
                            if start - stamp <= args.camera_timeout:
                                jpeg = encode_image(image, args.width, args.height, args.quality)
                                send_frame(connection, jpeg, args.timeout)
                                last_frame = time.monotonic()
                                sent += 1
                                if args.frames and sent >= args.frames:
                                    print(f"Sent {sent} frames", flush=True)
                                    return
                    except (ValueError, cv2.error) as error:
                        print(f"Camera frame skipped: {error}", flush=True)
                    if time.monotonic() - last_frame > args.camera_timeout:
                        raise TimeoutError("no usable camera frames; check topic and QoS")
                    time.sleep(max(0.0, 1.0 / args.fps - (time.monotonic() - start)))
        except (ssl.SSLCertVerificationError, PermissionError):
            # keep certificate failures visible instead of weakening verification
            raise
        except OSError as error:
            if not args.reconnect:
                raise
            print(f"Video disconnected: {error}; retrying in {args.reconnect}s", flush=True)
            time.sleep(args.reconnect)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1", help="tower laptop address")
    parser.add_argument("--port", type=int, default=8444)
    parser.add_argument("--server-name", default="tower.local")
    parser.add_argument("--certs", type=Path, default=Path(__file__).parent / "certs-multi")
    parser.add_argument("--rover-id", type=check_rover_id, default="rover-1")
    parser.add_argument("--source", choices=["ros", "test"], default="ros")
    parser.add_argument("--image-type", choices=["raw", "compressed"], default="raw")
    parser.add_argument("--topic", help="ROS image topic; default follows image-type")
    parser.add_argument("--reliability", choices=["best-effort", "reliable"], default="best-effort")
    parser.add_argument("--fps", type=positive_number, default=15.0)
    parser.add_argument("--width", type=int, default=640, help="maximum output width")
    parser.add_argument("--height", type=int, default=480, help="maximum output height")
    parser.add_argument("--quality", type=int, default=80, help="JPEG quality from 1 to 100")
    parser.add_argument("--timeout", type=positive_number, default=5.0)
    parser.add_argument("--camera-timeout", type=positive_number, default=2.0)
    parser.add_argument("--reconnect", type=float, default=3.0, help="retry delay; 0 exits on disconnect")
    parser.add_argument("--frames", type=int, default=0, help="stop after N frames; 0 streams until stopped")
    args, ros_args = parser.parse_known_args(argv)
    if ros_args and (args.source != "ros" or ros_args[0] != "--ros-args"):
        parser.error("unexpected arguments; ROS arguments must follow --ros-args")
    if not 1 <= args.port <= 65535 or not 1 <= args.quality <= 100:
        parser.error("port must be 1-65535 and quality must be 1-100")
    if not 1 <= args.width <= 3840 or not 1 <= args.height <= 2160:
        parser.error("width must be 1-3840 and height must be 1-2160")
    if args.frames < 0 or args.reconnect < 0:
        parser.error("frames and reconnect must not be negative")
    if args.reconnect:
        try:
            positive_number(args.reconnect)
        except ValueError as error:
            parser.error(str(error))
    if args.topic is None:
        args.topic = RAW_TOPIC if args.image_type == "raw" else COMPRESSED_TOPIC
    return args, ros_args


def main():
    args, ros_args = parse_args()
    camera = None
    try:
        context = client_context(args.certs, args.rover_id)
        camera = TestCamera(args) if args.source == "test" else RosCamera(args, ros_args)
        stream(args, camera, context)
    except KeyboardInterrupt:
        print("\nVideo sender stopped")
    except (OSError, ValueError, ImportError, RuntimeError, cv2.error) as error:
        raise SystemExit(f"Video sender error: {error}") from error
    finally:
        if camera is not None:
            camera.close()


if __name__ == "__main__":
    main()
