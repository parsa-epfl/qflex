import glob
import os
import shutil

from commands import Executor
from .executer import _is_dry_run
from .config import ExperimentContext
from .functional_warming import FunctionalWarming
from .partition import PartitionCommand, CleanPartitionCommand
from .run_partition import RunPartitionCommand
from .result import RunResultCommand, TrainCommand, NEXT_SAMPLE_SIZE_FILE, read_next_sample_size


class StatisticalSampleCommand(Executor):
    """Automates fw -> partition -> run-partition -> result, growing the sample size until every node's
    sampling error bound is met; between iterations `train` fits the IPC model to the results (cfg/core_info.csv)
    and partition-cleanup drops the checkpoints. Pure automation: it runs the same commands a user would by hand,
    then reads NEXT_SAMPLE_SIZE to decide whether to iterate. Dispatches via execute() (each sub-phase fans out
    across nodes itself), so cmd() is unused — same pattern as RunPartitionCommand."""

    def __init__(self, experiment_context: ExperimentContext, max_iterations: int = 20):
        self.experiment_context = experiment_context
        self.max_iterations = max_iterations

    def cmd(self) -> str:
        raise NotImplementedError("StatisticalSampleCommand orchestrates other phases via execute().")

    def _leaves(self) -> list[ExperimentContext]:
        exp = self.get_experiment()
        return list(exp.sub_experiments) if exp.has_sub_experiments() else [exp]

    def _measured_leaves(self) -> list[ExperimentContext]:
        # Fully-phantom nodes produce no result (no NEXT_SAMPLE_SIZE).
        return [l for l in self._leaves() if not l.all_phantom_cores]

    @staticmethod
    def _run_folder(leaf: ExperimentContext) -> str:
        return f"{leaf.get_experiment_folder_address()}/run"

    def _initial_sample_size(self) -> int:
        """The sample size given via YAML/CLI; multi-node nodes must agree on it."""
        sizes = {leaf.sample_size for leaf in self._leaves()}
        if len(sizes) != 1:
            raise RuntimeError(f"sample_size differs across nodes: {sizes}; set a single value via YAML/CLI.")
        return sizes.pop()

    def _set_sample_size(self, size: int) -> None:
        exp = self.get_experiment()
        exp.sample_size = size
        for sub in exp.sub_experiments:
            sub.sample_size = size

    def _next_sample_size(self) -> int:
        """Largest NEXT_SAMPLE_SIZE across the measured nodes (result.py never suggests shrinking)."""
        return max(read_next_sample_size(leaf) for leaf in self._measured_leaves())

    def _iteration_phases(self) -> list[Executor]:
        """The phases run each iteration, in order. Single source of truth for both execution and the
        per-iteration log snapshot (named by Executor._phase_name)."""
        exp = self.experiment_context
        return [
            FunctionalWarming(exp),
            PartitionCommand(exp),
            RunPartitionCommand(exp),
            RunResultCommand(exp),
        ]

    def _preserve_iteration_outputs(self, size: int) -> None:
        """Copy this iteration's logs/artifacts to *_<size> names before cleanup wipes the partition folders.
        Log names are derived from the phase commands, not hardcoded, so they can't drift from what the executor writes."""
        artifacts = [NEXT_SAMPLE_SIZE_FILE, "timing.csv"]
        for phase in self._iteration_phases() + [TrainCommand(self.experiment_context)]:
            artifacts += [f"{phase._phase_name()}.log", f"{phase._phase_name()}.err"]
        for leaf in self._leaves():
            folder = leaf.get_experiment_folder_address()
            for name in artifacts:
                src = f"{folder}/{name}"
                if os.path.exists(src):
                    base, ext = os.path.splitext(name)
                    shutil.copy(src, f"{folder}/{base}_{size}{ext}")
            for log in glob.glob(f"{self._run_folder(leaf)}/partition_*/*"):
                if os.path.basename(log) in ("log", "err"):
                    part = os.path.basename(os.path.dirname(log))
                    shutil.copy(log, f"{folder}/{part}_{size}.{os.path.basename(log)}")

    def execute(self,
                to_stdio: bool = True,
                run_in_background: bool = False,
                dry_run: bool = False,
                *,
                sentinel_dir: str = None,
                log_path: str = None,
                err_path: str = None,
                log_append: bool = False) -> bool:
        run = lambda phase: phase.execute(to_stdio=to_stdio, run_in_background=run_in_background, dry_run=dry_run)

        if _is_dry_run(dry_run):
            for phase in self._iteration_phases() + [TrainCommand(self.experiment_context)]:
                run(phase)
            return True

        current = self._initial_sample_size()
        print(f"[statistical-sample] starting at sample size {current}")

        for iteration in range(self.max_iterations):
            print(f"[statistical-sample] iteration {iteration + 1}: sample size {current}")
            self._set_sample_size(current)

            # Run the phases exactly as a user would by hand; result writes NEXT_SAMPLE_SIZE per node.
            for phase in self._iteration_phases():
                if not run(phase):
                    raise RuntimeError(f"statistical-sample: phase {phase.__class__.__name__} failed; stopping.")

            nxt = self._next_sample_size()
            if nxt <= current:
                self._preserve_iteration_outputs(current)
                print(f"[statistical-sample] converged: all nodes satisfied at sample size {current}")
                return True
            print(f"[statistical-sample] next sample size: {nxt}")

            # Fit the IPC model to this iteration's results before the next functional warming.
            run(TrainCommand(self.experiment_context))
            self._preserve_iteration_outputs(current)
            run(CleanPartitionCommand(self.experiment_context))
            current = nxt

        print(f"[statistical-sample] hit max_iterations={self.max_iterations} without converging (last size {current}).")
        return False
