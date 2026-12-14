import os
import sys

from commands import Executor
from .config import ExperimentContext


class ReportDataMovementCommand(Executor):
    """
    Prints the data-movement report of `generate-test-communication` (result_new.py): the guest's /proc/net/dev and
    /proc/interrupts deltas and, for multi-node, the PDES wire counters, after result_new.py's own U-IPC tables over
    timing.csv. Needs `result` (timing.csv) and `generate-test-communication` (the captures) to have run.
    """
    NEEDS_PDES_PEER_KILL = False   # no qemu runs here

    def __init__(self, experiment_context: ExperimentContext):
        self.experiment_context = experiment_context

    def cmd(self) -> str | list[str]:
        exp = self.experiment_context
        if exp.all_phantom_cores:
            return [f'echo "[report-data-movement] skipping fully-phantom node {exp.node_number} (no measurement output)"']
        folder = exp.get_experiment_folder_address()
        assert os.path.exists(f"{folder}/result_new.py"), "Error: result_new.py not found. Make sure initialization command has been run."
        assert os.path.exists(f"{folder}/timing.csv"), "Error: timing.csv not found. Run result first."
        assert os.path.exists(f"{folder}/netdev_before.txt"), "Error: netdev_before.txt not found. Run generate-test-communication first."
        core_groups_arg = f'--core-groups "{exp.workload.core_groups_arg()}"' if exp.workload.core_groups_arg() else ""
        return [
            f"cd {folder}",
            # the sampling verdict belongs to `result`, so --no-exit-on-fail
            f"{sys.executable} ./result_new.py --timing-csv ./timing.csv --index {exp.warming_ratio} --measure-units {exp.measurement_ratio} "
            f"{core_groups_arg} --error {exp.acceptable_error} --interval {exp.stat_interval_cycles} "
            f"--freq-ghz {exp.simulation_context.machine_freq_ghz} --no-plot --no-exit-on-fail",
        ]
