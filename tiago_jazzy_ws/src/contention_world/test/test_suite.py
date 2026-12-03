"""The trial suite's bookkeeping: run order, one results row per trial, and the summary."""

import importlib.machinery
import importlib.util
from pathlib import Path

import pytest

path = Path(__file__).resolve().parents[1] / 'scripts/run_suite'
loader = importlib.machinery.SourceFileLoader('run_suite', str(path))
spec = importlib.util.spec_from_loader(loader.name, loader)
assert spec is not None
suite = importlib.util.module_from_spec(spec)
loader.exec_module(suite)


def test_policies_alternate_and_clear_trials_use_one_hallway():
    plan = suite.variants(['obstacle', 'clear'], [1, 2], [16.0], ['equal', 'hazard'], 2)
    assert [(v['scenario'], v['hallway'], v['policy']) for v in plan[:6]] == [
        ('obstacle', 1, 'equal'), ('obstacle', 1, 'hazard'),
        ('obstacle', 2, 'equal'), ('obstacle', 2, 'hazard'),
        ('clear', 1, 'equal'), ('clear', 1, 'hazard'),
    ]
    assert len(plan) == 12 and plan[-1]['repeat'] == 2


def drive(record):
    """A trial as the suite sees it: status messages, the clock, positions, CPU samples."""
    record.clock(0.5)
    record.sample({'time': 105.0, 'system': 99.0})  # before the robots are let go
    record.status('WAITING: holding both robots', wall=100.0)
    record.clock(2.0)
    record.status('RUNNING: obstacle (selected hallway 1)', wall=110.0)
    record.sample({'time': 110.6, 'system': 99.0})  # its second began before RUNNING
    for stamp, core in ((112.0, 40.0), (112.0, 40.0), (113.2, 60.0)):  # read twice: kept once
        record.sample({'time': stamp, 'system': 70.0, 'robots': {'tiago1': 9.0, 'tiago2': 7.0},
                       'cpu': {'id': 3, 'total': 95.0, 'robots': {'tiago1': core, 'tiago2': 35.0}}})
    record.position('tiago1', 4.75)
    record.clock(12.0)
    record.status('PASS: both robots reached their trial stopping conditions', wall=160.0)
    record.sample({'time': 161.0, 'system': 1.0})  # after the result


def test_a_passed_obstacle_trial_becomes_one_row():
    record = suite.TrialRecord()
    drive(record)
    assert record.real_time_factor() == pytest.approx(0.2)  # 10 s sim in 50 s real
    assert len(record.samples) == 2
    reaction = {'reaction_sim': 0.01, 'reaction_real': 0.0152, 'delivery_real': 0.0004,
                'seen_gap': 0.95, 'rest_gap': 0.79, 'driving': False}
    variant = {'repeat': 1, 'scenario': 'obstacle', 'hallway': 1, 'load_ms': 16.0,
               'policy': 'hazard'}
    row = suite.make_row(1, variant, record, reaction, '3', 0, 2, 180.2, 'trial-001.log')
    assert set(row) == set(suite.FIELDS)
    assert row['result'].startswith('PASS') and row['cpu'] == '3' and row['attempts'] == 2
    assert row['reaction_real_ms'] == pytest.approx(15.2)
    assert row['reaction_sim_ms'] == pytest.approx(10.0)
    assert row['rest_gap_m'] == 0.79
    assert row['true_gap_m'] == pytest.approx(5.8 - (4.75 + 0.252))  # box face minus laser
    assert row['cpu_system_pct'] == 70.0 and row['cpu_robot_pct'] == 9.0
    assert row['core_robot_pct'] == 50.0 and row['core_other_pct'] == 35.0


def test_a_trial_that_never_reported_is_a_failure_with_blank_measurements():
    record = suite.TrialRecord()
    variant = {'repeat': 1, 'scenario': 'obstacle', 'hallway': 2, 'load_ms': 0.0,
               'policy': 'equal'}
    row = suite.make_row(2, variant, record, None, '3', None, 1, 900.0, 'trial-002.log')
    assert row['result'].startswith('FAIL: no result')
    assert row['reaction_real_ms'] is None and row['true_gap_m'] is None
    assert row['real_time_factor'] is None and row['cpu_system_pct'] is None
    exited = suite.make_row(3, variant, record, None, '3', 1, 1, 30.0, 'trial-003.log')
    assert exited['result'] == 'FAIL: launch ended with code 1 before the trial reported'


def test_only_a_simulation_that_failed_to_start_is_run_again():
    spawner = '[ERROR] [tiago1.spawner]: Failed to activate controller : joint_state_broadcaster'
    assert suite.startup_failed(spawner, 'FAIL: trial timeout or missing odometry')
    assert suite.startup_failed('', 'FAIL: startup timeout')
    assert not suite.startup_failed(spawner, 'PASS: both robots reached their trial stopping')
    assert not suite.startup_failed('', 'FAIL: collision with a trial wall or box')


def test_summary_averages_the_passed_trials_of_each_variant():
    def row(policy, hallway, result, reaction, true_gap=0.79):
        return {'scenario': 'obstacle', 'load_ms': 16.0, 'policy': policy, 'hallway': hallway,
                'result': result, 'reaction_real_ms': reaction, 'reaction_sim_ms': 10.0,
                'rest_gap_m': 0.8, 'true_gap_m': true_gap, 'real_time_factor': 0.2,
                'core_robot_pct': 50.0}
    rows = [row('equal', 1, 'PASS', 50.0), row('equal', 2, 'PASS', 54.0),
            row('equal', 1, 'FAIL: trial timeout', None, true_gap=4.55),  # never moved
            row('hazard', 1, 'PASS', 15.0)]
    summary = {item['policy']: item for item in suite.summarize(rows)}
    assert summary['equal']['trials'] == 3 and summary['equal']['passed'] == 2
    assert summary['equal']['reaction_real_ms_mean'] == 52.0
    assert summary['equal']['reaction_real_ms_median'] == 52.0
    assert summary['equal']['true_gap_m_mean'] == 0.79
    assert summary['hazard']['reaction_real_ms_mean'] == 15.0


def test_results_go_to_the_repository_from_any_folder_inside_it(tmp_path):
    (tmp_path / '.git').mkdir()
    (tmp_path / 'tiago_jazzy_ws/src').mkdir(parents=True)
    assert suite.repository_root(tmp_path / 'tiago_jazzy_ws/src') == tmp_path


def test_a_load_gets_its_own_copy_of_the_parameter_file(tmp_path):
    pytest.importorskip('yaml')
    defaults = Path(__file__).resolve().parents[2] / 'contention_scheduler/config/demo.yaml'
    copy = suite.write_params(defaults, 8, tmp_path)
    import yaml
    original = yaml.safe_load(defaults.read_text())['/**']['ros__parameters']
    changed = yaml.safe_load(copy.read_text())['/**']['ros__parameters']
    assert changed == {**original, 'synthetic_load_ms': 8.0}


def test_the_commit_is_read_even_without_git(tmp_path, monkeypatch):
    def no_git(*_args, **_kwargs):
        raise OSError('git is not installed')
    monkeypatch.setattr(suite.subprocess, 'run', no_git)
    (tmp_path / '.git/refs/heads').mkdir(parents=True)
    (tmp_path / '.git/HEAD').write_text('ref: refs/heads/two-tiagos\n')
    (tmp_path / '.git/refs/heads/two-tiagos').write_text('c1e0c50abcdef\n')
    assert suite.git_commit(tmp_path) == ('c1e0c50', None)
