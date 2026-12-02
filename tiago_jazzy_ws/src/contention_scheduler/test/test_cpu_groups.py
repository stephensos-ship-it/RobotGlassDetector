"""Opt-in kernel check: run inside a delegated systemd scope, not a fake filesystem."""

import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

from contention_scheduler.cpu_groups import create_groups, remove_groups


@pytest.mark.skipif(os.environ.get('TIAGO_TEST_CGROUPS') != '1',
                    reason='Requires a writable cgroup v2 scope with Delegate=cpu')
def test_kernel_weights_change_cpu_sharing_and_groups_are_removed():
    groups = create_groups(['first', 'second'])
    processes = []
    cpu = min(os.sched_getaffinity(0))
    worker = '''
import os
from pathlib import Path
import sys
os.sched_setaffinity(0, {int(sys.argv[2])})
(Path(sys.argv[1]) / 'cgroup.procs').write_text(str(os.getpid()))
print('ready', flush=True)
while True:
    pass
'''

    def usage(group):
        fields = (group / 'cpu.stat').read_text().split()
        return int(fields[fields.index('usage_usec') + 1])

    def sample():
        before = [usage(group) for group in groups.values()]
        time.sleep(1.5)
        return [usage(group) - value for group, value in zip(groups.values(), before)]

    try:
        for group in groups.values():
            process = subprocess.Popen(
                [sys.executable, '-c', worker, str(group), str(cpu)], stdout=subprocess.PIPE,
                text=True)
            processes.append(process)
            assert process.stdout.readline().strip() == 'ready'
            assert str(process.pid) in (group / 'cgroup.procs').read_text().split()

        first, second = sample()
        assert 0.7 < first / second < 1.4
        (groups['first'] / 'cpu.weight').write_text('1000')
        first, second = sample()
        assert first > 3 * second
        (groups['first'] / 'cpu.weight').write_text('100')
        first, second = sample()
        assert 0.7 < first / second < 1.4
    finally:
        for process in processes:
            process.kill()
            process.wait()
            process.stdout.close()
        remove_groups(groups)
    assert not next(iter(groups.values())).parent.exists()
