"""Transport checks run without ROS or a camera; image checks need OpenCV."""

from concurrent.futures import ThreadPoolExecutor
import importlib.util
from pathlib import Path
import socket
import ssl
import tempfile
import time
import unittest

from generate_certs import generate, openssl
from video_protocol import HEADER, MAGIC, MAX_FRAME_BYTES, VideoError, receive_frame, send_frame
from security import authorized_tower, client_context, rover_identity, server_context

HAS_OPENCV = importlib.util.find_spec("cv2") is not None


class FramingTests(unittest.TestCase):
    def setUp(self):
        self.reader, self.writer = socket.socketpair()
        self.addCleanup(self.reader.close)
        self.addCleanup(self.writer.close)

    def test_binary_frame_and_clean_disconnect(self):
        data = b"\xff\xd8binary\x00payload\xff\xd9"
        send_frame(self.writer, data)
        self.writer.shutdown(socket.SHUT_WR)
        self.assertEqual(receive_frame(self.reader), data)
        self.assertIsNone(receive_frame(self.reader))

    def test_fragmented_header_and_payload(self):
        packet = HEADER.pack(MAGIC, 6) + b"abcdef"
        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(receive_frame, self.reader)
            for byte in packet:
                self.writer.sendall(bytes([byte]))
            self.assertEqual(result.result(timeout=2), b"abcdef")

    def test_multiple_frames_in_one_write(self):
        self.writer.sendall(HEADER.pack(MAGIC, 3) + b"one" + HEADER.pack(MAGIC, 3) + b"two")
        self.assertEqual(receive_frame(self.reader), b"one")
        self.assertEqual(receive_frame(self.reader), b"two")

    def test_header_rejected_before_reading_payload(self):
        for magic, size in [(MAGIC, 0), (MAGIC, MAX_FRAME_BYTES + 1), (b"BAD!", 20)]:
            self.writer.sendall(HEADER.pack(magic, size))
            with self.assertRaises(VideoError):
                receive_frame(self.reader, timeout=0.2)

    def test_incomplete_frame(self):
        self.writer.sendall(HEADER.pack(MAGIC, 10) + b"short")
        self.writer.shutdown(socket.SHUT_WR)
        with self.assertRaises(VideoError):
            receive_frame(self.reader)

    def test_incomplete_header(self):
        self.writer.sendall(b"RV")
        self.writer.shutdown(socket.SHUT_WR)
        with self.assertRaises(VideoError):
            receive_frame(self.reader)

    def test_timeout_restores_socket_setting(self):
        self.reader.settimeout(9)
        with self.assertRaises(TimeoutError):
            receive_frame(self.reader, timeout=0.05)
        self.assertEqual(self.reader.gettimeout(), 9)

    def test_header_and_body_share_deadline(self):
        with ThreadPoolExecutor(max_workers=1) as pool:
            started = time.monotonic()
            result = pool.submit(receive_frame, self.reader, 0.25)
            time.sleep(0.15)
            self.writer.sendall(HEADER.pack(MAGIC, 5))
            with self.assertRaises(TimeoutError):
                result.result(timeout=1)
            self.assertLess(time.monotonic() - started, 0.38)

    def test_sender_rejects_empty_and_oversized_frames(self):
        for data in [b"", bytes(MAX_FRAME_BYTES + 1)]:
            with self.assertRaises(VideoError):
                send_frame(self.writer, data)


class MutualTLSTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="video-tls-tests-")
        cls.addClassCleanup(cls.temp.cleanup)
        folder = Path(cls.temp.name)
        cls.certs = folder / "trusted"
        cls.rogue = folder / "untrusted"
        generate(cls.certs, rovers=2)
        generate(cls.rogue)
        # issue a trusted certificate with an incorrect application identity
        ext = folder / "wrong.ext"
        csr = folder / "wrong.csr"
        ext.write_text("basicConstraints=critical,CA:FALSE\n"
                       "keyUsage=critical,digitalSignature,keyEncipherment\n"
                       "extendedKeyUsage=clientAuth\nsubjectKeyIdentifier=hash\n"
                       "authorityKeyIdentifier=keyid:always\n"
                       "subjectAltName=URI:urn:airport-rover:other\n")
        openssl("req", "-new", "-key", cls.certs / "rover-1.key", "-subj", "/CN=wrong",
                "-out", csr)
        openssl("x509", "-req", "-in", csr, "-CA", cls.certs / "ca.crt",
                "-CAkey", cls.certs / "ca.key", "-set_serial", "50", "-days", "1",
                "-extfile", ext, "-out", folder / "wrong.crt")
        cls.folder = folder

    def exchange(self, client=None, server_name="tower.local", expected="rover-1", certs=None):
        context = server_context(certs or self.certs)
        client = client or client_context(self.certs, "rover-1")
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(2)
        self.addCleanup(listener.close)

        def serve():
            raw, _ = listener.accept()
            with raw:
                raw.settimeout(2)
                with context.wrap_socket(raw, server_side=True) as tls:
                    identity = rover_identity(tls)
                    if identity != expected:
                        raise PermissionError("unexpected rover identity")
                    data = receive_frame(tls, timeout=2)
                    send_frame(tls, data, timeout=2)
                    return identity, tls.version()

        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(serve)
            try:
                with socket.create_connection(listener.getsockname(), timeout=2) as raw:
                    with client.wrap_socket(raw, server_hostname=server_name) as tls:
                        if not authorized_tower(tls):
                            raise PermissionError("incorrect tower identity")
                        send_frame(tls, b"frame bytes")
                        reply = receive_frame(tls)
                outcome = result.result(timeout=3)
                self.assertEqual(reply, b"frame bytes")
                return outcome
            finally:
                # collect worker failures without suppressing the client failure
                if result.done():
                    result.exception()

    def test_authenticated_binary_transfer(self):
        identity, version = self.exchange()
        self.assertEqual(identity, "rover-1")
        self.assertEqual(version, "TLSv1.3")

    def test_missing_client_certificate(self):
        client = ssl.create_default_context(cafile=str(self.certs / "ca.crt"))
        with self.assertRaises((ssl.SSLError, OSError, VideoError)):
            self.exchange(client)

    def test_untrusted_client_certificate(self):
        client = client_context(self.certs, "rover-1")
        client.load_cert_chain(self.rogue / "rover-1.crt", self.rogue / "rover-1.key")
        with self.assertRaises((ssl.SSLError, OSError, VideoError)):
            self.exchange(client)

    def test_untrusted_tower_certificate(self):
        with self.assertRaises(ssl.SSLCertVerificationError):
            self.exchange(certs=self.rogue)

    def test_incorrect_tower_hostname(self):
        with self.assertRaises(ssl.SSLCertVerificationError):
            self.exchange(server_name="wrong.local")

    def test_wrong_rover_selected(self):
        with self.assertRaises((OSError, ValueError)):
            self.exchange(expected="rover-2")

    def test_trusted_certificate_with_wrong_identity(self):
        client = client_context(self.certs, "rover-1")
        client.load_cert_chain(self.folder / "wrong.crt", self.certs / "rover-1.key")
        with self.assertRaises((OSError, ValueError)):
            self.exchange(client)

    def test_certificate_generator_preserves_existing_keys(self):
        before = (self.certs / "tower.key").read_bytes()
        with self.assertRaises(ValueError):
            generate(self.certs)
        self.assertEqual((self.certs / "tower.key").read_bytes(), before)


@unittest.skipUnless(HAS_OPENCV, "OpenCV not installed; image and viewer checks need it")
class ImageTests(unittest.TestCase):
    def test_encode_decode_and_aspect_ratio(self):
        from video_images import decode_jpeg, encode_image, np
        original = np.zeros((720, 1280, 3), dtype=np.uint8)
        jpeg = encode_image(original, 640, 480, 80)
        self.assertEqual(decode_jpeg(jpeg).shape, (360, 640, 3))

    def test_invalid_jpeg_rejected(self):
        from video_images import decode_jpeg
        with self.assertRaises(ValueError):
            decode_jpeg(b"not an image")

    def test_sender_options_and_test_source(self):
        from rover_video import TestCamera, parse_args
        args, ros_args = parse_args(["--source", "test", "--fps", "10"])
        self.assertEqual(ros_args, [])
        self.assertEqual(TestCamera(args).read()[1].shape, (480, 640, 3))
        for value in ["nan", "inf", "0", "-1"]:
            with self.assertRaises(SystemExit):
                parse_args(["--fps", value])

    def test_real_sender_and_receiver_without_ros(self):
        from rover_video import TestCamera, parse_args, stream
        from tower_video import VideoReceiver
        with tempfile.TemporaryDirectory() as folder:
            certs = Path(folder) / "certs"
            generate(certs)
            args, _ = parse_args(["--source", "test", "--certs", str(certs),
                                  "--frames", "4", "--reconnect", "0", "--fps", "30"])
            args.stale_after = 2
            args.port = 0
            receiver = VideoReceiver(args).start()
            try:
                args.port = receiver.port
                stream(args, TestCamera(args), client_context(certs, "rover-1"))
                receiver.thread.join(timeout=3)
                self.assertEqual(receiver.snapshot()[2], 4)
                self.assertEqual(receiver.snapshot()[0].shape, (480, 640, 3))
            finally:
                receiver.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
