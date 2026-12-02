# RobotGlassDetector

This project uses two TIAGo robots in Gazebo to test whether CPU priority improves a
robot's response to an obstacle. Each robot runs its own pipeline, and both pipelines
share one logical CPU with added synthetic work to create contention.

The current setup includes CPU monitoring, hazard checks, reaction-time logging,
and repeatable hallway trials. Automatic CPU-weight adjustment using cgroups and a
batch testing suite with combined CSV output are still planned.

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
