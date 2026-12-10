import glob
import os
from commands import Executor
from .config import ExperimentContext

# Files of one checkpoint, as written by functional warming and moved into a partition by partition.py.
CHECKPOINT_GLOBS = ["snapshot_*.bxdb-meta", "snapshot_*.state.zstd", "snapshot_*.uarch", "snapshot_*_in_flight.json"]


def running_partition_pids(experiment_folder: str) -> list[int]:
    """Processes working in a partition of the experiment (a timing run in progress)."""
    partitions = os.path.realpath(f"{experiment_folder}/run") + "/partition_"
    pids = []
    for proc in glob.glob("/proc/[0-9]*"):
        try:
            if os.readlink(f"{proc}/cwd").startswith(partitions):
                pids.append(int(os.path.basename(proc)))
        except OSError:  # the process ended, or belongs to another user
            pass
    return pids


def check_no_partition_running(experiment_folder: str):
    pids = running_partition_pids(experiment_folder)
    if pids:
        raise RuntimeError(f"Error: partitions of {experiment_folder} are still running (pids {' '.join(map(str, pids))}). Stop run-partition first.")


class PartitionCommand(Executor):

    def __init__(self,
                 experiment_context: ExperimentContext):
        self.experiment_context = experiment_context

    @property
    def partition_count(self) -> int:
        return self.experiment_context.partition_count

    @property
    def experiment_folder(self) -> str:
        return self.experiment_context.get_experiment_folder_address()

    def clean_partition_command(self):
        # Besides the partitions and checkpoint files, reset the bxdb database for the next functional warming:
        # drop the B-tree index built by run-partition (with it, bxdb would open the database in B-tree mode
        # instead of appending to chunks.log), then purge every snapshot after the base one (id 0).
        run = f"{self.experiment_folder}/run"
        return f"""rm -rf {run}/partition_* {run}/snapshot_*.bxdb-meta {run}/snapshot_*.state.zstd {run}/snapshot_*.uarch {run}/snapshot_*_in_flight.json && \
        rm -f {run}/*.bxdb/index.bxdb && \
        for db in {run}/*.bxdb; do if [ -f "$db/chunks.log" ]; then {self.experiment_folder}/bin/bxdb purge 0 "$db"; fi; done
        """

    def cmd(self) -> str:
        # Preconditions checked at run time (not __init__) so the executor can be
        # constructed for a group context whose leaf folders aren't materialised yet.
        # TODO potential problem that the potential script is created at the init_warm stage change later
        assert os.path.exists(f"{self.experiment_folder}/scripts/run_flexus.sh"), "Error: run_flexus.sh not found. Please run the init_warm command first to generate necessary scripts."
        if not os.path.exists(f"{self.experiment_folder}/partition.py"):
            raise FileNotFoundError(f"Error: partition.py not found in {self.experiment_folder}. Make sure init_warm command has been run.")

        # TODO add run_flexus.sh to scripts folder
        # TODO get rid of partition at some point and move run_flexus.sh in our python commands
        # TODO seperate creating partitions and running partitions
        if os.path.exists(f"{self.experiment_folder}/run/partition_0"):
            print("============== PARTITION ALREADY EXISTS ==============")
            print("Error: Partitions already exist. Please remove all existing partitions before creating new ones (and rerun fw).")
            print("If you want to remove previous partitions, you can run the following:")
            print(f"{self.clean_partition_command()}")
            print("If you'd rather just unpartition (keep the checkpoints, e.g. to partition them differently), run:")
            print("./qflex unpartition -c <yaml>")
            raise FileExistsError("Partitions already exist.")
        # A multi-fidelity phantom node has plain qemu checkpoints only (no worm .uarch / .mem /
        # Flexus configs), so tell partition.py to skip those. The uniform phantom node keeps the
        # worm plugin (warm-zero), so it has the normal checkpoint layout — partition it like the
        # master, no --phantom.
        exp = self.experiment_context
        phantom = " --phantom" if (exp.all_phantom_cores and exp.multi_modal) else ""
        return [
            f"cd {self.experiment_folder}",
            f"{self.experiment_folder}/partition.py {self.partition_count}{phantom}",
        ]


class CleanPartitionCommand(PartitionCommand):

    def __init__(self, experiment_context: ExperimentContext):
        self.experiment_context = experiment_context

    def cmd(self):
        check_no_partition_running(self.experiment_folder)
        return [
            f"echo running '{self.clean_partition_command()}'",
            self.clean_partition_command(),
            "echo removed partitions successfully",
        ]


class UnPartitionCommand(PartitionCommand):

    def __init__(self, experiment_context: ExperimentContext, force: bool = False):
        self.experiment_context = experiment_context
        self.force = force

    def cmd(self):
        check_no_partition_running(self.experiment_folder)
        run = f"{self.experiment_folder}/run"
        results = glob.glob(f"{run}/partition_*/result_*")
        if results and not self.force:
            raise RuntimeError(f"Error: the partitions hold {len(results)} simulation results (result_*), which unpartition deletes. "
                               "Run `./qflex result` first if you need them, then rerun with --force.")
        # Only the checkpoint files move back (the partitions' links and results are dropped with the folders).
        moves = " ".join(f"{run}/partition_*/{g}" for g in CHECKPOINT_GLOBS)
        return [
            f"echo running 'mv {moves} {run}'",
            f"for f in {moves}; do if [ -e \"$f\" ]; then mv \"$f\" {run}/ || exit 1; fi; done",
            f"echo running 'rm -rf {run}/partition_*'",
            f"rm -rf {run}/partition_*",
            "echo unpartitioned successfully",
        ]
