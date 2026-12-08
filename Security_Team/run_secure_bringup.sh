#!/usr/bin/env bash
# Run from inside the rover's Humble container.

set -e

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
policy="$script_dir/rover_bringup_62_policy.xml"
keystore=/root/share/sros2_bringup_62

source /opt/ros/humble/setup.bash
source /root/yahboomcar_ros2_ws/yahboomcar_ws/install/setup.bash

export ROS_DOMAIN_ID=62 RMW_IMPLEMENTATION=rmw_fastrtps_cpp
unset ROS_SECURITY_ENCLAVE_OVERRIDE
export LD_LIBRARY_PATH="/usr/lib/aarch64-linux-gnu/tegra${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export INIT_SERVO_S1=90 INIT_SERVO_S2=30

pids=()
staging=''
cleanup() {
    if (("${#pids[@]}" > 0)); then
        kill -TERM "${pids[@]}" 2>/dev/null || true
        wait "${pids[@]}" 2>/dev/null || true
    fi
    if [[ -n "$staging" ]]; then
        rm -rf -- "$staging"
    fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

if [[ ! -d "$keystore" ]]; then
    if [[ ! -r "$policy" ]]; then
        printf 'Missing policy: %s\n' "$policy" >&2
        exit 1
    fi
    staging=$(mktemp -d /root/share/.sros2_bringup_62.XXXXXXXX)
    (
        umask 077
        unset ROS_SECURITY_ENABLE ROS_SECURITY_STRATEGY ROS_SECURITY_KEYSTORE
        ros2 security create_keystore "$staging/keystore"
        ros2 security generate_artifacts -k "$staging/keystore" -p "$policy"
    )
    mv -T -n -- "$staging/keystore" "$keystore"
fi

for enclave in joystick joy_controller wheel_driver base driver; do
    if [[ ! -s "$keystore/enclaves/poc/$enclave/permissions.p7s" ]]; then
        printf 'Missing signed permissions for /poc/%s in %s\n' "$enclave" "$keystore" >&2
        exit 1
    fi
done

node_executable() {
    local package=$1 executable=$2 prefix path
    prefix=$(ros2 pkg prefix "$package") || return 1
    path="$prefix/lib/$package/$executable"
    if [[ ! -x "$path" ]]; then
        printf 'Missing ROS executable: %s\n' "$path" >&2
        return 1
    fi
    printf '%s\n' "$path"
}

joystick=$(node_executable joy joy_node)
controller=$(node_executable yahboomcar_ctrl yahboom_joy_A1)
wheel_driver=$(node_executable yahboomcar_bringup Ackman_driver_A1)
base_node=$(node_executable yahboomcar_base_node base_node_A1)

export ROS_SECURITY_KEYSTORE="$keystore"
export ROS_SECURITY_ENABLE=true ROS_SECURITY_STRATEGY=Enforce
printf 'Starting secure CPE manual bringup on domain %s\n' "$ROS_DOMAIN_ID"

"$joystick" --ros-args --enclave /poc/joystick -p device_id:=0 &
pids+=("$!")
"$controller" --ros-args --enclave /poc/joy_controller &
pids+=("$!")
"$wheel_driver" --ros-args --enclave /poc/wheel_driver &
pids+=("$!")
"$base_node" --ros-args --enclave /poc/base &
pids+=("$!")

status=0
wait -n "${pids[@]}" || status=$?
printf 'A rover node exited (status %s). Stopping this bringup.\n' "$status" >&2
exit 1
