"""One fresh world and pipeline pair per trial; shut everything down when it ends."""

from pathlib import Path

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import (
    DeclareLaunchArgument, EmitEvent, IncludeLaunchDescription, RegisterEventHandler,
)
from launch.event_handlers import OnProcessExit
from launch.events import Shutdown
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node
from launch_ros.parameter_descriptions import ParameterValue


def end_trial(event, context):
    if context.is_shutdown:
        return []
    if event.returncode:
        raise RuntimeError('Trial failed; see the run_trial output above.')
    return [EmitEvent(event=Shutdown(reason='Trial completed'))]


def generate_launch_description():
    world = Path(get_package_share_directory('contention_world'))
    pipelines = Path(get_package_share_directory('contention_scheduler'))
    runner = Node(
        package='contention_world', executable='run_trial', output='screen',
        parameters=[{'use_sim_time': True, 'scenario': LaunchConfiguration('scenario'),
                     'hallway': LaunchConfiguration('hallway'),
                     'trigger_x': ParameterValue(LaunchConfiguration('trigger_x'),
                                                 value_type=float)}],
    )
    return LaunchDescription([
        DeclareLaunchArgument('scenario', default_value='clear', choices=['clear', 'obstacle']),
        DeclareLaunchArgument('hallway', default_value='1', choices=['1', '2']),
        DeclareLaunchArgument('trigger_x', default_value='4.0',
                              description='Robot position (m) that makes its box appear at 6 m'),
        DeclareLaunchArgument('gzclient', default_value='True', choices=['True', 'False']),
        DeclareLaunchArgument('cpu', default_value='auto',
                             description='Shared pipeline CPU: auto, none, or a CPU number'),
        DeclareLaunchArgument('cpu_policy', default_value='hazard', choices=['equal', 'hazard']),
        DeclareLaunchArgument('params_file',
                             default_value=str(pipelines / 'config/demo.yaml'),
                             description='ROS parameter file for both pipelines'),
        IncludeLaunchDescription(
            PythonLaunchDescriptionSource(str(world / 'launch/two_tiagos.launch.py')),
            launch_arguments={'gzclient': LaunchConfiguration('gzclient')}.items(),
        ),
        Node(package='ros_gz_bridge', executable='parameter_bridge', output='screen',
             arguments=['/trial/contacts@ros_gz_interfaces/msg/Contacts[gz.msgs.Contacts']),
        RegisterEventHandler(OnProcessExit(
            target_action=runner, on_exit=end_trial)),
        runner,
        IncludeLaunchDescription(
            PythonLaunchDescriptionSource(str(pipelines / 'launch/pipelines.launch.py')),
            launch_arguments={'cpu': LaunchConfiguration('cpu'),
                              'cpu_policy': LaunchConfiguration('cpu_policy'),
                              'params_file': LaunchConfiguration('params_file')}.items(),
        ),
    ])
