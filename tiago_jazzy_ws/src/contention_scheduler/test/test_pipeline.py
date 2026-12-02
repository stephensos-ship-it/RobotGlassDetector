"""Drive the pipeline node with made-up scans: it brakes for an obstacle and times it."""

import json
import math
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import pytest
import rclpy
from rclpy.clock import ClockType
from rclpy.parameter import Parameter
from sensor_msgs.msg import LaserScan
from std_srvs.srv import Trigger

from contention_scheduler.pipelines import Pipeline


def scan_of_wall(node, distance):
    """A scan of a flat wall straight across the robot's path, `distance` m ahead."""
    scan = LaserScan()
    scan.header.stamp = node.get_clock().now().to_msg()
    scan.angle_min, scan.angle_increment = -0.5, 0.01
    scan.range_min, scan.range_max = 0.05, 25.0
    scan.ranges = [distance / math.cos(scan.angle_min + i * scan.angle_increment)
                   for i in range(101)]
    return scan


@pytest.fixture
def pipeline(tmp_path, monkeypatch, request):
    status_file = tmp_path / 'reaction.json'
    load_ms = getattr(request, 'param', 0.0)
    rclpy.init(args=['--ros-args', '-p', f'status_file:={status_file}',
                     '-p', f'synthetic_load_ms:={load_ms}'])
    node = Pipeline()
    sent = []
    monkeypatch.setattr(node.cmd_vel, 'publish', sent.append)
    try:
        yield node, sent, status_file
    finally:
        node.destroy_node()
        rclpy.shutdown()


def step(node, scan, info):
    """One scan through all three steps, in order."""
    node.filter(scan, info)
    node.map()
    node.control()


def test_zero_load_creates_no_synthetic_timer(pipeline):
    node, _, _ = pipeline
    assert all(timer.clock.clock_type != ClockType.STEADY_TIME for timer in node.timers)


def test_priority_precedes_braking_and_restores_when_clear(pipeline, tmp_path):
    node, sent, _ = pipeline
    weight_file = tmp_path / 'cpu.weight'
    weight_file.write_text('100')
    node.cpu_weight_file = weight_file
    step(node, scan_of_wall(node, 3.0), {})

    # The early hazard raises priority, but does not start the reaction measurement.
    step(node, scan_of_wall(node, 1.5), {})
    assert weight_file.read_text() == '1000'
    assert sent[-1].linear.x == node.speed
    assert node.reaction.sighting is None
    response = node.check_hazard(Trigger.Request(), Trigger.Response())
    assert response.success and response.message == 'Hazard detected'

    step(node, scan_of_wall(node, 0.8), {})
    assert sent[-1].linear.x == 0.0
    assert node.reaction.result['seen_gap'] == pytest.approx(0.8)
    assert weight_file.read_text() == '1000'

    step(node, scan_of_wall(node, 3.0), {})
    assert weight_file.read_text() == '100'
    assert node.check_hazard(None, Trigger.Response()).message == 'Path clear'


def test_equal_policy_still_detects_hazards_and_brakes(pipeline, tmp_path):
    node, sent, _ = pipeline
    weight_file = tmp_path / 'cpu.weight'
    weight_file.write_text('100')
    node.cpu_weight_file = weight_file
    node.hazard_weight = 100
    step(node, scan_of_wall(node, 3.0), {})
    step(node, scan_of_wall(node, 1.5), {})
    assert node.check_hazard(None, Trigger.Response()).message == 'Hazard detected'
    assert sent[-1].linear.x == node.speed
    assert weight_file.read_text() == '100'
    step(node, scan_of_wall(node, 0.8), {})
    assert sent[-1].linear.x == 0.0
    assert node.reaction.result is not None
    assert weight_file.read_text() == '100'


def test_weight_write_failure_is_not_silently_ignored(pipeline, tmp_path):
    node, _, _ = pipeline
    node.cpu_weight_file = tmp_path / 'missing' / 'cpu.weight'
    node.cells = {(15, 0)}
    with pytest.raises(OSError):
        node.check_hazard(None, Trigger.Response())
    assert node.cpu_weight == 100


@pytest.mark.parametrize('pipeline', [5.0], indirect=True)
def test_synthetic_load_consumes_cpu_even_with_simulation_paused(pipeline):
    node, _, _ = pipeline
    node.set_parameters([Parameter('use_sim_time', value=True)])
    timer = next(timer for timer in node.timers if timer.clock.clock_type == ClockType.STEADY_TIME)
    burn = timer.callback
    consumed = []

    def measure():
        before = time.thread_time_ns()
        burn()
        consumed.append(time.thread_time_ns() - before)

    timer.callback = measure
    deadline = time.monotonic() + 2.0
    while not consumed and time.monotonic() < deadline:
        rclpy.spin_once(node, timeout_sec=0.05)
    assert consumed and consumed[0] >= 5_000_000
    assert node.get_clock().now().nanoseconds == 0  # no /clock publisher


@pytest.mark.parametrize('load_ms', [-1.0, 20.0])
def test_invalid_synthetic_load_is_rejected(load_ms):
    rclpy.init(args=['--ros-args', '-p', f'synthetic_load_ms:={load_ms}'])
    try:
        with pytest.raises(ValueError, match='synthetic_load_ms'):
            Pipeline()
    finally:
        rclpy.try_shutdown()


def test_pipeline_pins_existing_library_threads_and_ros_threads(tmp_path):
    cpu = min(os.sched_getaffinity(0))
    log = tmp_path / 'pipeline.log'
    with log.open('w') as output:
        process = subprocess.Popen(
            [sys.executable, '-m', 'contention_scheduler.pipelines', '--cpu', str(cpu),
             '--ros-args', '-r', '__ns:=/affinity_test'],
            stdout=output, stderr=subprocess.STDOUT,
            env={**os.environ, 'ROS_LOG_DIR': str(tmp_path)},
        )
        try:
            deadline = time.monotonic() + 5.0
            while 'Synthetic load:' not in log.read_text() and time.monotonic() < deadline:
                assert process.poll() is None, log.read_text()
                time.sleep(0.05)
            assert 'Synthetic load:' in log.read_text(), log.read_text()
            for thread in Path(f'/proc/{process.pid}/task').iterdir():
                try:
                    assert os.sched_getaffinity(int(thread.name)) == {cpu}
                except ProcessLookupError:
                    pass  # a short-lived library thread finished
        finally:
            process.send_signal(signal.SIGINT)
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
    assert process.returncode == 0, log.read_text()


def test_pipeline_brakes_and_times_its_reaction(pipeline):
    node, sent, status_file = pipeline

    node.control()
    assert sent[-1].linear.x == 0.0  # no map yet: stay still
    assert not status_file.exists()  # and that is not a reaction

    step(node, scan_of_wall(node, 3.0), {})  # path clear; no publish time from the middleware
    assert sent[-1].linear.x == pytest.approx(0.3)
    assert json.loads(status_file.read_text()) == {'driving': True}

    step(node, scan_of_wall(node, 0.8), {'source_timestamp': time.time_ns()})
    assert sent[-1].linear.x == 0.0
    status = json.loads(status_file.read_text())
    assert status['driving'] is False
    assert 0.0 <= status['reaction_sim'] < 1.0
    assert 0.0 <= status['delivery_real'] <= status['reaction_real'] < 1.0
    assert status['seen_gap'] == pytest.approx(0.8)
    assert status['rest_gap'] is None

    step(node, scan_of_wall(node, 0.795), {})  # the reference for coming to rest
    time.sleep(0.6)  # scans are stamped from the system clock here; pass the settling time
    step(node, scan_of_wall(node, 0.795), {})
    assert json.loads(status_file.read_text())['rest_gap'] == pytest.approx(0.795)

    # Under 5 cm the laser reads nothing (its minimum range) and the nearest map cell isn't in
    # the stopping zone, so the controller drives on: an existing blind spot. The page keeps
    # the last reaction and says the robot is driving.
    step(node, scan_of_wall(node, 0.04), {})
    status = json.loads(status_file.read_text())
    assert sent[-1].linear.x == pytest.approx(0.3)
    assert status['driving'] is True and status['rest_gap'] == pytest.approx(0.795)
