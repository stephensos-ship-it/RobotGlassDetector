# contention_scheduler

Each TIAGo runs its pipeline in a separate Python process. The pipeline reads laser
scans, updates a local map, and sends movement commands. The defaults are 0.3 m/s
while the path is clear and a stop when an obstacle is inside the strip 1 m ahead
of the laser and 0.35 m to either side. The robot stays still until a map is available.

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

These settings control workload and affinity. Automatic CPU-weight adjustment
based on hazards is still planned.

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

The service uses the same hazard test as braking and checks the latest available
map. It does not check the map's age or change CPU allocation. Braking continues
without service calls. The monitor calls both services with a short timeout and
shows `Unknown` when a result is unavailable.

## Code and tests

`pipelines.py` runs one robot's pipeline. `cpu_monitor.py` starts the processes,
collects CPU usage and hazard results, and passes reaction data to the desktop.
`config/demo.yaml` holds the default settings.

For rebuild instructions, see the [workspace README](../../README.md#updating-the-project-packages).
From a built and sourced workspace, run the package checks with:

```bash
colcon test --packages-select contention_scheduler
colcon test-result --verbose
```
