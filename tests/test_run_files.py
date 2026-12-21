import pytest

import commands.config as cfg


def test_run_files_fall_back_to_the_image_outputs(monkeypatch):
    present = {"/opt/qflex/fw-qemu-saved/build/qemu-system-aarch64", "/opt/qflex/bxdb/target/release/bxdb"}
    monkeypatch.setattr(cfg.os.path, "exists", lambda p: p in present)
    assert cfg.find_run_file("qemu-system-aarch64") == "/opt/qflex/fw-qemu-saved/build/qemu-system-aarch64"
    assert cfg.find_bxdb_cli() == "/opt/qflex/bxdb/target/release/bxdb"


def test_checkout_builds_win_over_the_image(monkeypatch):
    present = {"./fw-qemu-saved/build/qemu-system-aarch64", "/opt/qflex/fw-qemu-saved/build/qemu-system-aarch64"}
    monkeypatch.setattr(cfg.os.path, "exists", lambda p: p in present)
    assert cfg.find_run_file("qemu-system-aarch64") == "./fw-qemu-saved/build/qemu-system-aarch64"


def test_raw_build_dirs_are_not_consulted(monkeypatch):
    present = {"./fw-qemu/build/qemu-system-aarch64", "/opt/qflex/fw-qemu-saved/build/qemu-system-aarch64"}
    monkeypatch.setattr(cfg.os.path, "exists", lambda p: p in present)
    assert cfg.find_run_file("qemu-system-aarch64") == "/opt/qflex/fw-qemu-saved/build/qemu-system-aarch64"


def test_missing_everywhere_names_the_recipe(monkeypatch):
    monkeypatch.setattr(cfg.os.path, "exists", lambda p: False)
    with pytest.raises(FileNotFoundError, match="make fw-qemu-build"):
        cfg.find_run_file("qemu-system-aarch64")
