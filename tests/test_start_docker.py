import os

from commands.docker import DockerStarter


def _cmd(**kwargs) -> str:
    return " ".join(DockerStarter(mounting_folder="/data/exp", **kwargs).cmd().split())


def test_release_mounts_only_the_mounting_folder():
    cmd = _cmd()
    assert "-v /data/exp:/data/exp" in cmd
    assert "-e QFLEX_WORKING_FOLDER=/data/exp" in cmd
    assert "/home/dev/qflex" not in cmd


def test_debug_mounts_the_checkout_over_the_image_copy():
    assert f"-v {os.getcwd()}:/home/dev/qflex" in _cmd(debug=True)


def test_extra_mounts_repeat_and_default_to_the_host_path(tmp_path):
    cmd = _cmd(extra_mounts=[str(tmp_path), f"{tmp_path}:/scratch"])
    assert f"-v {tmp_path}:{tmp_path}" in cmd
    assert f"-v {tmp_path}:/scratch" in cmd
