"""Check Linux CPU accounting and the monitor's process lifecycle."""

import io
import json
from pathlib import Path
import signal
import subprocess
import sys

import pytest
import rclpy
from std_srvs.srv import Trigger

from contention_scheduler import cpu_monitor


def test_system_ticks_do_not_count_guest_time_twice(monkeypatch):
    monkeypatch.setattr('builtins.open', lambda _: io.StringIO(
        'cpu 100 20 30 400 50 6 7 8 60 10\ncpu0 0 0 0 0\n'))
    assert cpu_monitor.system_ticks() == (621, 450)


def test_cpu_ticks_exclude_guest_time_and_non_cpu_lines(monkeypatch):
    monkeypatch.setattr('builtins.open', lambda _: io.StringIO(
        'cpu 100 20 30 400 50 6 7 8 60 10\n'
        'cpu2 100 20 30 400 50 6 7 8 60 10\n'
        'cpu5 10 0 5 80 2 1 1 1 3 0\nctxt 123\n'))
    assert cpu_monitor.cpu_ticks() == {2: (621, 450), 5: (100, 82)}


def test_auto_cpu_uses_recent_utilization_and_only_allowed_cpus(monkeypatch):
    samples = iter([
        {0: (100, 0), 2: (100, 20), 5: (500, 100), 7: (1000, 200)},
        {0: (200, 100), 2: (200, 40), 5: (700, 260), 7: (1100, 280)},
    ])
    monkeypatch.setattr(cpu_monitor.os, 'sched_getaffinity', lambda _: {2, 5, 7})
    monkeypatch.setattr(cpu_monitor, 'cpu_ticks', lambda: next(samples))
    waits = []
    monkeypatch.setattr(cpu_monitor, 'sleep', waits.append)
    # CPU 0 is least busy but disallowed. CPUs 5 and 7 tie; choose the lower number.
    assert cpu_monitor.select_cpu('auto') == 5
    assert waits == [1]


def test_manual_cpu_and_unrestricted_mode_skip_sampling(monkeypatch):
    monkeypatch.setattr(cpu_monitor.os, 'sched_getaffinity', lambda _: {2, 5})
    assert cpu_monitor.select_cpu('none') is None
    assert cpu_monitor.select_cpu('5') == 5
    with pytest.raises(ValueError, match='unavailable'):
        cpu_monitor.select_cpu('0')
    with pytest.raises(ValueError, match='CPU must be'):
        cpu_monitor.select_cpu('invalid')


def test_auto_cpu_without_elapsed_ticks_does_not_divide_by_zero(monkeypatch):
    monkeypatch.setattr(cpu_monitor.os, 'sched_getaffinity', lambda _: {2})
    monkeypatch.setattr(cpu_monitor, 'cpu_ticks', lambda: {2: (100, 80)})
    monkeypatch.setattr(cpu_monitor, 'sleep', lambda _: None)
    assert cpu_monitor.select_cpu('auto') == 2


def test_process_ticks_handle_spaces_and_parentheses_in_names(monkeypatch):
    fields = ['S'] + ['0'] * 10 + ['30', '12', '999', '999']
    monkeypatch.setattr(Path, 'read_text', lambda _: '42 (a process) name) ' + ' '.join(fields))
    assert cpu_monitor.process_ticks(42) == 42  # child CPU fields are excluded


def test_hazard_services_report_each_robot_and_clear_unavailable_results():
    rclpy.init(args=[])
    node = rclpy.create_node('hazard_display_test')
    states: dict[str, str | None] = {'tiago1': 'Hazard detected', 'tiago2': 'Path clear'}

    def respond(name, response):
        response.success = states[name] is not None
        response.message = states[name] or 'No scan map available yet'
        return response

    clients = {}
    try:
        for name in states:
            service = f'/hazard_display_test/{name}/check_hazard'
            node.create_service(Trigger, service,
                                lambda request, response, name=name: respond(name, response))
            clients[name] = node.create_client(Trigger, service)
            assert clients[name].wait_for_service(timeout_sec=5.0)

        clients['missing'] = node.create_client(Trigger, '/hazard_display_test/missing')
        assert cpu_monitor.check_hazards(node, clients) == {
            'tiago1': 'Hazard detected', 'tiago2': 'Path clear', 'missing': 'Unknown',
        }

        states.update(tiago1='Path clear', tiago2='Hazard detected')
        assert cpu_monitor.check_hazards(node, clients) == {
            'tiago1': 'Path clear', 'tiago2': 'Hazard detected', 'missing': 'Unknown',
        }

        states['tiago2'] = None
        assert cpu_monitor.check_hazards(node, clients)['tiago2'] == 'Unknown'
    finally:
        node.destroy_node()
        rclpy.try_shutdown()


@pytest.mark.parametrize('cpu, cpu_readings, pinned_at_start, expected_cpu', [
    (None, None, False, None),
    (7, [(1000, 500), (1400, 600)], True,
     {'id': 7, 'total': 75.0, 'robots': {'tiago1': 25.0, 'tiago2': 50.0}}),
    (7, [(1000, 500), (1400, 600)], False, {'id': 7, 'total': 75.0, 'robots': {}}),
    (7, [(1000, 500), (1000, 500)], True, {'id': 7, 'total': None, 'robots': {}}),
    (7, [None, None], True, {'id': 7, 'total': None, 'robots': {}}),
])
def test_usage_reporting_and_shutdown(
        monkeypatch, capsys, tmp_path, cpu, cpu_readings, pinned_at_start, expected_cpu):
    first = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])
    second = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])
    processes = iter([first, second])
    system = iter([(1000, 500), (2000, 1100)])
    ticks = iter([10, 20, 110, 220])
    sleeps = iter([None, KeyboardInterrupt()])
    status_file = tmp_path / 'cpu-usage.json'
    monkeypatch.setattr(cpu_monitor, 'STATUS_FILE', status_file)
    groups = {name: tmp_path / name for name in ('tiago1', 'tiago2')}
    monkeypatch.setattr(cpu_monitor, 'create_groups', lambda _: groups)
    removed = []
    monkeypatch.setattr(cpu_monitor, 'remove_groups', removed.append)
    stale = tmp_path / 'tiago-reaction-tiago2.json'
    stale.write_text('{"driving": false, "reaction_sim": 9.9}')  # left by an earlier run
    reaction = {'driving': False, 'reaction_sim': 0.2, 'reaction_real': 0.9, 'rest_gap': 0.8}

    def sleep(_):
        result = next(sleeps)
        if isinstance(result, KeyboardInterrupt):
            raise result
        # tiago1's pipeline reacts; tiago2's has written nothing yet.
        (tmp_path / 'tiago-reaction-tiago1.json').write_text(json.dumps(reaction))

    commands = []

    def popen(command):
        commands.append(command)
        return next(processes)

    monkeypatch.setattr(sys, 'argv', ['cpu_monitor'])
    monkeypatch.setattr(cpu_monitor.subprocess, 'Popen', popen)
    monkeypatch.setattr(cpu_monitor, 'system_ticks', lambda: next(system))
    monkeypatch.setattr(cpu_monitor, 'process_ticks', lambda _: next(ticks))
    monkeypatch.setattr(cpu_monitor, 'sleep', sleep)
    monkeypatch.setattr(cpu_monitor, 'select_cpu', lambda _: cpu)
    readings = iter(cpu_readings or [])
    monkeypatch.setattr(cpu_monitor, 'cpu_ticks', lambda: {cpu: next(readings)})
    affinities = iter([{cpu}] * 4 if pinned_at_start else [{0, cpu}, {cpu}, {cpu}])
    monkeypatch.setattr(cpu_monitor.os, 'sched_getaffinity', lambda _: next(affinities))
    monkeypatch.setattr(cpu_monitor, 'check_hazards', lambda node, clients: {
        'tiago1': 'Hazard detected', 'tiago2': 'Path clear',
    })
    # Restore the handlers after main so this test does not affect the test runner.
    previous_handlers = {number: signal.getsignal(number)
                         for number in (signal.SIGINT, signal.SIGTERM)}
    try:
        assert cpu_monitor.main() == 0
        assert signal.getsignal(signal.SIGINT) == signal.SIG_IGN  # repeats can't interrupt
    finally:
        for number, handler in previous_handlers.items():
            signal.signal(number, handler)
        for process in [first, second]:
            if process.poll() is None:
                process.kill()
            process.wait()

    output = capsys.readouterr().out
    assert f'tiago1 pipeline PID: {first.pid}' in output
    assert f'tiago2 pipeline PID: {second.pid}' in output
    assert 'Total system: 40.00% | tiago1: 10.00% | tiago2: 20.00%' in output
    sample = json.loads(status_file.read_text())
    assert sample['system'] == 40.0
    assert sample['robots'] == {'tiago1': 10.0, 'tiago2': 20.0}
    assert sample['hazards'] == {'tiago1': 'Hazard detected', 'tiago2': 'Path clear'}
    assert sample['time'] > 0
    assert sample['reactions'] == {'tiago1': reaction, 'tiago2': None}
    assert sample['cpu'] == expected_cpu
    assert not stale.exists()
    assert f'status_file:={tmp_path}/tiago-reaction-tiago1.json' in commands[0]
    for name, command in zip(groups, commands):
        assert command[command.index('--cgroup') + 1] == str(groups[name])
        assert command[command.index('--cpu-policy') + 1] == 'hazard'
        if cpu is None:
            assert '--cpu' not in command
        else:
            assert command[command.index('--cpu') + 1] == str(cpu)
    assert first.returncode is not None and second.returncode is not None
    assert removed == [groups]
