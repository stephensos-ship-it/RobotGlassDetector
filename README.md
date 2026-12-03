# RobotGlassDetector

This project uses two TIAGo robots in Gazebo to test whether CPU priority improves a
robot's response to an obstacle. Each robot runs its own pipeline, and both pipelines
share one logical CPU with added synthetic work to create contention.

The current setup includes cgroup CPU weights, early hazard checks, CPU monitoring,
reaction-time logging, and repeatable hallway trials. Compare hazard priority with
equal sharing using `cpu_policy:=hazard` or `cpu_policy:=equal`, one trial at a time or
in a batch with `run_suite`, which saves every trial's results to CSV.

## TLDR

### 1. Build / Rebuild

#### Docker

```bash
mac/tiago.sh image
mac/tiago.sh up
mac/tiago.sh shell
```

Open the desktop link printed. Inside of the shell:

```bash
colcon build --symlink-install --packages-select contention_scheduler contention_world
source install/setup.bash
```

#### Already-built native Ubuntu/Jazzy workspace:

```bash
cd /home/andrew/Programming/ROS2/RobotGlassDetector/tiago_jazzy_ws
source /opt/ros/jazzy/setup.bash
source install/setup.bash
colcon build --symlink-install --packages-select contention_scheduler contention_world
source install/setup.bash
```

### 2. Choose one CPU for both runs

In the same sourced shell:

```bash
PIPELINE_CPU=$(python3 -c 'import os; print(min(os.sched_getaffinity(0)))')
```

### 3. Run with equal sharing

```bash
ros2 launch contention_world trial.launch.py \
  scenario:=obstacle hallway:=1 \
  cpu:="$PIPELINE_CPU" cpu_policy:=equal
```

### 4. Run with hazard priority

```bash
ros2 launch contention_world trial.launch.py \
  scenario:=obstacle hallway:=1 \
  cpu:="$PIPELINE_CPU" cpu_policy:=hazard
```

### 5. Or run both policies many times and save the results

```bash
ros2 run contention_world run_suite --cpu "$PIPELINE_CPU"
```

This runs 20 trials and writes CSV files and charts to `results/`; add, for example,
`--loads 0 8 16 19` to sweep the competition or `--box-ahead 0.6 --speeds 0.6` for a
tighter stop. See
[batches of trials](tiago_jazzy_ws/src/contention_world/README.md#batches-of-trials).

## Getting started

- [Ubuntu setup and workspace build](tiago_jazzy_ws/README.md)
- [Mac setup using Docker](mac/README.md)
- [Run the hallway trials](tiago_jazzy_ws/src/contention_world/README.md)
- [Pipeline settings, CPU monitoring, and hazard services](tiago_jazzy_ws/src/contention_scheduler/README.md)

Once the workspace is built and sourced, this starts a trial with an obstacle in
hallway 1:

```bash
ros2 launch contention_world trial.launch.py scenario:=obstacle hallway:=1
```

Each trial starts the simulation and both pipelines, reports PASS or FAIL, and
shuts down when finished.
