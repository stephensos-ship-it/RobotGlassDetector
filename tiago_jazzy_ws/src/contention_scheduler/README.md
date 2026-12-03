# contention_scheduler

Each TIAGo runs its pipeline in a separate Python process. The pipeline reads laser
scans, updates a local map, and sends movement commands. The defaults are 0.3 m/s
while the path is clear and a stop when an obstacle is inside the strip 1 m ahead
of the laser and 0.35 m to either side. A longer lookahead of 2 m in the same strip
raises CPU priority before braking is needed. The robot stays still until a map is available.

## Running the pipelines

For a complete experiment, use the
[trial launch](../contention_world/README.md#repeatable-trials). It starts the world,
both pipelines, and the CPU monitor together.

For a manual run, start the world in one sourced ROS terminal:

```bash
ros2 launch contention_world two_tiagos.launch.py
```

Then start the pipelines in a second sourced terminal:

```bash
ros2 launch contention_scheduler pipelines.launch.py
```

On a Mac, open each terminal with `mac/tiago.sh shell`. Add `robots:=tiago1` to the
pipeline command to run only that robot's pipeline. The other robot stays still.
Run one pipeline launch at a time.

## CPU contention

At startup, the monitor samples CPU usage for one real second and chooses the least
busy logical CPU it is allowed to use. Both pipelines and their threads are pinned
to that CPU for the run. Other programs can still use it. On a Mac, this is a
logical CPU in Docker's Linux VM.

Each pipeline also does 16 ms of synthetic CPU work every 20 ms of real time. This
requests about 80% of one CPU per robot before normal processing, so together they
request more than the shared CPU can provide. The work runs alongside normal
callbacks and continues when Gazebo slows down or pauses. Time spent waiting for
the CPU does not count toward the work budget.

To choose a CPU yourself, add `cpu:=2` to the launch command, replacing `2` with an
available CPU number. Use `cpu:=none` to leave affinity unrestricted.

To change the load, save a parameter file such as `/tmp/load.yaml`:

```yaml
/**:
  ros__parameters:
    speed: 0.3
    stop_distance: 1.0
    hazard_distance: 2.0
    synthetic_load_ms: 5.0
```

Then launch with that file:

```bash
ros2 launch contention_scheduler pipelines.launch.py params_file:=/tmp/load.yaml
```

`synthetic_load_ms` must be finite, at least 0, and less than 20. Set it to `0.0`
to disable the added work. For a baseline without added work or pinning, combine
that setting with `cpu:=none`. Settings are read at startup, so restart the launch
after changing them. Both `cpu` and `params_file` also work with `trial.launch.py`.

Require `0 < stop_distance < hazard_distance <= 3` metres, the local map's reach.

## CPU weights and comparison

Each pipeline belongs to its own cgroup v2 group, with both groups under the same
parent. The default `cpu_policy:=hazard` uses weight 100 when clear and 1000 while
an obstacle is inside the 2 m hazard zone. `cpu_policy:=equal` keeps both weights
at 100. If both robots have hazards, their weights are equal again. Weights affect
relative CPU sharing under contention; they are not CPU percentage limits.

The pipeline checks the hazard zone whenever it updates its map (every 0.02 simulated
seconds), and on `check_hazard` service calls. It writes the weight only when it
changes and logs the change. Priority covers the entire pipeline, including its
synthetic work and ROS threads. A failed cgroup setup or weight write fails the run
instead of silently continuing without the requested scheduling policy.

To compare policies, restart the same obstacle scenario with each policy:

```bash
ros2 launch contention_world trial.launch.py scenario:=obstacle hallway:=1 cpu:=2 cpu_policy:=equal
ros2 launch contention_world trial.launch.py scenario:=obstacle hallway:=1 cpu:=2 cpu_policy:=hazard
```

Replace `2` with an available CPU and use the same CPU, parameters, and scenario
for both runs. `cpu_policy` also works with `pipelines.launch.py`. Keep the default
synthetic load and shared CPU for this comparison. With little CPU contention,
priority may make little difference. Compare repeated runs, especially the real
reaction time; the simulator can introduce variation of its own. To run the
comparison many times and save the results as CSV, use
[`run_suite`](../contention_world/README.md#batches-of-trials).

Reaction timing still starts at the first scan showing an obstacle inside the
**1 m braking zone**, not the earlier priority zone. The interval spent approaching
from 2 m to 1 m is excluded. This lets priority take effect before the measured
scan-to-stop work, while keeping the measurement identical between policies.

On native Linux, the launch file starts the monitor inside a user systemd scope
with `Delegate=cpu`. No root ROS process is needed. The user systemd manager must
have the CPU controller available. Each run creates fresh groups and removes them
after its pipelines exit. To run the monitor module directly, use:

```bash
systemd-run --user --scope --property=Delegate=cpu python3 -m contention_scheduler.cpu_monitor
```

On a Mac, rebuild the Docker image and recreate the container as described in the
[Mac README](../../../mac/README.md#after-updating-the-code). The container prepares
its writable cgroup root and sets `TIAGO_CGROUP_ROOT` so the monitor uses it rather
than systemd. A directly executed `pipelines` process without `--cgroup` is
unmanaged and logs that fact; use the launch files for CPU comparisons.

## CPU readings and reaction times

The monitor prints each pipeline's PID and updates CPU readings about once per
real second. The browser desktop shows the same readings:

- The left side uses total Linux CPU capacity. One fully busy CPU on an eight-CPU
  system is 12.5% of that total.
- The right side shows the selected CPU's total usage and each pipeline's share
  of that CPU. With `cpu:=none`, it shows `Unrestricted`.

Per-robot readings cover only the pipeline processes. System usage also includes
Gazebo and other programs. On a Mac, the totals describe Docker's Linux VM; on
Linux, they come from the host's CPU counters. Stale readings clear from the page.

`reaction.py` measures the time from the first scan showing an obstacle in the
stopping zone to the first stop command. It reports simulated time and real time,
then tracks the distance remaining between the laser and obstacle once the robot
has stopped. The results appear in the terminal and browser header.

Simulated reaction time uses the pipeline's ROS clock, which can lag when the
process is waiting for CPU time. Real reaction time starts at the scan's message
publication timestamp, or receipt time if that timestamp is unavailable. A stop
command marks the end of the reaction measurement; the robot may still be braking.

## Hazard service

Each pipeline provides a `check_hazard` service. With the pipelines running, call
either service from another sourced terminal:

```bash
ros2 service call /tiago1/check_hazard std_srvs/srv/Trigger '{}'
ros2 service call /tiago2/check_hazard std_srvs/srv/Trigger '{}'
```

`success: true` means the check completed. The message is `Hazard detected` or
`Path clear`. Before the first map, it returns `success: false` with
`No scan map available yet`.

The service checks the latest map against the **2 m priority zone** and applies
the CPU policy. Braking uses the same strip but the shorter **1 m stopping zone**.
Neither check validates the map's age. Map updates apply priority without service
calls. The monitor calls both services with a short timeout and shows `Unknown`
when a result is unavailable.

## Code and tests

`pipelines.py` runs one robot's pipeline. `cpu_monitor.py` starts the processes,
collects CPU usage and hazard results, and passes reaction data to the desktop.
`cpu_groups.py` prepares and removes the CPU groups. `config/demo.yaml` holds the
default settings.

For rebuild instructions, see the [workspace README](../../README.md#updating-the-project-packages).
From a built and sourced workspace, run the package checks with:

```bash
colcon test --packages-select contention_scheduler
colcon test-result --verbose
```

The kernel scheduling check is opt-in because it needs a writable delegated scope:

```bash
systemd-run --user --scope --property=Delegate=cpu env TIAGO_TEST_CGROUPS=1 \
  python3 -m pytest src/contention_scheduler/test/test_cpu_groups.py
```

It checks equal sharing, a weight boost, restoration, and group cleanup using real
CPU-bound processes. The regular pipeline tests check early priority, braking,
unchanged reaction timing, and the equal policy.
