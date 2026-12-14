"""Tests for the statistical-sample orchestrator (`./qflex statistical-sample`).

The phase commands are monkeypatched so no real QEMU/Flexus runs: the fakes just reproduce the side effects
the orchestrator depends on (result writes NEXT_SAMPLE_SIZE per node; train and cleanup are no-ops)."""
import os

from commands.statistical_sample import StatisticalSampleCommand
from commands.functional_warming import FunctionalWarming
from commands.partition import PartitionCommand, CleanPartitionCommand
from commands.run_partition import RunPartitionCommand
from commands.result import RunResultCommand, TrainCommand, NEXT_SAMPLE_SIZE_FILE


def _leaves(ctx):
    return list(ctx.sub_experiments) if ctx.has_sub_experiments() else [ctx]


def _patch_phases(monkeypatch, next_by_iteration):
    """Fake the phases. `next_by_iteration` is a list (one per iteration) of {node_number: NEXT_SAMPLE_SIZE}
    dicts that the fake result step writes."""
    state = {"iter": 0, "sample_sizes_seen": [], "trained": 0, "cleaned": 0}

    def fake_fw(self, *a, **k):
        state["sample_sizes_seen"].append(self.experiment_context.sample_size)
        return True

    def fake_noop(self, *a, **k):
        return True

    def fake_result(self, *a, **k):
        nxt = next_by_iteration[state["iter"]]
        for leaf in _leaves(self.experiment_context):
            folder = leaf.get_experiment_folder_address()
            with open(f"{folder}/{NEXT_SAMPLE_SIZE_FILE}", "w") as f:
                f.write(str(nxt[leaf.node_number]))
            open(f"{folder}/RunResultCommand.log", "w").close()
        state["iter"] += 1
        return True

    def fake_train(self, *a, **k):
        state["trained"] += 1
        return True

    def fake_clean(self, *a, **k):
        state["cleaned"] += 1
        return True

    monkeypatch.setattr(FunctionalWarming, "execute", fake_fw)
    monkeypatch.setattr(PartitionCommand, "execute", fake_noop)
    monkeypatch.setattr(RunPartitionCommand, "execute", fake_noop)
    monkeypatch.setattr(CleanPartitionCommand, "execute", fake_clean)
    monkeypatch.setattr(RunResultCommand, "execute", fake_result)
    monkeypatch.setattr(TrainCommand, "execute", fake_train)
    return state


def test_grows_to_next_sample_size_and_converges(monkeypatch, multi_context):
    """Starts at the YAML sample size; iterates at the max NEXT_SAMPLE_SIZE across nodes (training and cleaning
    in between) until every node's NEXT <= current."""
    s0 = multi_context.sample_size
    # iter1: node1 needs 97 (> s0) -> next=97; iter2: both <= 97 -> converge.
    state = _patch_phases(monkeypatch, [{0: 53, 1: 97}, {0: 97, 1: 89}])

    ok = StatisticalSampleCommand(experiment_context=multi_context, max_iterations=10).execute()

    assert ok is True
    assert state["sample_sizes_seen"] == [s0, 97]
    assert state["trained"] == 1 and state["cleaned"] == 1   # only between iterations, not after convergence
    for leaf in _leaves(multi_context):
        folder = leaf.get_experiment_folder_address()
        assert os.path.exists(f"{folder}/RunResultCommand_{s0}.log")          # per-iteration log preserved
        assert os.path.exists(f"{folder}/{NEXT_SAMPLE_SIZE_FILE}_{s0}")


def test_converges_immediately_when_bound_met(monkeypatch, multi_context):
    s0 = multi_context.sample_size
    state = _patch_phases(monkeypatch, [{0: s0, 1: s0}])

    ok = StatisticalSampleCommand(experiment_context=multi_context, max_iterations=10).execute()

    assert ok is True
    assert state["sample_sizes_seen"] == [s0]
    assert state["trained"] == 0 and state["cleaned"] == 0


def test_max_iterations_guard(monkeypatch, multi_context):
    """Never-converging NEXT_SAMPLE_SIZE stops at the iteration cap."""
    state = _patch_phases(monkeypatch, [{0: 10**6, 1: 10**6}, {0: 10**7, 1: 10**7}, {0: 10**8, 1: 10**8}])

    ok = StatisticalSampleCommand(experiment_context=multi_context, max_iterations=3).execute()

    assert ok is False
    assert state["iter"] == 3


def test_get_ipns_csv_writes_fw_qemu_format_once(multi_context):
    """get_ipns_csv writes the 9-column constant model once (train replaces it later) and links run/core_info.csv to it."""
    leaf = multi_context.sub_experiments[0]
    folder = leaf.get_experiment_folder_address()
    os.makedirs(f"{folder}/cfg", exist_ok=True)
    os.makedirs(f"{folder}/run", exist_ok=True)
    if os.path.exists(f"{folder}/cfg/core_info.csv"):   # the fixture's placeholder for the train preconditions
        os.remove(f"{folder}/cfg/core_info.csv")

    leaf.get_ipns_csv()

    header = open(f"{folder}/cfg/core_info.csv").readline().strip().split(",")
    assert header[:3] == ["host_core_idx", "model_type", "ipns"] and len(header) == 9
    assert os.path.islink(leaf.run_core_info_path())
    with open(f"{folder}/cfg/core_info.csv", "a") as f:
        f.write("# edited by train\n")
    leaf.get_ipns_csv()   # a second call keeps the (trained) file
    assert "# edited by train" in open(leaf.run_core_info_path()).read()


def test_result_command_reports_unmet_bound_without_failing(multi_context):
    """result.py's 255 (bound not met) is reported, not a failed phase: the loop reads NEXT_SAMPLE_SIZE instead."""
    leaf = multi_context.sub_experiments[0]
    cmd = " ".join(RunResultCommand(experiment_context=leaf).cmd())
    assert "collect.py" in cmd and "result.py" in cmd
    assert f"--unit-size {leaf.measurement_ratio} --start-interval {leaf.warming_ratio}" in cmd
    assert "rc -eq 255" in cmd and "exit 0" in cmd
