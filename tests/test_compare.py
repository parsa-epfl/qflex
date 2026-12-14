"""Tests for the CompareCommand (`./qflex compare`)."""
from .conftest import (
    capture_dry_run_stdout,
    parse_dry_run_blocks,
    assert_two_node_master_first,
)


def test_compare_two_nodes(multi_context):
    """Compare against one baseline: per-node leaves master first; node N pairs with the baseline's node N and
    reuses result's window flags."""
    from commands.compare import CompareCommand
    from commands.result import window_flags
    with capture_dry_run_stdout() as buf:
        CompareCommand(multi_context, [multi_context]).execute()
    blocks = parse_dry_run_blocks(buf.getvalue())
    assert_two_node_master_first(blocks, "CompareCommand", "CompareCommand_node")
    for block, leaf in zip(blocks, multi_context.sub_experiments):
        folder = leaf.get_experiment_folder_address()
        assert f"./compare.py pair {folder}/timing.csv {folder}/timing.csv {window_flags(leaf)};" in block.bash
        assert "--simultaneous" not in block.bash


def test_compare_chain_simultaneous(multi_context):
    """Two baselines make a chain; compare_simultaneous adds the Bonferroni flag."""
    from commands.compare import CompareCommand
    with capture_dry_run_stdout() as buf:
        CompareCommand(multi_context, [multi_context, multi_context], simultaneous=True).execute()
    blocks = parse_dry_run_blocks(buf.getvalue())
    assert all("./compare.py chain " in b.bash and " --simultaneous;" in b.bash for b in blocks)
