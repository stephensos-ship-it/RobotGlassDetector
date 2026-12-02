# TIAGo workspace

This workspace runs TIAGo with ROS 2 Jazzy and Gazebo Harmonic on Ubuntu 24.04.
For a Mac, use the [Docker setup](../mac/README.md).

## Ubuntu setup

Install ROS 2 Jazzy using the
[ROS installation instructions](https://docs.ros.org/en/jazzy/Installation/Ubuntu-Install-Debs.html).
Once the ROS package repository is configured, install the tools below:

```bash
sudo apt update
sudo apt install ros-jazzy-desktop ros-jazzy-ros-gz ros-jazzy-gz-ros2-control \
  python3-colcon-common-extensions python3-vcstool python3-rosdep git build-essential
source /opt/ros/jazzy/setup.bash
```

Run `sudo rosdep init` once if rosdep has not already been initialized on this
machine. Then, from the repository root:

```bash
cd tiago_jazzy_ws
./setup.sh --cmake-args -DCMAKE_BUILD_TYPE=Release
source install/setup.bash
```

The setup script downloads the pinned sources, applies the compatibility fixes,
installs dependencies, and builds the workspace. Each machine needs its own build;
build the workspace again rather than copying `build/` or `install/` from another
machine. Source `install/setup.bash` in each terminal used for ROS commands.

## Running the simulation

For the two-robot experiment, follow the
[hallway trial instructions](src/contention_world/README.md). The trial launch starts
the world, both pipelines, and the CPU monitor together.

For a single robot with navigation, Gazebo, and RViz:

```bash
ros2 launch tiago_gazebo tiago_gazebo.launch.py \
  is_public_sim:=True navigation:=True moveit:=False tuck_arm:=False \
  gzclient:=True rviz:=True
```

Use `gzclient:=False rviz:=False` instead to run without the windows.

## Updating the project packages

After changing the pipeline or trial code, rebuild from this workspace directory:

```bash
colcon build --symlink-install --packages-select contention_scheduler contention_world
source install/setup.bash
```

Restart any running trials or pipelines to use the changes.

## Source bundle

`source_bundle/` contains the pinned source revisions, compatibility patches, and
local simulator packages. These are needed to rebuild the simulator on another
machine. `./setup.sh --sources-only` prepares those sources without building.

If you change the imported simulator sources, update the bundle from this directory:

```bash
python3 tools/source_bundle.py export
```

Changes to `contention_scheduler` and `contention_world` are tracked directly in
this repository and do not need a bundle export.

## Credits and licenses

The simulator is based on PAL Robotics' TIAGo packages and the Tiago-Harmonic
community's Jazzy port. The port's contributors include Juan Carlos Manzanares
Serrano, Francisco Martín Rico, and Juan Sebastián Cely Gutiérrez. It also uses
MoveIt, ROS 2, Nav2, ros2_control, and Gazebo / ros_gz from their respective
contributors.

The workspace's [Apache-2.0 license](LICENSE) covers the new port integration code.
Upstream code and assets keep their original licenses and notices, which are
included in the source bundle and imported sources.
