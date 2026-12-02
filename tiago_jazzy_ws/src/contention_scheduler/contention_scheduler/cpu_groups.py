"""Small cgroup v2 setup for the pipeline processes; no CPU quotas or thread groups."""

import os
from pathlib import Path

NORMAL_WEIGHT = 100
HAZARD_WEIGHT = 1000


def create_groups(names):
    """Use a delegated scope on Linux, or the container's prepared cgroup root."""
    configured = os.environ.get('TIAGO_CGROUP_ROOT')
    if configured:
        root = Path(configured)
    else:
        membership = Path('/proc/self/cgroup').read_text().splitlines()
        relative = next((line[3:] for line in membership if line.startswith('0::')), None)
        if relative is None:
            raise RuntimeError('cgroup v2 is required')
        root = Path('/sys/fs/cgroup') / relative.lstrip('/')
        # The launch file puts only this monitor in a delegated systemd scope.
        # A parent distributing CPU to children must have no processes of its own.
        manager = root / 'manager'
        manager.mkdir(exist_ok=True)
        (manager / 'cgroup.procs').write_text(str(os.getpid()))

    if 'cpu' not in (root / 'cgroup.controllers').read_text().split():
        raise RuntimeError(f'CPU controller is not delegated to {root}')
    (root / 'cgroup.subtree_control').write_text('+cpu')
    run = root / f'pipelines-{os.getpid()}'
    run.mkdir()
    groups = {}
    try:
        (run / 'cgroup.subtree_control').write_text('+cpu')
        for index, name in enumerate(names):
            group = run / f'robot-{index + 1}'
            group.mkdir()
            groups[name] = group
            (group / 'cpu.weight').write_text(str(NORMAL_WEIGHT))
    except OSError:
        for group in groups.values():
            group.rmdir()
        run.rmdir()
        raise
    return groups


def remove_groups(groups):
    """Call after the pipeline processes and their threads have exited."""
    if groups:
        for group in groups.values():
            group.rmdir()
        group.parent.rmdir()
