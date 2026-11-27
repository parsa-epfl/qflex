"""The machine knobs (commands/machine.py) reach the three rendered configs and the libqflex freq unchanged:
E1 (defaults) and E2 (parity `machine:` block) must render byte-identical to the cfg those runs used."""
import filecmp
import os

import pytest

from commands.machine import Machine
from commands.qemu import flexus_freq
from commands.jinja_loaders.wormloader import WormConfigLoader
from commands.jinja_loaders.timing_cfg_loader import TimingLoader
from commands.jinja_loaders.flexus_checkpoint_cfg_loader import FlexusCheckpointConfigLoader
from dep_injection.builder import build_experiment_context

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


@pytest.mark.parametrize("yaml,fixture,freq", [
    ("conf/MS/compare-main/ms-e2e-mainval.yaml", "main", "2:1"),
    ("conf/MS/compare-main/ms-e2e-parity.yaml", "parity", "2:2"),
])
def test_render_matches_recorded_cfg(tmp_path, monkeypatch, yaml, fixture, freq):
    monkeypatch.chdir(REPO)
    ctx = build_experiment_context(yaml, cmd_name="initialize",
                                   component_overrides={"experiment_context": {"working_folder": str(tmp_path)}})
    os.makedirs(f"{ctx.get_experiment_folder_address()}/cfg")
    for loader in (WormConfigLoader, FlexusCheckpointConfigLoader, TimingLoader):
        out = loader(ctx).load_parameters()
        expected = f"{REPO}/tests/fixtures/machine/{fixture}/{os.path.basename(out)}"
        assert filecmp.cmp(out, expected, shallow=False), out
    assert flexus_freq(ctx.simulation_context) == freq


def test_machine_from_cli_only_given_keys():
    assert Machine.from_cli("uarch_rob=140, sms_prefetching=false") == {"uarch_rob": 140, "sms_prefetching": False}


def test_machine_cli_override_merges_over_yaml(monkeypatch):
    monkeypatch.chdir(REPO)
    ctx = build_experiment_context("conf/MS/compare-main/ms-e2e-parity.yaml",
                                   component_overrides={"experiment_context": {"machine": Machine.from_cli("uarch_rob=256")}})
    m = ctx.simulation_context.machine
    assert (m.uarch_rob, m.uarch_sb, m.uarch_legacy_timing) == (256, 12, 1)   # CLI key wins, parity siblings stay
