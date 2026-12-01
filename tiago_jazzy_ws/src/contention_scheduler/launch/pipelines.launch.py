"""Start a separate pipeline process per robot and print actual CPU usage."""

from pathlib import Path
import sys

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, ExecuteProcess
from launch.substitutions import LaunchConfiguration


def generate_launch_description():
    settings = Path(get_package_share_directory('contention_scheduler')) / 'config' / 'demo.yaml'
    return LaunchDescription([
        DeclareLaunchArgument(
            'robots', default_value='tiago1 tiago2',
            description='Robots to control and monitor, separated by spaces',
        ),
        DeclareLaunchArgument(
            'cpu', default_value='auto',
            description='Shared pipeline CPU: auto (least busy), none, or a logical CPU number',
        ),
        DeclareLaunchArgument(
            'params_file', default_value=str(settings),
            description='ROS parameter file for both pipelines, including synthetic_load_ms',
        ),
        ExecuteProcess(
            cmd=[
                sys.executable, '-m', 'contention_scheduler.cpu_monitor',
                '--robots', LaunchConfiguration('robots'),
                '--cpu', LaunchConfiguration('cpu'),
                '--params-file', LaunchConfiguration('params_file'),
            ],
            output='screen',
        ),
    ])
