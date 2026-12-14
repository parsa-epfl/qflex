"""Tests for the ReportDataMovementCommand (`./qflex report-data-movement`)."""
from .conftest import (
    capture_dry_run_stdout,
    parse_dry_run_blocks,
    assert_two_node_master_first,
)


def test_report_data_movement_two_nodes(multi_context):
    """Per-node leaves master first; result_new.py gets the experiment's window, interval and frequency."""
    from commands.report_data_movement import ReportDataMovementCommand
    with capture_dry_run_stdout() as buf:
        ReportDataMovementCommand(multi_context).execute()
    blocks = parse_dry_run_blocks(buf.getvalue())
    assert_two_node_master_first(blocks, "ReportDataMovementCommand", "ReportDataMovementCommand_node")
    for block, leaf in zip(blocks, multi_context.sub_experiments):
        assert (f"./result_new.py --timing-csv ./timing.csv --index {leaf.warming_ratio} --measure-units {leaf.measurement_ratio}" in block.bash)
        assert f"--interval {leaf.stat_interval_cycles} --freq-ghz {leaf.simulation_context.machine_freq_ghz} --no-plot --no-exit-on-fail" in block.bash
