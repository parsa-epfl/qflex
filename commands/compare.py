import os
import sys

from commands import Executor
from .config import ExperimentContext
from .result import window_flags, RESULT_UNMET_RC


def measured_leaf(exp: ExperimentContext, node_number: int) -> ExperimentContext:
    """The leaf of `exp` whose timing.csv a node compares against: same node_number, else its only measured node."""
    leaves = [l for l in (exp.sub_experiments or [exp]) if not l.all_phantom_cores]
    same = [l for l in leaves if l.node_number == node_number]
    candidates = same or leaves
    assert len(candidates) == 1, f"compare: {exp.experiment_name} has {len(candidates)} measured nodes to pair with node {node_number}"
    return candidates[0]


class CompareCommand(Executor):
    """
    Compares the average U-IPC of this experiment (the candidate) against one or more baselines from their timing.csv
    (compare.py): one baseline = `pair`, several = `chain` (every consecutive step, the whole chain and each step's
    share), in compare_baselines order. The measurement window and the error bound are the candidate's, as in
    `result`; every experiment must have run `result`. An inadequate estimate (half-width above acceptable_error) is
    reported, not treated as a failed phase.
    """
    NEEDS_PDES_PEER_KILL = False   # no qemu runs here

    def __init__(self, experiment_context: ExperimentContext, baselines: list[ExperimentContext], simultaneous: bool = False):
        self.experiment_context = experiment_context
        self.baselines = baselines
        self.simultaneous = simultaneous

    def cmd(self) -> str | list[str]:
        exp = self.experiment_context
        if exp.all_phantom_cores:
            return [f'echo "[compare] skipping fully-phantom node {exp.node_number} (no measurement output)"']
        assert self.baselines, "compare needs at least one baseline: set compare_baselines in the YAML or pass --compare-baselines <yaml>"
        folder = exp.get_experiment_folder_address()
        assert os.path.exists(f"{folder}/compare.py"), "Error: compare.py not found. Make sure initialization command has been run."
        csvs = [f"{measured_leaf(b, exp.node_number).get_experiment_folder_address()}/timing.csv" for b in self.baselines] + [f"{folder}/timing.csv"]
        for csv in csvs:
            assert os.path.exists(csv), f"Error: {csv} not found. Run result for that experiment first."
        mode = "pair" if len(self.baselines) == 1 else "chain"
        simultaneous = " --simultaneous" if self.simultaneous else ""
        return [
            f"cd {folder}",
            f"{sys.executable} ./compare.py {mode} {' '.join(csvs)} {window_flags(exp)}{simultaneous}; rc=$?; "
            f'if [ $rc -eq {RESULT_UNMET_RC} ]; then echo "[compare] some difference is not estimated within acceptable_error"; exit 0; fi; exit $rc',
        ]
