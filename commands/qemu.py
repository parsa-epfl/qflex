import os
from commands.config import ExperimentContext


def wrap_with_gdb(qemu_invocation: str, use_gdb: bool,
                  interactive_tmux: bool = False) -> str:
    # `set confirm off` replaces the old `yes | gdb` shutdown-prompt workaround:
    # works for non-interactive runs and doesn't flood gdb with "y" when a user
    # Ctrl+Cs inside an interactive tmux pane.
    #
    # `< /dev/null` keeps qemu's stdin off the parent's tty so:
    #   - tcsetattr in a stdio-serial setup (init-warm / fw / run-* / Path A)
    #     returns ENOTTY instead of raising SIGTTOU on a background-pgid'd qemu.
    #   - any gdb-trapped signal (e.g. quit-time SIGSEGV in pdes_comm_send) hits
    #     a (gdb) prompt that reads EOF on /dev/null → gdb exits cleanly →
    #     bash unwinds.
    # Skip the redirect when interactive_tmux is True — Path B routes the tmux
    # pane's pty into qemu's stdin so the user can type into the serial console.
    redirect = "" if interactive_tmux else " < /dev/null"
    if not use_gdb:
        return f"{qemu_invocation}{redirect}"
    return f"gdb -ex 'set confirm off' -ex run --args {qemu_invocation}{redirect}"


# Flexus counts its cycles (the cycles= stop and stats interval of libqflex) on the uncore clock. At the 2 GHz core
# clock (the pre-merge machine) one cycle is 0.5 ns, so 100000 cycles are 50 us: the unit of warming_ratio / measurement_ratio.
UNCORE_FREQ_GHZ = 2.0


def flexus_freq(simulation) -> str:
    """libqflex freq=: the GHz of each simulated core, then of the uncore, e.g. "2:2:1" for 2 cores."""
    return ":".join([f"{simulation.machine_freq_ghz:g}"] * simulation.core_count + [f"{UNCORE_FREQ_GHZ:g}"])


class QemuCommonArgParser:
    # Parallel/PDES qemu binary (FW, load, and a phantom node from FW onward).
    # VanillaQemuArgParser overrides it with the timing binary.
    qemu_binary = "./qemu-system-aarch64"

    def __init__(self,
                 experiment_context: ExperimentContext,
                 use_stdio: bool = True,
                 include_quantum: bool = True):
        # include_quantum=False (boot only): pure emulation needs no PWQ quantum/check_period —
        # drop them for speed; the simulation phases keep the default True.
        self.include_quantum = include_quantum
        self.experiment_context = experiment_context
        self.simulation_context = self.experiment_context.simulation_context
        self.image_address = self.experiment_context.get_local_image_address()
        self.memory_size_mb = self.experiment_context.simulation_context.memory_gb * 1024
        self.cores = self.experiment_context.simulation_context.core_count
        self.double_cores = self.experiment_context.simulation_context.doubled_vcpu
        self.core_coeff = 1
        if self.double_cores:
            self.core_coeff = 2
        # Uniform all-phantom node (multi_modal=False): no real cores to double — every core is
        # phantom, so -smp == core_count (and the worm CORE_COUNT must match). Guarded so normal
        # and multi-fidelity runs are untouched.
        assert not (self.double_cores and self.experiment_context.all_phantom_cores), "Error: double_cores and all_phantom_cores cannot both be true — uniform phantom nodes have no real cores to double."
        if self.experiment_context.all_phantom_cores and not self.experiment_context.multi_modal:
            self.core_coeff = 1

        self.use_stdio = use_stdio
        self.node_number = self.experiment_context.node_number


    
        
        self.cd_rom = ''
        self.use_cd_rom = self.simulation_context.use_cd_rom
        if self.use_cd_rom:
            alpine_image_name = 'alpine-virt-3.22.1-aarch64.iso'
            experiment_folder = self.experiment_context.get_experiment_folder_address()
            if not os.path.isfile(f'{experiment_folder}/images/{alpine_image_name}'):
                alpine_url = f'https://dl-cdn.alpinelinux.org/alpine/v3.22/releases/aarch64/{alpine_image_name}'
                os.system(f'wget {alpine_url} -O {experiment_folder}/images/{alpine_image_name}')
            self.cd_rom = f'-cdrom {experiment_folder}/images/{alpine_image_name} '
        


    def get_load_vm(self) -> str:
        loadvm = ''
        if self.experiment_context.loadvm_name is not None and len(self.experiment_context.loadvm_name) > 0:
            loadvm = f' -loadvm {self.experiment_context.loadvm_name}'
        return loadvm

    def get_seed_image_arg(self) -> str:
        return f""" -drive if=virtio,file={self.experiment_context.seed_image_address},format=qcow2 """

    def get_base_image_arg(self) -> str:
        return f"""-drive if=virtio,file={self.image_address},format=qcow2 """

    def get_image_arg(self) -> str:
        image_arg = self.get_base_image_arg()
        if len(self.experiment_context.seed_image_name) > 0:
            print(f"Using seed image {self.experiment_context.seed_image_name} at address {self.experiment_context.seed_image_address}")
            image_arg += self.get_seed_image_arg()
        return image_arg
    
    def get_stdio(self):
        if self.use_stdio:
            return " -serial mon:stdio "

        # Non-stdio paths.
        exp = self.experiment_context
        parts = []
        if exp.interaction_script:
            # Path A (scripted boot/load): expose serial on telnet for the expect
            # script AND have qemu mirror everything to qemu_serial.log so the
            # boot/console output survives even when expect dies before it can
            # connect. `-chardev socket` with logfile=... is what lets us do
            # both at once; `-serial telnet:...` shorthand can't.
            log_path = f"{exp.get_experiment_folder_address()}/qemu_serial.log"
            parts.append(
                f"-chardev socket,id=qflex_serial,host=127.0.0.1,"
                f"port={exp.serial_telnet_port},server=on,wait=off,telnet=on,"
                f"logfile={log_path},logappend=on"
            )
            parts.append("-serial chardev:qflex_serial")
        else:
            # Default no-stdio behaviour: log serial to a file, no interactive monitor.
            parts.append("-serial file:serial.log")

        # Suppress the monitor only when it isn't routed to telnet — emitting both
        # `-monitor telnet:...` and `-monitor none` would conflict.
        if not exp.use_telnet_monitor:
            parts.append("-monitor none")

        return " " + " ".join(parts) + " "

    def get_qemu_base_args(self) -> str:

        # TODO REMOVE the hardcoded drive 
        # TODO remove second seed file
        # self.node_number = 1
        # self.image_address = '/mnt/sdb/pooria-multi-node/vanilla-image-node1.img'

        image_arg = self.get_image_arg()
        loadvm = self.get_load_vm()

        telnet_monitor_arg = ''
        # Tmux mode (Path B) reaches the monitor from the same pane via Ctrl-A C
        # on `-serial mon:stdio`, so a separate telnet endpoint is unnecessary.
        # Script mode (Path A) and non-interactive subprocess runs both still need
        # it — expect scripts and external automation can't multiplex via Ctrl-A.
        if (self.experiment_context.use_telnet_monitor
                and not self.experiment_context.interactive_tmux):
            print(f"Using telnet monitor at port {self.experiment_context.telnet_port}")
            # Same chardev-with-logfile pattern as get_stdio() so monitor traffic
            # is preserved on disk for post-mortem inspection.
            log_path = f"{self.experiment_context.get_experiment_folder_address()}/qemu_monitor.log"
            telnet_monitor_arg = (
                f" -chardev socket,id=qflex_monitor,host=127.0.0.1,"
                f"port={self.experiment_context.telnet_port},server=on,wait=off,telnet=on,"
                f"logfile={log_path},logappend=on"
                f" -monitor chardev:qflex_monitor "
            )
        
        
        qemu_args = f""" -M virt,gic-version=max,virtualization=off,secure=off \
        -smp {self.core_coeff * self.cores} \
        -cpu max,pauth=off -m {self.memory_size_mb} \
        -boot order=d,menu=on \
        -bios ./QEMU_EFI.fd \
        {image_arg} \
        -rtc clock=vm \
        {loadvm} \
        {self.cd_rom} \
        {self.simulation_context.qemu_nic} \
        {telnet_monitor_arg} \
        {self.get_stdio()} -nographic -no-reboot """

        # Time discipline (`-quantum` / `-icount`) is part of the qemu cmdline
        # this parser owns. Callers do not — and must not — append their own;
        # they get the right one for this parser's binary type via dispatch.
        qemu_args += self.quantum_args()
        qemu_args += f" {self.experiment_context.extra_qemu_args} "

        print("="*50+"QEMU command arguments:"+"="*50)
        print(qemu_args)
        return qemu_args

    def get_qemu_command(self) -> str:
        """Full gdb-wrapped qemu invocation for this parser's binary. Polymorphic: the base
        emits the parallel binary (used as the load-style command for a phantom node from FW
        onward — no detail plugin), VanillaQemuArgParser emits the timing binary + args."""
        return wrap_with_gdb(
            f"{self.qemu_binary} {self.get_qemu_base_args()}",
            self.experiment_context.use_gdb,
            interactive_tmux=self.experiment_context.interactive_tmux,
        )

    def quantum_args(self) -> str:
        # TODO move this to its own class
        check_period_quantum_coeff = self.simulation_context.check_period_quantum_coeff
        quantum_command = ''
        if not self.include_quantum:
            # No PWQ quantum: plain MTTCG in parallel mode; bare icount (virtual time only,
            # no q=/check_period) in RR — same icount shape the timing binary uses.
            if not self.simulation_context.is_parallel:
                quantum_command = '   -icount shift=0,align=off,sleep=off '
            print("="*50+"Quantum command arguments:"+"="*50)
            print(quantum_command if quantum_command else "(quantum disabled)")
            return quantum_command
        # TODO check why 53 : checked this is a check done to see whether or not we need to do checkpointing, with the assumption being it will usually be way less than the sampling interval
        if self.simulation_context.is_parallel:
            quantum_command = f'   -quantum size={self.simulation_context.quantum_size},check_period={int(self.simulation_context.quantum_size * check_period_quantum_coeff)} '
        else:
            quantum_command = f'   -icount shift=0,align=off,sleep=off,q={self.simulation_context.quantum_size},check_period={int(self.simulation_context.quantum_size * check_period_quantum_coeff)} '

        print("="*50+"Quantum command arguments:"+"="*50)
        print(quantum_command)
        return quantum_command


class VanillaQemuArgParser(QemuCommonArgParser):
    qemu_binary = "../vanilla-qemu-system-aarch64"

    def __init__(self,
                 experiment_context: ExperimentContext,
                 idx: int,
                 total_cycles: int,
                 use_stdio: bool = True,
                 snapshot_name: str = None):
        super().__init__(experiment_context, use_stdio)
        self.idx = idx
        self.total_cycles = total_cycles
        self.snapshot_name = snapshot_name or f"snapshot_{idx}"   # full-timing loads init_warmed instead



    def lib_name(self) -> str:
        return "libsemikraken" if self.double_cores else "libknottykraken"

    def get_load_vm(self):
        return f"""-loadvm {self.snapshot_name},on-demand"""

    def get_base_image_arg(self) -> str:
        return f"""-drive if=virtio,file={self.image_address},format=qcow2,snapshot=on,tmp-snapshot-name={self.snapshot_name} """
    
    def quantum_args(self) -> str:
        return f'   -icount shift=0,align=off,sleep=off '
    
    def get_qemu_base_args(self) -> str:
        # super() already appends self.quantum_args() (overridden above to
        # `-icount …` for the timing binary), so we only add the
        # timing-specific pieces here.
        base_args = super().get_qemu_base_args()
        single_step_command = f""" -singlestep -d nochain """
        log_command = f""" -D "qemu-timing.log" """
        # The plugin records the bx_* statistics and ASID snapshots that collect.py turns into timing.csv for train.
        lib_qflex_command = f""" -plugin ../../lib/libworm_cache.so -libqflex """
        mode_command = f""" mode=timing,lib-path=../../lib/"{self.lib_name()}".so,cfg-path=../../cfg/timing.cfg,cycles={self.total_cycles}:{self.experiment_context.stat_interval_cycles},debug=crit,ckpt-path=./{self.snapshot_name}-flexus,freq={flexus_freq(self.experiment_context.simulation_context)} """

        qemu_args = base_args + \
        single_step_command + \
        log_command + \
        lib_qflex_command + \
        mode_command + \
        f" {self.experiment_context.extra_qemu_args} "
        print("="*50+"QEMU command arguments:"+"="*50)
        print(qemu_args)
        return qemu_args


class PhantomTimingArgParser(VanillaQemuArgParser):
    """Timing-phase parser for a fully-phantom node. Loads the per-idx snapshot with the
    parallel binary (it supports snapvm-external `-loadvm snapshot_N,on-demand`) and parallel
    quantum, with no Flexus — i.e. the plain parallel command (no -singlestep / -libqflex),
    advancing at the phantom IPC. run-idx runs from `partition_<P>/`, so the parallel binary
    is one level up."""
    qemu_binary = "../qemu-system-aarch64"

    # get_base_image_arg / get_load_vm inherited from VanillaQemuArgParser: the per-idx snapshot
    # via snapshot=on,tmp-snapshot-name=snapshot_<idx> + -loadvm snapshot_<idx>,on-demand. The
    # parallel binary now supports tmp-snapshot-name (ported from the timing fork's block layer),
    # so this loads the external checkpoint into a transient overlay (base image untouched).

    def quantum_args(self) -> str:
        # run-idx runs from partition_<P>/, but core_info.csv (the per-core IPC table the RR/icount
        # path needs) lives in run/. Point the binary at it explicitly so it doesn't depend on cwd.
        return QemuCommonArgParser.quantum_args(self).rstrip() + ",ipns_file=../core_info.csv "

    def get_qemu_base_args(self) -> str:
        return QemuCommonArgParser.get_qemu_base_args(self)


class PhantomUniformTimingArgParser(VanillaQemuArgParser):
    """Uniform-path timing parser for an all-phantom node (multi_modal=False): the SAME vanilla
    binary + libqflex + per-idx snapshot load as the master, only the Flexus target differs —
    libphantomkraken (PhantomCPU only, all cores phantom). -smp is already un-doubled via the
    base parser's all_phantom_cores/not multi_modal guard."""

    def lib_name(self) -> str:
        return "libphantomkraken"
        


        










