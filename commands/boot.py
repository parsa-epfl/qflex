import os
from commands import Executor
from .config import ExperimentContext
from commands.qemu import QemuCommonArgParser

class Boot(Executor):

    def __init__(self, 
                 experiment_context: ExperimentContext):
        self.experiment_context = experiment_context
        self.qemu_common_parser = QemuCommonArgParser(experiment_context, is_boot=True)

    def cmd(self) -> str:

        base_args = self.qemu_common_parser.get_qemu_base_args()
        boot_cmd = f"""
        ./qemu-system-aarch64 \
        {base_args}
        """

        cmds = [f"cd {self.experiment_context.get_experiment_folder_address()}/run"]
        if self.qemu_common_parser.gem5:
            cmds.append(self.machine_yaml_cmd(base_args))
        cmds.append(boot_cmd)
        return cmds

    # Device tree of the booted machine, for gem5 (--gem5 only).
    MACHINE_DTB = "machine.dtb"
    MACHINE_DTS = "machine.dts"
    MACHINE_YAML = "machine.yaml"

    def machine_yaml_cmd(self, base_args: str) -> str:
        """Shell command that writes the device tree of the machine being
        booted to run/machine.{dtb,dts,yaml}.

        gem5 builds its machine from this YAML (QPoints/run_gem5.sh --yaml):
        CPU count and MPIDR affinities, RAM, device addresses. QEMU only
        loads a snapshot on the machine it was booted with, so the YAML of
        the boot is the YAML of every snapshot of this image.

        QEMU is run once with exactly the boot arguments, plus dumpdtb= on
        the -M option: it writes the device tree it generated and exits
        without starting the guest. dtc then converts it; dtc cannot write
        YAML from a DTB directly, hence the DTS step."""
        machine = self.qemu_common_parser.machine
        old = f"-M {machine} "
        if old not in base_args:
            raise RuntimeError(f"'-M {machine}' not found in the QEMU "
                               "arguments: cannot add dumpdtb")
        dump_args = base_args.replace(
            old, f"-M {machine},dumpdtb={self.MACHINE_DTB} ", 1)
        return (f"./qemu-system-aarch64 {dump_args.strip()} "
                f"&& dtc -q -I dtb -O dts -o {self.MACHINE_DTS} {self.MACHINE_DTB} "
                f"&& dtc -q -I dts -O yaml -o {self.MACHINE_YAML} {self.MACHINE_DTS} "
                f"&& echo \"[gem5 profile] machine device tree: $(pwd)/{self.MACHINE_YAML}\" "
                f"|| {{ echo \"ERROR: could not write {self.MACHINE_YAML}\"; exit 1; }}")
