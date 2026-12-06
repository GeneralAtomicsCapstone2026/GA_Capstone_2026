# Encrypted camera feed


## Files

| New file | Purpose |
| --- | --- |
| `rover_video.py` | Reads camera images on the rover and sends them over TLS |
| `tower_video.py` | Receives and displays video on the laptop |
| `video_protocol.py` | Separate binary video framing and size/time limits |
| `video_images.py` | Image conversion helpers and latest-image storage |
| `requirements-video.txt` | OpenCV and NumPy for the laptop or local test environment |
| `tests/test_video.py` | Video transport, TLS, and optional image tests |
| `README_VIDEO.md` | This guide |

Both video programs import the existing `security.py`. Use the existing
`generate_certs.py` and `certs-multi/` credentials. There is no separate security
module, certificate generator, `.gitignore`, Ruff configuration, or test runner.
The repo's existing `certs*/` and `*.key` ignore rules cover the default credentials.

## First test without the rover

Run these commands from `Security_Team/` in your current Python environment.
Use an isolated laptop virtual environment if one is not already set up:

```sh
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements-video.txt
```

On Windows PowerShell, activate using `.venv\Scripts\Activate.ps1` and use
`python` if that is your Python command. Activate the same environment in both
terminals. A normal desktop display is required for the viewer window.

Reuse your existing, unexpired `certs-multi/` credentials. Only if you need a
fresh set, use the existing generator:

```sh
python3 generate_certs.py --rovers 2
```

The generator refuses to overwrite existing credentials. Demo certificates
expire after seven days. To replace an expired set without overwriting it,
generate with `--out certs-new --rovers 2` and pass `--certs certs-new` to both
video programs. If you generated credentials elsewhere, use `--certs PATH`.

Terminal 1:

```sh
python3 tower_video.py
```

Terminal 2:

```sh
python3 rover_video.py --source test
```

The generated feed should display a moving rectangle and frame counter. It
does not need ROS or a physical camera. Press `q` in the viewer to exit and
Ctrl+C in the sender. The sender retries network disconnects every three
seconds; `--reconnect 0` exits instead.

For a terminal without a display, use `--headless --frames 30` on the viewer
and `--source test --frames 30 --reconnect 0` on the sender. OpenCV is still
required for encoding/decoding. A headless OpenCV distribution can be used
instead of the desktop one in a separate test environment; do not install
both OpenCV distributions in one environment.

## Laptop and rover setup

On the laptop, run:

```sh
python3 tower_video.py --host 0.0.0.0
```

On the rover, enter the team's ROS Humble container and source the existing
ROS/workspace setup. Use its Python environment with `rclpy`, `sensor_msgs`,
`cv_bridge`, OpenCV, and NumPy already working. Do not install the laptop
requirements over the rover's ROS packages, as replacing NumPy/OpenCV can
break `cv_bridge`.

From the shared project's `Security_Team/` directory, replace `TOWER_IP`
with the laptop's reachable address:

```sh
python3 rover_video.py --host TOWER_IP
```

The video port is 8444, separate from the text demo's 8443. Both use the same
certificate identities. The rover verifies `tower.local` even when connecting
by IP; use `--server-name` if your certificate was issued for another name.
Keep certificate verification enabled.

Deploy only the credentials needed by each endpoint:

| Endpoint | Files in its local `certs-multi/` directory |
| --- | --- |
| Laptop | `ca.crt`, `tower.crt`, `tower.key` |
| Rover | `ca.crt`, `rover-1.crt`, `rover-1.key` |

Keep `ca.key` on the issuing machine. Do not put keys in Git. Both machines
must trust the same issuing CA; distribute its updated public certificate if
you generate a replacement CA. Confirm the Wi-Fi/firewall permits the video
port and the container can reach the laptop. Working remote desktop does not
prove this separate connection is reachable.

## Camera settings to change later

The current defaults follow the HP60C path in the supplied repository:

| Option | Default |
| --- | --- |
| `--topic` | `/ascamera_hp60c/camera_publisher/rgb0/image` |
| `--image-type` | `raw`, a ROS `sensor_msgs/msg/Image` |
| `--reliability` | `best-effort`, one pending message |
| `--width` and `--height` | 640 by 480 maximum, aspect ratio preserved |
| `--fps` | 15 maximum send rate |
| `--quality` | 80 JPEG quality |
| `--rover-id` | `rover-1` on both endpoints |

For example:

```sh
python3 rover_video.py --host TOWER_IP --topic /new_camera/image_raw
python3 rover_video.py --host TOWER_IP --width 1280 --height 720 --fps 20 --quality 75
```

For ROS `CompressedImage` input, use `--image-type compressed`. Its default
topic is `/camera/rgb/image_raw/compressed`; override `--topic` as needed.
Compressed input is decoded and re-encoded so the same output-size and JPEG
quality controls apply. This is not a direct H.264/RTSP client.

There are two camera paths in the supplied code and CPE runbook:

- HP60C: a driver publishes ROS images. The video sender can subscribe there.
- Astra line following: `yahboomcar_astra/follow_line.py` opens camera index 0
  directly with OpenCV. Our sender does not directly open a USB camera. If
  this is their active path, agree on an image publisher or a small hook that
  publishes frames from the process already capturing them. Do not assume
  two independent programs can capture that camera concurrently.

The documents establish integration of a 30 FPS camera and plans for 60 FPS
cameras; they do not identify the active image topic. GPU detection throughput,
camera capture rate, and laptop streaming FPS are different measurements.
Only change settings after checking performance alongside existing vision nodes.

## SROS2

Use the team's actual domain and keystore in the sender's shell. The node is
`encrypted_video_sender`; it needs permission to subscribe to its image topic
and the required ROS housekeeping. Supply an already provisioned enclave with:

```sh
python3 rover_video.py --host TOWER_IP --ros-args --enclave /video/sender
```

This application does not create or change the team's SROS2 policy. Check the
sender and camera publisher together under the intended security configuration.
It needs no movement-command permissions.

## Behavior and limitations

- This MVP accepts one selected rover/camera at a time. It is separate from
  the multi-rover text interface and does not implement manual override.
- The ROS callback replaces the pending image; encoding and network writes
  happen outside that callback. Images are not queued indefinitely.
- Frames are limited to 4 MiB encoded and 8,388,608 decoded pixels. Network
  operations use five-second deadlines by default (`--timeout`).
- No usable camera frames for two seconds closes the sender connection;
  `--camera-timeout` adjusts this. The default reconnect delay is three seconds.
- The viewer replaces an image after two seconds without a newly decoded
  frame (`--stale-after`). This measures arrival freshness, not capture age:
  camera/TCP buffering can still introduce delay. Latency is not yet measured.
- Missing/untrusted certificates and incorrect identities are rejected.
  Sender certificate-verification failures stop it without an insecure fallback.
- No video is recorded; connection/status messages go to the console.
- TLS protects this connection. The original ROS image topic and any VNC or
  NoMachine connection need their own protection.

## Tests and current validation

Use the existing test runner from `Security_Team/`:

```sh
python3 run_tests.py
```

Its discovery includes the new `tests/test_video.py`. To run only these tests:

```sh
python3 -m unittest discover -s tests -p test_video.py -v
```

Video transport/certificate checks run without ROS/OpenCV. Image and full
generated-feed tests are skipped when OpenCV is unavailable; check the skip
count. The laptop video dependencies must be installed in CI to execute those
image tests. The supplied repo ZIP contains no workflow files, so no new CI
configuration is included or claimed.

Validation here used Python 3.12.16 and OpenSSL 3.5.9:

- 17 new transport/certificate tests passed; four image tests skipped because
  OpenCV was unavailable and could not be installed here.
- The existing runner discovered all 63 tests. There were 58 passes, four skips,
  and one failure in the existing text-demo test
  `test_trusted_tower_with_wrong_station_identity` (a `BrokenPipeError`).
- That same failure reproduced in the untouched original 42-test suite.
  No existing application or test files were changed to address it.
- New Python files parse with Python 3.10 syntax rules; execution on the
  rover's Python version remains unverified.
- Ruff, Bandit, and pip-audit were unavailable; no successful scan or CI run
  is claimed for these additions.

Real camera input, ROS/SROS2 integration, GUI display, Wi-Fi, and hardware
performance remain to be tested. Keep this video addition separate from any
later fix to the existing text-demo test's disconnect handling.
