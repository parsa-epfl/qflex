import glob
import os
import re
import sys

from commands import Executor
from .config import ExperimentContext
from .functional_warming import FW_SAMPLE_SIZE_FILE

# Written by result.py in the experiment folder: the sample size that meets the error bound (never smaller than the current one).
NEXT_SAMPLE_SIZE_FILE = "NEXT_SAMPLE_SIZE"
RESULT_UNMET_RC = 255   # result.py's exit code when the sampling error bound is not met


def find_incomplete_results(experiment_folder: str, interval: int) -> list[str]:
    """
    Problems that make the sample smaller than functional warming's sample size: checkpoints that produced no
    result (a failed idx stops its partition), results that stop early, and checkpoints that were never created.
    Empty when every requested checkpoint was simulated to the end.
    """
    run = f"{experiment_folder}/run"
    checkpoints = {}  # index -> partition
    for meta in glob.glob(f"{run}/partition_*/snapshot_*.bxdb-meta"):
        if m := re.fullmatch(r"snapshot_(\d+)\.bxdb-meta", os.path.basename(meta)):
            checkpoints[int(m.group(1))] = os.path.basename(os.path.dirname(meta))
    last_points = {}  # index -> last regular measurement point
    for folder in glob.glob(f"{run}/partition_*/result_*"):
        index = int(os.path.basename(folder).removeprefix("result_"))
        points = [int(m.group(1)) for log in glob.glob(f"{folder}/all.measurement.*.log")
                  if (m := re.fullmatch(r"all\.measurement\.(\d+)\.log", os.path.basename(log))) and int(m.group(1)) % interval == 0]
        last_points[index] = max(points, default=0)

    def where(indices: list[int]) -> str:
        shown = ", ".join(f"{i} ({checkpoints.get(i, '?')})" for i in indices[:10])
        return shown + (f" and {len(indices) - 10} more" if len(indices) > 10 else "")

    problems = []
    if os.path.isfile(f"{run}/{FW_SAMPLE_SIZE_FILE}"):
        requested = int(open(f"{run}/{FW_SAMPLE_SIZE_FILE}").read())
        if len(checkpoints) != requested:
            problems.append(f"functional warming was asked for {requested} checkpoints, the partitions hold {len(checkpoints)} "
                            f"(see run/fp_gen_speed/ for the functional warming logs)")
    missing = sorted(set(checkpoints) - set(last_points))
    if missing:
        problems.append(f"{len(missing)} checkpoints have no result: {where(missing)}")
    expected = max(last_points.values(), default=0)
    short = sorted(i for i, last in last_points.items() if last < expected)
    if short:
        problems.append(f"{len(short)} results stop before cycle {expected}: {where(short)}")
    return problems


def read_next_sample_size(leaf: ExperimentContext) -> int:
    path = f"{leaf.get_experiment_folder_address()}/{NEXT_SAMPLE_SIZE_FILE}"
    if not os.path.exists(path):
        raise RuntimeError(f"{NEXT_SAMPLE_SIZE_FILE} not found at {path}; did the result step run?")
    with open(path) as f:
        return int(f.read().strip())


def backup_and_replace_core_info(new_core_info: str) -> list[str]:
    """
    Shell steps that back up cfg/core_info.csv with a timestamp and replace it with new_core_info.
    run/core_info.csv is a symlink to cfg/core_info.csv, so it picks up the new content directly.
    """
    return [
        f"test -f {new_core_info}",
        'backup="./cfg/core_info.csv.$(date +%Y%m%d_%H%M%S)"',
        'cp ./cfg/core_info.csv "$backup"',
        'echo "backed up cfg/core_info.csv to $backup"',
        f"cp {new_core_info} ./cfg/core_info.csv",
        "ln -sfn ../cfg/core_info.csv ./run/core_info.csv",
        f"echo replaced cfg/core_info.csv with {new_core_info}",
        "cat ./cfg/core_info.csv",
    ]


def measured_unit(exp: ExperimentContext) -> tuple[int, int]:
    """(start interval, interval count) of the measurement window in units of stat_interval_cycles."""
    if exp.full_timing:   # one mean over every dumped window after the detailed-warming prefix
        points = len(glob.glob(f"{exp.get_experiment_folder_address()}/run/partition_0/result_0/all.measurement.0*.log"))
        return exp.warming_ratio, points - exp.warming_ratio
    return exp.warming_ratio, exp.measurement_ratio


def window_flags(exp: ExperimentContext) -> str:
    """result.py / compare.py flags selecting the measurement window, core groups and error bound of an experiment."""
    start, count = measured_unit(exp)
    core_groups_arg = f'--core-groups "{exp.workload.core_groups_arg()}"' if exp.workload.core_groups_arg() else ""
    return f"--unit-size {count} --start-interval {start} --interval {exp.stat_interval_cycles} {core_groups_arg} --error {exp.acceptable_error}"


class RunResultCommand(Executor):
    """
    Collects the detailed simulation results into timing.csv (collect.py) and analyzes the sampling error of
    every measured core group (result.py): writes NEXT_SAMPLE_SIZE in the experiment folder. The measured unit is
    the `measurement_ratio` intervals after the `warming_ratio` warming intervals of run-partition.
    An unmet error bound is reported, not treated as a failed phase (the CLI exits 255, see `qflex result`).
    Does not modify core_info.csv; use `train` for that.
    """

    def __init__(self, experiment_context: ExperimentContext, allow_incomplete: bool = False):
        self.experiment_context = experiment_context
        self.allow_incomplete = allow_incomplete

    def cmd(self) -> str | list[str]:
        exp = self.experiment_context
        # Fully-phantom node ran no detailed model, so it has no result_<idx>/measurement output to aggregate.
        if exp.all_phantom_cores:
            return [f'echo "[result] skipping fully-phantom node {exp.node_number} (no measurement output)"']
        # Preconditions are checked at run time (not __init__) so the executor can be constructed for a group
        # context where leaf artifacts don't exist yet.
        folder = exp.get_experiment_folder_address()
        for script in ("result.py", "collect.py"):
            assert os.path.exists(f"{folder}/{script}"), f"Error: {script} not found. Make sure initialization command has been run."
        assert os.path.exists(f"{folder}/run/partition_0"), "Error: no partitions found. Make sure the partition and run-partition commands have been run."
        problems = find_incomplete_results(folder, exp.stat_interval_cycles)
        if problems:
            message = ("the sample is incomplete:\n" + "\n".join(f"  - {p}" for p in problems)
                       + f"\nCheck run/partition_<i>/log and err of the partitions listed above, in {folder}/run.")
            if not self.allow_incomplete:
                raise RuntimeError(f"Error: {message}\nFix the failures and run them again, or pass --allow-incomplete to analyze the results anyway.")
            print(f"Warning: {message}", file=sys.stderr)

        return [
            f"cd {folder}",
            # collect.py walks the current folder for result_* directories, so run it in ./run
            "cd ./run",
            f"{sys.executable} ../collect.py",
            "mv ./timing.csv ../timing.csv",
            "cd ..",
            "echo collected detailed simulation results into timing.csv",
            # 255 = bound not met: NEXT_SAMPLE_SIZE is written, the phase itself did its job.
            f"{sys.executable} ./result.py --timing-csv ./timing.csv {window_flags(exp)}; rc=$?; "
            f'if [ $rc -eq {RESULT_UNMET_RC} ]; then echo "[result] sampling error bound not met; next sample size in {NEXT_SAMPLE_SIZE_FILE}"; exit 0; fi; exit $rc',
        ]


class TrainCommand(Executor):
    """
    Trains the IPC model from timing.csv (written by `result`):
      1. per-ASID models -> asid_info.csv, copied to run/asid_info.csv (skipped with a warning when there is not
         enough data)
      2. per-core-group IPC model -> core_info_ipc_model_new.csv, which replaces cfg/core_info.csv (backup kept)
    The training window is the measurement of run-partition: the `measurement_ratio` intervals after `warming_ratio`.
    """

    def __init__(self, experiment_context: ExperimentContext):
        self.experiment_context = experiment_context

    def cmd(self) -> str | list[str]:
        exp = self.experiment_context
        if exp.all_phantom_cores:
            return [f'echo "[train] skipping fully-phantom node {exp.node_number} (no measurement output)"']
        folder = exp.get_experiment_folder_address()
        for script in ("training_model.py", "training_by_asid.py"):
            assert os.path.exists(f"{folder}/{script}"), f"Error: {script} not found. Make sure initialization command has been run."
        assert os.path.exists(f"{folder}/timing.csv"), "Error: timing.csv not found. Make sure result command has been run."
        assert os.path.exists(f"{folder}/cfg/core_info.csv"), "Error: cfg/core_info.csv not found. Make sure initialization command has been run."
        core_groups = exp.workload.core_groups_arg()
        assert core_groups, "Error: the workload has no measured core group to train."
        interval = exp.stat_interval_cycles
        cycle_range = f"{exp.warming_ratio * interval}-{(exp.warming_ratio + exp.measurement_ratio) * interval}"
        return [
            f"cd {folder}",
            f"echo training per-ASID models with cycle range {cycle_range}",
            f"{{ {{ {sys.executable} ./training_by_asid.py ./timing.csv --cycle-range {cycle_range} "
            "&& cp ./asid_info.csv ./run/asid_info.csv "
            "&& echo copied asid_info.csv to run/asid_info.csv; } "
            "|| echo 'WARNING: per-ASID training failed, likely insufficient training data. Keeping the current run/asid_info.csv.'; }",
            f"echo training IPC model with interval index {exp.warming_ratio} and core groups {core_groups}",
            "rm -f ./core_info_ipc_model_new.csv",
            f'{sys.executable} ./training_model.py ./timing.csv {exp.warming_ratio} -c ./cfg/core_info.csv -g "{core_groups}"',
        ] + backup_and_replace_core_info("./core_info_ipc_model_new.csv") + [
            "echo ready for another round of fw and partitioning",
        ]
