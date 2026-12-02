"""Start one pipeline process per robot and report actual Linux CPU usage.

Each pipeline logs its own reaction times; the monitor passes the latest one per robot on to
the browser desktop alongside the CPU readings and each robot's check_hazard service result.
"""

import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from time import sleep, time

import rclpy
from std_srvs.srv import Trigger

from contention_scheduler.cpu_groups import create_groups, remove_groups

STATUS_FILE = Path(os.environ.get('TIAGO_CPU_STATUS_FILE', '/tmp/tiago-cpu-usage.json'))


def reaction_file(name):
    """Where a robot's pipeline writes its latest reaction (see reaction.py)."""
    return STATUS_FILE.with_name(f'tiago-reaction-{name}.json')


def read_reaction(name):
    """The robot's latest reaction, or None before its pipeline has written one."""
    try:
        return json.loads(reaction_file(name).read_text())
    except (OSError, ValueError):
        return None


def publish_usage(system, robots, hazards, reactions, cpu):
    """Share the latest sample with the browser desktop, replacing it atomically."""
    try:
        temporary = STATUS_FILE.with_suffix('.tmp')
        temporary.write_text(json.dumps({
            'time': time(), 'system': system, 'robots': robots, 'hazards': hazards,
            'reactions': reactions, 'cpu': cpu,
        }))
        temporary.replace(STATUS_FILE)
    except OSError as error:
        print(f'Could not update the desktop CPU display: {error}', file=sys.stderr)


def check_hazards(node, clients):
    """Ask each robot's service; unavailable results stay Unknown."""
    hazards = {}
    for name, client in clients.items():
        hazards[name] = 'Unknown'
        if not client.service_is_ready():
            continue

        future = client.call_async(Trigger.Request())
        rclpy.spin_until_future_complete(node, future, timeout_sec=0.2)
        if not future.done():
            client.remove_pending_request(future)
            continue

        if future.exception() is None:
            response = future.result()
            if response.success:
                hazards[name] = response.message
    return hazards


def system_ticks():
    """Return total and idle ticks across all CPUs; guest time is already included."""
    with open('/proc/stat') as stream:
        ticks = [int(value) for value in stream.readline().split()[1:9]]
    return sum(ticks), ticks[3] + ticks[4]  # idle plus I/O wait


def cpu_ticks():
    """Return total and idle ticks for each logical CPU, excluding guest double-counting."""
    readings = {}
    with open('/proc/stat') as stream:
        for line in stream:
            fields = line.split()
            if fields and fields[0].startswith('cpu') and fields[0][3:].isdigit():
                ticks = [int(value) for value in fields[1:9]]
                readings[int(fields[0][3:])] = (sum(ticks), ticks[3] + ticks[4])
    return readings


def select_cpu(selection):
    """Choose once from the CPUs this process may use; 'none' leaves affinity unchanged."""
    if selection == 'none':
        return None
    allowed = os.sched_getaffinity(0)
    if selection != 'auto':
        try:
            cpu = int(selection)
        except ValueError:
            raise ValueError('CPU must be auto, none, or a logical CPU number.') from None
        if cpu not in allowed:
            raise ValueError(f'CPU {cpu} is unavailable; allowed CPUs: {sorted(allowed)}')
        return cpu

    before = cpu_ticks()
    sleep(1)  # Measure recent usage before starting either pipeline.
    after = cpu_ticks()
    candidates = allowed & before.keys() & after.keys() & os.sched_getaffinity(0)
    if not candidates:
        raise ValueError('No allowed CPUs have usage counters in /proc/stat.')

    def usage(cpu):
        total = after[cpu][0] - before[cpu][0]
        idle = after[cpu][1] - before[cpu][1]
        return 1 - idle / total if total > 0 else 1.0

    return min(candidates, key=lambda cpu: (usage(cpu), cpu))


def process_ticks(pid):
    """Read user + kernel CPU time for a process, including its threads."""
    # The process name is parenthesized and may itself contain spaces or ')'.
    fields = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
    return int(fields[11]) + int(fields[12])  # fields 14 and 15 of /proc/PID/stat


def stop(signum, frame):
    raise KeyboardInterrupt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--robots', default='tiago1 tiago2', help='Space-separated robot names')
    parser.add_argument('--params-file', help='ROS parameter file for each pipeline')
    parser.add_argument('--cpu', default='auto',
                        help='Shared pipeline CPU: auto (least busy), none, or a CPU number')
    parser.add_argument('--cpu-policy', default='hazard', choices=['equal', 'hazard'],
                        help='Equal CPU weights, or boost a robot inside its hazard zone')
    args = parser.parse_args()
    names = args.robots.split()
    if not names or len(names) != len(set(names)):
        parser.error('Provide at least one robot name, without duplicates.')

    rclpy.init(args=[])
    node = rclpy.create_node('cpu_monitor')
    clients = {name: node.create_client(Trigger, f'/{name}/check_hazard') for name in names}
    signal.signal(signal.SIGTERM, stop)
    processes = {}
    groups = {}
    try:
        try:
            cpu = select_cpu(args.cpu)
        except ValueError as error:
            parser.error(str(error))
        print('Pipeline CPU: unrestricted' if cpu is None else
              f'Shared pipeline CPU: {cpu} (fixed for this run)', flush=True)
        try:
            groups = create_groups(names)
        except (OSError, RuntimeError) as error:
            print(f'Cannot prepare CPU cgroups: {error}. Use pipelines.launch.py on Linux '
                  'or the cgroup-enabled Mac container; see the package README.', file=sys.stderr)
            return 1
        print(f'CPU policy: {args.cpu_policy}', flush=True)
        for name in names:
            try:
                reaction_file(name).unlink(missing_ok=True)  # not a previous run's reaction
            except OSError as error:
                print(f'Could not clear an old reaction for {name}: {error}', file=sys.stderr)
            command = [sys.executable, '-m', 'contention_scheduler.pipelines',
                       '--cgroup', str(groups[name]), '--cpu-policy', args.cpu_policy]
            if cpu is not None:
                command += ['--cpu', str(cpu)]
            command += [
                '--ros-args', '-r', f'__ns:=/{name}', '-p', 'use_sim_time:=true',
                '-p', f'status_file:={reaction_file(name)}',
            ]
            if args.params_file:
                command += ['--params-file', args.params_file]
            processes[name] = subprocess.Popen(command)
            print(f'{name} pipeline PID: {processes[name].pid}', flush=True)

        print('Actual CPU usage (% of total Linux CPU capacity); robots = pipeline processes.',
              flush=True)
        pinned_before = cpu is not None and all(
            os.sched_getaffinity(p.pid) == {cpu} for p in processes.values())
        total_before, idle_before = system_ticks()
        cpu_before = cpu_ticks().get(cpu) if cpu is not None else None
        before = {name: process_ticks(p.pid) for name, p in processes.items()}
        while True:
            sleep(1)  # wall time, independent of Gazebo's simulation clock
            for name, process in processes.items():
                if process.poll() is not None:
                    print(f'{name} pipeline exited ({process.returncode}).', file=sys.stderr)
                    return 1
            pinned_current = cpu is not None and all(
                os.sched_getaffinity(p.pid) == {cpu} for p in processes.values())
            total, idle = system_ticks()
            cpu_current = cpu_ticks().get(cpu) if cpu is not None else None
            current = {name: process_ticks(p.pid) for name, p in processes.items()}
            elapsed = total - total_before
            if elapsed > 0:
                system_usage = 100 * (1 - (idle - idle_before) / elapsed)
                robot_usage = {name: 100 * (current[name] - before[name]) / elapsed
                               for name in names}
                # Every pipeline thread is pinned, so its process CPU time is all on this
                # CPU. Use this CPU's elapsed ticks as the denominator for the right panel.
                selected_cpu = None
                if cpu is not None:
                    selected_cpu = {'id': cpu, 'total': None, 'robots': {}}
                    if cpu_before is not None and cpu_current is not None:
                        cpu_elapsed = cpu_current[0] - cpu_before[0]
                        if cpu_elapsed > 0:
                            selected_cpu['total'] = 100 * (
                                1 - (cpu_current[1] - cpu_before[1]) / cpu_elapsed)
                            # The first interval may include imports before main() pins
                            # the processes. Only attribute fully pinned intervals here.
                            if pinned_before and pinned_current:
                                selected_cpu['robots'] = {
                                    name: 100 * (current[name] - before[name]) / cpu_elapsed
                                    for name in names}
                usage = [f'Total system: {system_usage:.2f}%']
                usage += [f'{name}: {value:.2f}%' for name, value in robot_usage.items()]
                print(' | '.join(usage), flush=True)
                hazards = check_hazards(node, clients)
                publish_usage(system_usage, robot_usage, hazards,
                              {name: read_reaction(name) for name in names}, selected_cpu)
            total_before, idle_before, before = total, idle, current
            cpu_before = cpu_current
            pinned_before = pinned_current
    except KeyboardInterrupt:
        pass
    except (FileNotFoundError, ProcessLookupError):
        print('A pipeline exited while sampling CPU usage.', file=sys.stderr)
        return 1
    finally:
        # Ctrl-C arrives twice, from the terminal and again from ros2 launch; ignore repeats
        # so they don't interrupt the bounded waits below while the pipelines stop.
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        for process in processes.values():
            if process.poll() is None:
                process.send_signal(signal.SIGINT)
        for process in processes.values():
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        try:
            remove_groups(groups)
        except OSError as error:
            print(f'Could not remove pipeline cgroups: {error}', file=sys.stderr)
        node.destroy_node()
        rclpy.try_shutdown()
    return 0


if __name__ == '__main__':
    sys.exit(main())
