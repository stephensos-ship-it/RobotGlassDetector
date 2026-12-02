"""One robot's scan filter, local map and braking controller, executed directly."""

import argparse
import json
import math
import os
from pathlib import Path
import signal
import time

from geometry_msgs.msg import Twist
import rclpy
from rclpy.clock import Clock, ClockType
from rclpy.node import Node
from rclpy.qos import qos_profile_sensor_data
from sensor_msgs.msg import LaserScan
from std_srvs.srv import Trigger

from contention_scheduler.cpu_groups import HAZARD_WEIGHT, NORMAL_WEIGHT
from contention_scheduler.reaction import gap_ahead, ReactionTimer

CELL = 0.1         # local map grid size (m)
MAP_REACH = 3.0    # map reach ahead and to either side (m)
HALF_WIDTH = 0.35  # half the stopping zone's width (m)
LOAD_PERIOD = 0.02  # synthetic work is released every 20 ms of real time


class Pipeline(Node):
    """Run under a robot namespace, such as /tiago1 or /tiago2."""

    def __init__(self, cpu_group=None, cpu_policy='hazard'):
        super().__init__('pipeline')
        self.speed = self.declare_parameter('speed', 0.3).value
        self.stop_distance = self.declare_parameter('stop_distance', 1.0).value
        self.hazard_distance = self.declare_parameter('hazard_distance', 2.0).value
        if not (math.isfinite(self.stop_distance) and math.isfinite(self.hazard_distance)
                and 0 < self.stop_distance < self.hazard_distance <= MAP_REACH):
            raise ValueError('Require 0 < stop_distance < hazard_distance <= 3 m.')
        self.cpu_weight_file = cpu_group / 'cpu.weight' if cpu_group else None
        self.hazard_weight = HAZARD_WEIGHT if cpu_policy == 'hazard' else NORMAL_WEIGHT
        self.cpu_weight = NORMAL_WEIGHT
        load_ms = self.declare_parameter('synthetic_load_ms', 0.0).value
        if not math.isfinite(load_ms) or not 0.0 <= load_ms < LOAD_PERIOD * 1000:
            raise ValueError('synthetic_load_ms must be finite and in [0, 20).')
        self.synthetic_load_ns = int(load_ms * 1e6)
        # Where to share the latest reaction for the desktop display; empty means only log it.
        status_file = self.declare_parameter('status_file', '').value
        self.status_file = Path(status_file) if status_file else None
        self.reaction = ReactionTimer()
        self.warned_no_publish_time = False
        self.points = None
        self.cells = None
        self.cmd_vel = self.create_publisher(Twist, 'cmd_vel', 10)
        self.create_subscription(LaserScan, 'scan_raw', self.filter, qos_profile_sensor_data)
        self.create_service(Trigger, 'check_hazard', self.check_hazard)
        self.create_timer(0.02, self.map)
        self.create_timer(0.01, self.control)
        if self.synthetic_load_ns:
            # The same executor does this work and the pipeline callbacks. A steady clock
            # keeps CPU demand independent of Gazebo's speed, including when it is paused.
            self.create_timer(LOAD_PERIOD, self.synthetic_load,
                              clock=Clock(clock_type=ClockType.STEADY_TIME))
        self.get_logger().info(f'Synthetic load: {load_ms:g} ms CPU every 20 ms real time.')
        self.get_logger().info(
            f'CPU policy: {cpu_policy if cpu_group else "unmanaged"}; '
            f'hazard zone {self.hazard_distance:g} m, braking zone {self.stop_distance:g} m.')

    def synthetic_load(self):
        """Consume actual thread CPU time; waiting to be scheduled does not count."""
        deadline = time.thread_time_ns() + self.synthetic_load_ns
        while time.thread_time_ns() < deadline:
            pass

    def filter(self, scan, info):
        received = time.time()  # wall clock, before any work on this scan
        points = []
        for i, distance in enumerate(scan.ranges):
            if scan.range_min < distance < scan.range_max:
                angle = scan.angle_min + i * scan.angle_increment
                x, y = distance * math.cos(angle), distance * math.sin(angle)
                if x > 0:
                    points.append((x, y))
        self.points = points
        if self.reaction.watching:
            self.watch(scan, info, received)

    def map(self):
        if self.points is not None:
            self.cells = {
                (round(x / CELL), round(y / CELL))
                for x, y in self.points if x < MAP_REACH and abs(y) < MAP_REACH
            }
            # Apply priority before braking is needed, without waiting for a service call.
            self.set_cpu_weight(self.has_hazard(self.hazard_distance))

    def blocks(self, forward_cell, sideways_cell, distance):
        """Check a map cell against the stopping zone or an explicit lookahead."""
        distance_ahead = forward_cell * CELL
        distance_sideways = abs(sideways_cell * CELL)

        within_distance = 0.0 < distance_ahead < distance
        within_robot_width = distance_sideways < HALF_WIDTH

        return within_distance and within_robot_width

    def has_hazard(self, distance):
        """Check whether an occupied map cell is inside the requested zone."""
        if self.cells is None:
            return False

        for forward_cell, sideways_cell in self.cells:
            if self.blocks(forward_cell, sideways_cell, distance):
                return True

        return False

    def check_hazard(self, request, response):
        if self.cells is None:
            response.success = False
            response.message = 'No scan map available yet'
            return response

        hazard = self.has_hazard(self.hazard_distance)
        self.set_cpu_weight(hazard)
        response.success = True  # message contains the result, complete
        response.message = 'Hazard detected' if hazard else 'Path clear'
        return response

    def set_cpu_weight(self, hazard):
        """Change only this robot's weight, and only when it changes."""
        weight = self.hazard_weight if hazard else NORMAL_WEIGHT
        if self.cpu_weight_file is None or weight == self.cpu_weight:
            return
        # Let a failed write stop the pipeline: an unweighted experiment is invalid.
        self.cpu_weight_file.write_text(str(weight))
        self.cpu_weight = weight
        self.get_logger().info(f'CPU weight: {weight} (hazard={hazard}).')

    def control(self):
        # Stay still until the first map is available.
        blocked = self.cells is None or self.has_hazard(self.stop_distance)
        command = Twist()
        command.linear.x = 0.0 if blocked else self.speed
        self.cmd_vel.publish(command)
        was_driving = self.reaction.driving
        event = self.reaction.command(blocked, self.sim_now(), time.time())
        result = self.reaction.result
        if event == 'drive' and result is not None:
            self.get_logger().info('Driving again after a stop.')
        if event == 'stop' and result is not None:
            self.get_logger().info(
                f"Stop sent: reaction {result['reaction_sim']:.3f} s sim, "
                f"{result['reaction_real']:.3f} s real. Scan stamped {result['scan_stamp']:.3f} s "
                f"sim, stop sent {result['stop_sim']:.3f} s sim; the scan reached the pipeline "
                f"{result['delivery_real']:.3f} s real after it was published; obstacle "
                f"{result['seen_gap']:.2f} m ahead when first seen.")
        if self.reaction.driving != was_driving:
            self.share()

    # Reaction timing. These measure the pipeline; they do not change what the robot does.

    def sim_now(self):
        """ROS time in seconds: simulated time in Gazebo."""
        return self.get_clock().now().nanoseconds / 1e9

    def watch(self, scan, info, received):
        """Check a filtered scan for the obstacle, or for the robot having come to rest."""
        # The publisher's wall-clock timestamp, when the middleware provides one.
        published = info.get('source_timestamp', 0) / 1e9
        if not published:
            published = received
            if not self.warned_no_publish_time:
                self.warned_no_publish_time = True
                self.get_logger().warning(
                    'The middleware gives no publish time; real reaction times start when '
                    'the pipeline receives the scan.')
        stamp = scan.header.stamp.sec + scan.header.stamp.nanosec / 1e9
        points = self.points or []
        # The controller's own test, on the same cells the map would put these points in;
        # the first two comparisons only skip points that can't be in the stopping zone.
        obstacle = any(
            x < self.stop_distance + CELL and abs(y) < HALF_WIDTH + CELL
            and self.blocks(round(x / CELL), round(y / CELL), self.stop_distance)
            for x, y in points
        )
        gap = None
        if obstacle or self.reaction.needs_gap:
            gap = gap_ahead(points, HALF_WIDTH)
        if self.reaction.scan(obstacle, gap, stamp, published, received):
            self.get_logger().info(f'At rest {gap:.2f} m from the obstacle.')
            self.share()

    def share(self):
        """Write the latest reaction where the CPU monitor picks it up for the display."""
        if self.status_file is None:
            return
        status = {**(self.reaction.result or {}), 'driving': self.reaction.driving}
        try:
            temporary = self.status_file.with_suffix('.tmp')
            temporary.write_text(json.dumps(status))
            temporary.replace(self.status_file)
        except OSError as error:
            self.get_logger().warning(f'Could not share the reaction time: {error}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cpu', type=int, help='Logical CPU for this pipeline and its threads')
    parser.add_argument('--cgroup', type=Path, help='Prepared cgroup v2 directory for this robot')
    parser.add_argument('--cpu-policy', choices=['equal', 'hazard'], default='hazard')
    args, ros_args = parser.parse_known_args()
    if args.cgroup is not None:
        # Moving the process moves all existing threads; future threads inherit the group.
        (args.cgroup / 'cgroup.procs').write_text(str(os.getpid()))
    if args.cpu is not None:
        # New ROS threads inherit this setting. Imports may already have created library
        # threads, so restrict those too; a thread can exit while we enumerate it.
        os.sched_setaffinity(0, {args.cpu})
        for thread in Path('/proc/self/task').iterdir():
            try:
                os.sched_setaffinity(int(thread.name), {args.cpu})
            except ProcessLookupError:
                pass
    rclpy.init(args=ros_args)
    node = Pipeline(args.cgroup, args.cpu_policy)
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        # Ctrl-C arrives twice, from the terminal and again from the CPU monitor; ignore the
        # repeat so it doesn't interrupt the shutdown.
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        node.destroy_node()
        rclpy.try_shutdown()


if __name__ == '__main__':
    main()
