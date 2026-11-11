from typing import Annotated, List, Optional

from pydantic import BaseModel, Field, PrivateAttr
import json
import os
import subprocess
import sys
import pandas


from .workload import Workload, CoreGroup, create_workload
from .nic import NicLink
from .prebuilt import get_prebuilt_folder, load_prebuilt_config, parse_memory_gb

# Memory controller locations (mesh node ids) per supported core count. Flexus and WormCache lay the cores out
# as a mesh numbered row by row: 2 cores 1x2, 4 cores 2x2, 8 cores 2x4, 16 cores 4x4, 32 cores 4x8, 48 cores 8x6
# and 64 cores 8x8 (rows x columns). Up to 4 cores every core has a controller; from 16 cores on there is one
# per 8 cores, in pairs on the left and right edges. Flexus is compiled for a fixed controller count:
# `make kraken` builds a variant per count into kraken_out/mem<N>/ (must match KRAKEN_MEM_COUNTS in the Makefile).
MEMORY_CONTROLLER_POSITIONS = {
    1: "0",
    2: "0,1",
    4: "0,1,2,3",
    8: "0",
    16: "8,15",
    32: "8,15,24,31",
    48: "6,11,24,29,36,41",
    64: "8,15,24,31,32,39,48,55",
}
# Where `make kraken` puts the Flexus simulators (the Docker image keeps them in /home/dev/qflex/kraken_out).
KRAKEN_FOLDERS = ["./kraken_out", "/home/dev/qflex/kraken_out"]
KRAKEN_LIBS = ["libknottykraken.so", "libsemikraken.so", "libphantomkraken.so"]

# Files copied into each experiment's run folder: name in run/ -> (candidate sources, recipe that builds them).
# The Docker image keeps the QEMU builds in ./*-qemu-saved/ (the QEMU sources are not part of the image),
# while a native build leaves them in the submodules; the first existing candidate is used.
RUN_FILES = {
    "qemu-system-aarch64": (["./fw-qemu-saved/build/qemu-system-aarch64", "./fw-qemu/build/qemu-system-aarch64"], "make fw-qemu-build"),
    "vanilla-qemu-system-aarch64": (["./timing-qemu-saved/build/qemu-system-aarch64", "./timing-qemu/build/qemu-system-aarch64"], "make timing-qemu-build MODE=release"),
    "efi-virtio.rom": (["./fw-qemu-saved/pc-bios/efi-virtio.rom", "./fw-qemu/pc-bios/efi-virtio.rom"], "git submodule update --init fw-qemu"),
    "efi-e1000.rom": (["./fw-qemu-saved/pc-bios/efi-e1000.rom", "./fw-qemu/pc-bios/efi-e1000.rom"], "git submodule update --init fw-qemu"),
    "qemu-img": (["./fw-qemu-saved/build/qemu-img", "./fw-qemu/build/qemu-img"], "make fw-qemu-build"),
    "QEMU_EFI.fd": (["./QEMU_EFI.fd"], "git checkout QEMU_EFI.fd"),
    "debug.cfg": (["./debug.cfg"], "git checkout debug.cfg"),
}
# bxdb CLI (built by `make bxdb`): indexes the checkpoint database before the timing runs, purges it on partition-cleanup.
BXDB_CLI = "./bxdb/target/release/bxdb"


def find_run_file(name: str) -> str:
    """Returns the first existing source of RUN_FILES[name], or raises with the recipe that builds it."""
    candidates, recipe = RUN_FILES[name]
    for candidate in candidates:
        if os.path.exists(candidate):
            return candidate
    raise FileNotFoundError(f"Error: {name} not found (looked for {', '.join(candidates)}). Get it with `{recipe}`.")

# TODO double check all the parameters and their descriptions
# TODO check all the variables to match with the variables in templates
# For anyone checking this with old scripts, all worklaod, and core information is combined into the cli, as it's part of the CLI paramers now

def get_images_folder(working_folder: str) -> str:
    """Default images folder: disks created with create-base-image, and prebuilt workloads in prebuilt/<id>."""
    return os.path.join(os.path.abspath(working_folder), "images")


def get_experiment_folder_address(
    working_folder: str,
    experiment_name: str
) -> str:
    # Pure path computation — no filesystem side effects. The folder is
    # materialised by ExperimentContext.set_up_folders() (called from the
    # executor's leaf branch via prepare_for_execution()).
    return os.path.abspath(f'{working_folder}/experiments/{experiment_name}')

# TODO move simulation context to a separate folder
class SimulationContext(BaseModel):
    """
    Context model for holding configuration variables.
    """
    core_count: int = Field(description="Number of CPU cores to use")
    doubled_vcpu: bool = Field(description="Whether to double the core count for the client application or not")
    l2_set: int = Field(description="number of sets in the L2 cache")
    l2_way: int = Field(description="number of ways in the L2 cache")
    directory_set: int = Field(description="number of sets in the directory cache")
    directory_way: int = Field(description="number of ways in the directory cache")
    mem_controller_count: int = Field(description="number of memory controllers")
    mem_controller_positions: str = Field(description="positions of memory controllers")
    memory_gb: int = Field(description="memory size in GB")
    qemu_nic: str = Field(description="type of NIC to use in QEMU, this is in addition to connecting to internet and other nodes that are there by default.")
    quantum_size: int = Field(description="quantum size for the simulator in nanoseconds")
    is_parallel: bool = Field(default=True, description="whether the simulation is parallel or not")
    check_period_quantum_coeff: float = Field(default=53.0, description="Coefficient to determine the check period based on quantum size")
    use_cd_rom: bool = Field(default=False, description="Whether to use a CD-ROM for initial setup.")
    machine_freq_ghz: float = Field(default=2.0, description="Frequency of the simulated cores in GHz, converts IPC to instructions per ns")

def get_qemu_nic_option(network: str) -> str:
    if 'none' == network.strip().lower():
        return "-nic none"
    elif 'user' == network.strip().lower():
        return "-nic user,model=virtio-net-pci"
    else:
        raise ValueError("Unsupported network type. Supported types are 'none' and 'user'.")

def create_simulation_context(
    core_count: int,
    quantum_size: int,
    doubled_vcpu: bool,
    llc_size_per_tile_mb: int,
    is_parallel: bool,
    network: str,
    memory_gb: int,
    check_period_quantum_coeff: float=53.0,
    use_cd_rom: bool=False,
    machine_freq_ghz: float=2.0,
) -> SimulationContext:
    l2_way = 16
    if core_count not in MEMORY_CONTROLLER_POSITIONS:
        raise ValueError(f"Unsupported core count {core_count}. Supported: {', '.join(map(str, MEMORY_CONTROLLER_POSITIONS))}.")
    memory_controller_positions = MEMORY_CONTROLLER_POSITIONS[core_count]
    memory_controller_count = len(memory_controller_positions.split(","))

    network = get_qemu_nic_option(network)
    return SimulationContext(
        core_count=core_count,
        doubled_vcpu=doubled_vcpu,
        l2_set=core_count * llc_size_per_tile_mb * 1024 * 1024 // (64*l2_way),
        l2_way=l2_way,
        directory_set=512 * core_count,
        directory_way=16,
        mem_controller_count=memory_controller_count,
        mem_controller_positions=memory_controller_positions,
        memory_gb=memory_gb,
        qemu_nic=network,
        quantum_size=quantum_size,
        is_parallel=is_parallel,
        check_period_quantum_coeff=check_period_quantum_coeff,
        use_cd_rom=use_cd_rom,
        machine_freq_ghz=machine_freq_ghz,
    )

# IPC-model coefficient columns of core_info.csv, in the order fw-qemu parses them
# (must match bx_coeff_t in fw-qemu/include/sysemu/asid-coeff.h).
CORE_INFO_COEFF_COLUMNS = [
    "bx_private_icache_miss_coeff",
    "bx_private_dcache_miss_coeff",
    "bx_shared_cache_miss_coeff",
    "bx_bp_miss_coeff",
    "bx_drain_store_buffer_coeff",
    "bx_instruction_coeff",
]

class ExperimentContext(BaseModel):
    """
    Context model for holding experiment configuration variables.
    """
    experiment_name: str = Field(description="Name of the experiment")
    # TODO move image name to the workload section
    image_folder: str = Field(description="Folder holding the images; defaults to <working_folder>/images")
    image_name: str = Field(description="Name of the image to use")
    original_image_name: str = Field(default="", description="Optional pristine source image. Single-node only: when image_name doesn't exist yet, it's copied from this. Multi-node bakes per-node copying in (copy_image_for_node / parent_image_name), so this is ignored there.")
    simulation_context: SimulationContext = Field(description="Simulation context containing detailed configuration")
    workload: Workload = Field(description="Workload configuration")
    working_folder: str = Field(default=".", description="Working folder of qflex, holding experiments/ (and images/ unless image_folder is set)")
    use_image_directly: bool = Field(default=False, description="Whether to use the image directly from image folder instead of copying it to experiments folder")
    loadvm_name: str = Field(default="", description="Name of the loadvm to use in QEMU, optional")
    prebuilt_workload: str = Field(default="", description="ID of a prebuilt workload (e.g. 16c/dc) to start the experiment from, see ./qflex image list.")
    use_gdb: bool = Field(default=False, description="Wrap the qemu invocation in `gdb -ex run --args ...`. Defaults to False so leaves run qemu directly and don't depend on gdb's interactive prompt handling on segfault; opt in (e.g. in a debug YAML) when you actually want the gdb wrap.")
    binaries_folder: str = Field(default="", description="Folder holding qemu-system-aarch64 (FW/parallel) and vanilla-qemu-system-aarch64 (timing) that override the ./*-saved/build/ binaries in run/. Written per label by `make stash-build`; empty = use the -saved trees.")
    extra_qemu_args: str = Field(default="", description="Verbatim extra arguments appended to the qemu command line of every phase (e.g. '-d nochain,int' for an interrupt trace). Empty = unchanged cmdline.")
    pdes_nic_opts: str = Field(default="", description="Verbatim options appended to every PDES virtio-net-pci -device clause (e.g. ',ioeventfd=off,tx=timer,x-txtimer=0' to make TX handling virtual-time exact). Empty = unchanged.")
    image_address: str = Field(default="", description="Full address of the image to use. Set up during initialization based on other parameters.")
    # TODO these two variables are a bit overkill, see if it can be simplified later
    copy_image_per_node: bool = Field(default=True, description="Whether to copy+rename the image to a per-node -node<N> file. The factory sets this False on a leaf that brought its own distinct image_name, so that image is used directly instead of being overwritten by the -node<N> copy.")
    parent_image_name: str = Field(default="", description="Parent (group) image_name, stamped onto an own-image leaf by the factory. Used as the source to copy into the leaf's own image_name when that per-node image file doesn't exist yet.")
    seed_image_address: str = Field(default="", description="Full address of the seed image to use. Set up during initialization based on other parameters.")
    all_phantom_cores: bool = Field(default=False, description="If True, this whole node has zero detailed-modeled cores: every core advances at the phantom IPC instead of being warmed/timed. How it's realized depends on multi_modal.")
    multi_modal: bool = Field(default=True, description="Only meaningful when all_phantom_cores. True (default) = multi-fidelity: the phantom node runs a different binary (parallel qemu) with plugins dropped. False = uniform: the phantom node runs the same binary+plugins as every node, with all cores phantom (libphantomkraken in timing, worm warming zero cores in FW).")
    node_number: int = Field(default=-1, description="Node number in multi-node setup, -1 means single node. 0 is the master node.")

    neighbor_node_list: List[int] = Field(default=[], description="List of neighbor node numbers in multi-node setup.")
    latencies_ns_list: List[int] = Field(default=[], description="List of latencies to neighbor nodes in nanoseconds.")
    syncs_list: List[str] = Field(default=[], description="List of sync settings ('true' or 'false') for neighbor nodes.")
    # TODO later we need to revisit if partition and idx are well suited to be part of the exp object
    partition_number: int = Field(default=-1, description="Partition number for this node, used for some qemu options.")
    partition_count: int = Field(default=16, description="Number of partitions the per-sampling-unit checkpoints are split into for parallel timing runs (driven by the `partition` phase). Same value is used downstream by `run-partition` to enumerate partitions.")
    sample_size: int = Field(default=30, description="Number of sampling units the `fw` phase emits checkpoints for. Only the `fw` command consumes this; the timing-phase commands ignore it.")
    save_next_core_info: bool = Field(default=False, description="Whether the `result` phase saves the refined IPC as core_info_<next>.csv (next = max required across nodes, rounded to 50). Default False so a standalone/rerun `result` doesn't accidentally write a new sized file; the statistical-sample loop forces it True.")
    warming_ratio: int = Field(default=2, description="Detailed-warming prefix length within each sampling unit, in units of `stat_interval_cycles`. Consumed by the timing-phase commands `run-partition` / `run-single-partition` / `run-idx`; ignored by every other phase.")
    measurement_ratio: int = Field(default=1, description="Measurement segment length within each sampling unit, in units of `stat_interval_cycles`. Consumed by the timing-phase commands `run-partition` / `run-single-partition` / `run-idx`; ignored by every other phase.")
    stat_interval_cycles: int = Field(default=100000, description="Flexus stats-dump interval in cycles (the `:B` in the libqflex `cycles=A:B` arg) and the unit in which warming_ratio / measurement_ratio are expressed. Timing phase only.")
    idx: int = Field(default=-1, description="Index of the partition to run, used for some qemu options.")
    seed_image_name: str = Field(default='', description="Name of the seed image file to use in multi-node setup.")
    telnet_port: int = Field(default=-1, description="Telnet port for QEMU monitor.")
    use_telnet_monitor: bool = Field(default=False, description="Whether to use telnet monitor for QEMU instead of stdio.")
    serial_telnet_port: int = Field(default=-1, description="Telnet port for QEMU serial console (used by Path A interaction_script). -1 -> auto = 55600 + node_number.")
    interaction_script: str = Field(default="", description="Path to an executable script (expect/bash/python/...) that drives QEMU for boot/load on this leaf. Receives TELNET_SERIAL_PORT, TELNET_MONITOR_PORT, SERIAL_LOG_PATH, EXP_FOLDER, NODE_NUMBER as env vars. Setting this auto-enables monitor-on-telnet and serial-on-telnet for the leaf. A path ending in .j2 is rendered (Jinja) into the experiment's scripts/ folder with the interaction template variables before running.")
    server_cores: str = Field(default="", description="cpuset string for the server workload container, substituted into interaction-script templates as {{ server_cores }}. Set explicitly in YAML/CLI — never computed.")
    client_cores: str = Field(default="", description="cpuset string for the client workload container, substituted into interaction-script templates as {{ client_cores }}. Set explicitly in YAML/CLI — never computed.")
    interactive_tmux: bool = Field(default=False, description="If True, run boot/load in a fresh tmux window (one per leaf). Requires a running tmux server. Other phases ignore this field.")
    start_point: str = Field(default="boot", description="Pipeline phase the `simulate` command starts from. One of: boot, load, initialize, fw, partition, run-partition. Only the `simulate` command consumes this; every other phase ignores it.")
    end_point: str = Field(default="run-partition", description="Pipeline phase the `simulate` command stops at (inclusive). One of: boot, load, initialize, fw, partition, run-partition, result. Defaults to run-partition; set to result to also aggregate. Only the `simulate` command consumes this; every other phase ignores it.")
    acceptable_error: float = Field(default=0.05, description="Acceptable sampling error of the U-IPC estimate that `result` sizes the sample against (0.05 = 5 %).")
    full_timing: bool = Field(default=False, description="Timing as ONE continuous detailed run from init_warmed (no FW sampling units): `simulate` chains boot, load, initialize, full-timing, result; `result` reports one mean over the run.")
    full_timing_cycles: int = Field(default=0, description="Cycle budget of the full-timing run; 0 = the whole population (population_seconds x machine_freq_ghz x 1e9).")
    pdes_net_devs: List[str] = Field(default=[], description="List of network device models (e.g., 'e1000', 'virtio-net-pci') to use for each neighbor node in multi-node setup.")
    nics: List[NicLink] = Field(default=[], description="This node's PDES NICs, index = NIC id: NIC i is wired to NIC nics[i].peer_nic of node nics[i].peer_node. The four legacy lists above mirror it.")
    sub_experiments: List["ExperimentContext"] = Field(default_factory=list, description="Optional sub-experiments. If non-empty, this context is a group node; leaf-level fields are unused and the executor recurses into each sub-experiment.")
    wait_for_nodes: List[int] = Field(default_factory=list, description="Node-numbers whose .started sentinel must exist before this leaf may proceed. Empty for the master. Set to e.g. [0] to wait for the master, or [2] to wait for node 2.")
    experiment_group_name: str = Field(default="", description="Parent group's experiment_name for this leaf; included in PDES shm names so concurrent projects on the same host don't collide. Auto-populated by the factory when sub_experiments is built.")
    parent_experiment_folder: str = Field(default="", description="Parent group's experiment folder address for this leaf; set by the executor at dispatch so the leaf's interaction_script can place cross-node sentinels in the shared group folder. Empty for single-node.")
    _creation_kwargs: dict = PrivateAttr(default_factory=dict)


    def has_sub_experiments(self) -> bool:
        return len(self.sub_experiments) > 0

    def compute_runtime_settings(self):
        """Pure (no filesystem, no shm) part of leaf prep: auto-flip flags and
        auto-compute ports based on user-set fields. Safe to call in dry-run so
        the rendered bash reflects what the real run would use."""
        # Path A (scripted boot/load): the script needs separate telnet endpoints for
        # serial console (guest input/output) and monitor (savevm/quit). Auto-enable
        # both so the user only needs to set interaction_script in YAML.
        if self.interaction_script and not self.use_telnet_monitor:
            print(f"[boot/load] interaction_script={self.interaction_script!r} -> auto-enabling use_telnet_monitor for node {self.node_number}.")
            self.use_telnet_monitor = True

        if self.use_telnet_monitor and self.telnet_port == -1:
            self.telnet_port = 55558
            if self.is_multi_node():
                self.telnet_port += self.node_number

        if self.interaction_script and self.serial_telnet_port == -1:
            self.serial_telnet_port = 55600
            if self.is_multi_node():
                self.serial_telnet_port += self.node_number

    def interaction_template_vars(self) -> dict:
        """Variables available to interaction-script (.j2) templates. Empty string = not provided.
        To add a variable: add a context field and one entry here."""
        return {"server_cores": self.server_cores, "client_cores": self.client_cores}

    def prepare_for_execution(self):
        """One entry point for all leaf-level prep. Called by the executor right before the leaf bash runs.
        Wraps the existing prep functions; do not call these from create_experiment_context."""
        self.compute_runtime_settings()
        self.set_up_folders()
        self.setup_nic_args()
        # After set_up_folders so scripts/ exists; rewrites interaction_script to the rendered path.
        from commands.jinja_loaders.interaction_script_loader import render_interaction_script
        self.interaction_script = render_interaction_script(self)

    def full_timing_total_cycles(self) -> int:
        # workload.population is ns; +1 as in run-idx so the last stats dump lands before Flexus stops.
        return (self.full_timing_cycles or int(self.workload.population * self.simulation_context.machine_freq_ghz)) + 1

    def get_partition_folder(self) -> str:
        if self.partition_number < 0:
            raise ValueError("Partition number is not set for this experiment context.")
        return self.get_experiment_folder_address() + f"/run/partition_{self.partition_number}"

    def is_multi_node(self) -> bool:
        return self.node_number >= 0

    def get_neighbor_count(self) -> int:
        return len(self.neighbor_node_list)

    def is_master_node(self) -> bool:
        return self.node_number == 0

    def get_shm_names(self, recieve: bool) -> List[str]:
        shm_names = []
        # `experiment_group_name` (shared across leaves of the same group) namespaces shm so concurrent projects don't collide on /dev/shm/pdes_*.
        prefix = f"{self.experiment_group_name}_" if self.experiment_group_name else ""
        partition_str = f"part_{self.partition_number}_" if self.partition_number >= 0 else ""
        idx_str = f"idx_{self.idx}_" if self.idx >= 0 else ""
        for i, nic in enumerate(self.nics):
            me, peer = f"{self.node_number}n{i}", f"{nic.peer_node}n{nic.peer_nic}"
            if recieve:
                shm_names.append(f"{prefix}pdes_{peer}_to_{me}"+partition_str+idx_str)
            else:
                shm_names.append(f"{prefix}pdes_{me}_to_{peer}"+partition_str+idx_str)
        return shm_names

    def get_working_folder(self) -> str:
        return self.working_folder

    def get_experiment_folder_address(self) -> str:
        """
        Returns the full path to the experiment folder. Will have subfolders like run, bin, cfg, flags, lib, run, scripts for the specific experiment.
        """
        # TODO add some more document on how the folder structure works and why this is good that these folders get repeated for each experiment as it keeps them isolated and easy to copy and move
        # TODO clean this up later, but done this for when need to make a directory but don't have the full context
        return get_experiment_folder_address(self.get_working_folder(), self.experiment_name)

    def get_group_experiment_folder_address(self) -> str:
        """Group's experiment folder. For a sub-experiment leaf this is the
        parent_experiment_folder populated by the executor at dispatch; for
        a group context itself or single-node it falls back to own folder.
        Mirrors the GROUP_EXP_FOLDER fallback in commands/boot.py / load.py."""
        return self.parent_experiment_folder or self.get_experiment_folder_address()

    def get_local_image_address(self) -> str:
        return self.image_address
    def get_vanila_qemu_build_folder(self) -> str:
        return f'{self.get_experiment_folder_address()}/timing-qemu-saved'
    def get_pflex_qemu_build_folder(self) -> str:
        return f'{self.get_experiment_folder_address()}/fw-qemu-saved'
    

    @property
    def _is_node_level_setup(self) -> bool:
        """True for a node-level context (boot/load/fw); False for a per-partition/idx leaf of the timing
        fan-out. The per-node image is materialised once here — partition/idx leaves all share that one
        file, so they must never (re-)copy it (16 leaves would race the same rsync onto the same target)."""
        return self.partition_number < 0 and self.idx < 0

    def copy_image_for_node(self, image_folder: str, parent_file_name: str):

        file_name_parts = parent_file_name.split('.')

        old_address = f"{image_folder}/{parent_file_name}"

        new_file_name = '.'.join(file_name_parts[:-1]) + f'-node{self.node_number}.' + file_name_parts[-1]
        new_address = f"{image_folder}/{new_file_name}"

        if self._is_node_level_setup and not os.path.exists(new_address):
            print(f"Creating node specific file for node {self.node_number} at {new_address}...")
            os.system(f"rsync -ah --info=progress2 {old_address} {new_address}")

        return new_address, new_file_name

    def get_prebuilt_record_address(self) -> str:
        """config.json of the prebuilt workload the experiment was set up from (absent otherwise)."""
        return f"{self.get_experiment_folder_address()}/run/prebuilt.json"

    def set_up_prebuilt_image(self):
        """
        Sets the experiment up from a prebuilt workload (./qflex image pull). The first command copies the
        disk into run/ (the experiment writes snapshot entries into it) and links the read-only base.zstd;
        the choice is recorded in run/prebuilt.json, so later commands keep using run/root.qcow2 and ignore
        --image-name.
        """
        run = f"{self.get_experiment_folder_address()}/run"
        record = self.get_prebuilt_record_address()
        if os.path.exists(record):
            with open(record) as f:
                config = json.load(f)
            if self.prebuilt_workload and self.prebuilt_workload != config["id"]:
                raise ValueError(f"Error: experiment {self.experiment_name} was set up from prebuilt workload {config['id']}, not {self.prebuilt_workload}.")
            self.prebuilt_workload = config["id"]
            self.validate_prebuilt_config(config)
        else:
            if self.use_image_directly:
                raise ValueError("Error: --prebuilt-workload cannot be combined with --use-image-directly.")
            source = get_prebuilt_folder(self.image_folder, self.prebuilt_workload)
            if not os.path.isfile(f"{source}/config.json"):
                raise FileNotFoundError(f"Error: prebuilt workload {self.prebuilt_workload} not found in {source}. Download it with `./qflex image pull {self.prebuilt_workload} --working-folder {self.working_folder}`.")
            config = load_prebuilt_config(source)
            self.validate_prebuilt_config(config)
            os.makedirs(run, exist_ok=True)
            for file in ["root.qcow2", "base.zstd"]:
                if os.path.lexists(f"{run}/{file}"):
                    raise FileExistsError(f"Error: {run}/{file} already exists; the experiment was already set up from another image. Use a new --experiment-name.")
            print(f"Copying {source}/root.qcow2 to {run}/root.qcow2 ...")
            # The downloaded files are read-only; reflink makes the copy free on filesystems that support it.
            subprocess.run(["cp", "--reflink=auto", f"{source}/root.qcow2", f"{run}/root.qcow2.part"], check=True)
            os.chmod(f"{run}/root.qcow2.part", 0o644)
            os.replace(f"{run}/root.qcow2.part", f"{run}/root.qcow2")
            # base.zstd is only read by -loadvm base, so all experiments share the downloaded file.
            os.symlink(f"{source}/base.zstd", f"{run}/base.zstd")
            with open(record, "w") as f:
                json.dump({"id": self.prebuilt_workload, **config}, f, indent=2)
        self.image_name = "root.qcow2"
        self.image_address = f"{run}/root.qcow2"
        if not self.loadvm_name:
            self.loadvm_name = "base"

    def validate_prebuilt_config(self, config: dict):
        """The base snapshot only restores on the machine it was taken with."""
        sim = self.simulation_context
        cpu_cores = sim.core_count * (2 if sim.doubled_vcpu else 1)
        expected = {
            "core count (--core-count)": (config["measured_core_count"], sim.core_count),
            "vCPU count (--core-count, --doubled-vcpu)": (config["cpu_cores"], cpu_cores),
            "memory (--memory-gb)": (parse_memory_gb(config["memory"]), sim.memory_gb),
            "network (--network)": (get_qemu_nic_option(config["network_card"]), sim.qemu_nic),
        }
        mismatches = [f"  {name}: prebuilt {want}, experiment {got}" for name, (want, got) in expected.items() if want != got]
        if mismatches:
            raise ValueError(
                f"Error: the experiment does not match prebuilt workload {self.prebuilt_workload}:\n" + "\n".join(mismatches)
                + "\nThese settings are read from the workload's config.json: remove --core-count, --doubled-vcpu, --memory-gb and --network."
            )

    def set_up_image(self):

        # A prebuilt workload brings its own disk + base snapshot into run/ (single-node, no per-node copies).
        if self.prebuilt_workload or os.path.exists(self.get_prebuilt_record_address()):
            self.set_up_prebuilt_image()
            return
        self.seed_image_address = f"{self.image_folder}/{self.seed_image_name}"
        if self.use_image_directly:
            self.image_address = f"{self.image_folder}/{self.image_name}"
        else:
            # TODO add some checks for this
            # Check if base image exists in root folder
            # TODO remove this part, too
            raise Exception("Deprecated")
            self.image_address = f"{self.image_folder}/experiments/{self.experiment_name}/{self.image_name}"
            experiment_folder_for_images_exists = os.path.exists(self.get_experiment_folder_address())
            experimage_image_exists = os.path.exists(self.get_local_image_address())

            if not experiment_folder_for_images_exists:
                os.makedirs(self.get_experiment_folder_address(), exist_ok=True)

            if experimage_image_exists:
                print(f"Experiment image {self.get_local_image_address()} already exists.")
                
            else:
                # The following is done as images can get big and this way they can be mounted on storage with more space if needed
                # copy the base image based on the experiment name then link it on experiment folder
                print("Creating experiment folder and copying base image...")
                # create folder in image folder
                if not os.path.exists(f"{self.image_folder}/experiments"):
                    os.makedirs(f"{self.image_folder}/experiments", exist_ok=False)
                os.makedirs(f"{self.image_folder}/experiments/{self.experiment_name}", exist_ok=True)
                print("created folder in images folder for this experiment, copying image...")
                # Copy file to the new folder
                print(f"cp {self.image_folder}/{self.image_name} {self.image_folder}/experiments/{self.experiment_name}/{self.image_name}")
                os.system(f"cp -u {self.image_folder}/{self.image_name} {self.image_folder}/experiments/{self.experiment_name}/{self.image_name}")
                print("copied image, creating symlink...")
                
                # Create a symlink to the new image in the experiment folder
                os.symlink(f"{self.image_folder}/experiments/{self.experiment_name}/{self.image_name}", self.get_local_image_address())
                print(f"Linked image to")
            
        if self.node_number >= 0:
            if self.copy_image_per_node:
                self.image_address, self.image_name = self.copy_image_for_node(self.image_folder, self.image_name)
                if self.seed_image_name is not None and len(self.seed_image_name) > 0:
                    self.seed_image_address, self.seed_image_name = self.copy_image_for_node(self.image_folder, self.seed_image_name)
            else:
                own_path = f"{self.image_folder}/{self.image_name}"
                if self._is_node_level_setup and not os.path.exists(own_path):
                    print(f"Per-node image {own_path} missing; copying parent {self.parent_image_name} into it...")
                    os.system(f"rsync -ah --info=progress2 {self.image_folder}/{self.parent_image_name} {own_path}")
                self.image_address = own_path
        else:
            # Single-node only: seed image_name from an optional pristine original when it doesn't
            # exist yet. Multi-node already bakes copying in above (copy_image_for_node) — not here.
            if self._is_node_level_setup and self.original_image_name and not os.path.exists(self.image_address):
                print(f"Single-node image {self.image_address} missing; copying original {self.original_image_name} into it...")
                os.system(f"cp -u {self.image_folder}/{self.original_image_name} {self.image_address}")

            

    def set_up_folders(self):
        # TODO go through all the files being copied with shanqing

        if not os.path.exists(f"{self.get_working_folder()}/experiments"):
            os.makedirs(f"{self.get_working_folder()}/experiments", exist_ok=False)
        if not os.path.exists(self.get_experiment_folder_address()):
            os.makedirs(self.get_experiment_folder_address(), exist_ok=False)
        if not os.path.exists(f"{self.image_folder}"):
            os.makedirs(f"{self.image_folder}")

        self.set_up_image()


        for subfolder in ["bin", "cfg", "flags", "lib", "run", "scripts", "images"]:
            os.makedirs(f"{self.get_experiment_folder_address()}/{subfolder}", exist_ok=True)
        self.get_ipns_csv()

        if not os.path.exists(f"{self.get_experiment_folder_address()}/run/{self.image_name}"):
            if not os.path.exists(self.get_local_image_address()):
                raise FileNotFoundError(f"Error: Image file {self.get_local_image_address()} not found.")
            # TODO see why sys link could fail here
            # TODO see if we even need this image
            os.system(f"rm -f {self.get_experiment_folder_address()}/run/{self.image_name}")
            os.symlink(self.get_local_image_address(), f"{self.get_experiment_folder_address()}/run/{self.image_name}")

        # Find the built files first, so a missing build fails before anything is copied.
        run_files = {name: find_run_file(name) for name in RUN_FILES}
        if not os.path.exists(BXDB_CLI):
            raise FileNotFoundError(f"Error: bxdb CLI not found at {BXDB_CLI}. Build it with `make bxdb`.")
        kraken_folder = self.get_kraken_folder()

        root_sls = [
           "partition.py",
           "result.py",
           "collect.py",
           "training_model.py",
           "training_by_asid.py",
           "result_new.py"
        ]
        for file in root_sls:
            os.system(f"cp -u ./{file} {self.get_experiment_folder_address()}/{file}")
            print(f"moved {file} to experiment folder")


        # check that both build/qemu-system-aarch64 exists in run folder plus efi-virtio.rom
        # link all of them
        # TODO check if rom and bios files can be linked from fw-qemu-saved when using qemu
        # TODO check why files are being turned into bz2
        
        
        # Read the staged trees the Makefile produces. `make fw-qemu-build`
        # copies fw-qemu/build/ → fw-qemu-saved/build/ and same for
        # qemu → timing-qemu-saved; the docker image build is expected to run those
        # targets so both `-saved/` dirs are present in the image regardless of
        # variant (release/debug, base/worm).
        # (source, target_basename_in_run_folder)
        for basename, src in run_files.items():
            link_address = f"{self.get_experiment_folder_address()}/run/{basename}"
            print(f"copying {src} to {link_address}...")
            # TODO add checks for when cp fails
            os.system(f"cp -u {src} {link_address}")
        os.system(f"cp -u {BXDB_CLI} {self.get_experiment_folder_address()}/bin/bxdb")
        # Explicit binary set wins regardless of mtime, but only when it differs: rewriting a binary that
        # parallel partitions are executing gives them ETXTBSY. A missing file must fail here, not fall back.
        if self.binaries_folder:
            for basename in ("qemu-system-aarch64", "vanilla-qemu-system-aarch64"):
                src = f"{self.binaries_folder}/{basename}"
                assert os.path.exists(src), f"binaries_folder has no {basename}: {src}"
                os.system(f"cmp -s {src} {self.get_experiment_folder_address()}/run/{basename} || cp -f {src} {self.get_experiment_folder_address()}/run/{basename}")
        # TODO turn WormCache address into a parameter
        # WormCache is the FW-only plugin (not used in the timing phase), so materialise it once
        # at node level — timing partition/idx leaves don't need it and must not re-copy it per idx.
        if self._is_node_level_setup:
            if not os.path.exists(f"./WormCache"):
                raise FileNotFoundError("WormCache folder not found in the working directory.")
            worm_dest = f"{self.get_experiment_folder_address()}/lib/WormCache"
            if not os.path.exists(worm_dest):
                os.system(f"cp -r ./WormCache {worm_dest}")
            else:
                # Refresh the plugin source each run so host edits propagate into a reused experiment
                # folder (otherwise the components stay stale while init_warm regenerates parameter.rs,
                # causing const mismatches). Host has no target/, so `/.` overwrites only source files
                # and leaves the per-experiment cargo build cache (target/) intact.
                os.system(f"cp -r ./WormCache/. {worm_dest}/")

        # Copy the Flexus simulators built for the experiment's memory controller count to lib.
        for f in KRAKEN_LIBS:
            # cp -u: refresh when kraken_out has a newer build so a rebuilt lib reaches a REUSED
            # experiment (the old `if not exists` only copied once, leaving a stale .so). -u skips the
            # copy when unchanged — these libs are ~200 MB, so don't re-copy needlessly.
            os.system(f"cp -u {kraken_folder}/{f} {self.get_experiment_folder_address()}/lib/{f}")

    def get_kraken_folder(self) -> str:
        """Folder with the Flexus simulators compiled for this experiment's memory controller count."""
        variant = f"mem{self.simulation_context.mem_controller_count}"
        for folder in KRAKEN_FOLDERS:
            if all(os.path.exists(f"{folder}/{variant}/{lib}") for lib in KRAKEN_LIBS):
                return os.path.abspath(f"{folder}/{variant}")
        raise FileNotFoundError(f"Error: no Flexus simulators ({', '.join(KRAKEN_LIBS)}) for {self.simulation_context.mem_controller_count} memory controllers ({variant}) in {' or '.join(KRAKEN_FOLDERS)}. Build them with `make kraken MODE=release`.")

        
    def shm_clean_up(self):

        shm_recvs = self.get_shm_names(recieve=True)
        shm_sends = self.get_shm_names(recieve=False)
        all_shm_names = shm_recvs + shm_sends

        for shm_name in all_shm_names:
            shm_path = f"/dev/shm/{shm_name}"
            if os.path.exists(shm_path):
                print(f"Removing shared memory file {shm_path}...")
                # Force femove the file
                os.system(f"rm -f {shm_path}")
            # else:
            #     print(f"Shared memory file {shm_path} does not exist, skipping removal.")

    def group_sentinel_clean_up_master(self):
        """Master removes all *.flag sentinels in the group folder. Workload
        expects write these (ms_boot_*.flag, wsv_load_*.flag, etc.) to
        coordinate per-leaf state; they should not persist across runs.
        Non-master nodes and single-node are no-ops since is_master_node()
        returns False for both."""
        if not self.is_master_node():
            return
        import glob
        group_folder = self.get_group_experiment_folder_address()
        for flag_path in glob.glob(os.path.join(group_folder, "*.flag")):
            if os.path.exists(flag_path):
                print(f"Removing stale sentinel {flag_path}...")
                os.system(f"rm -f {flag_path}")

    def clean_up(self):
        self.shm_clean_up()
        self.group_sentinel_clean_up_master()


        

    def setup_nic_args(self):
        # TODO move this to simulation context later
        # nic_command = self.simulation_context.qemu_nic.strip().lower()
        nic_command = self.simulation_context.qemu_nic.strip().lower() + " "
        # Master clears the group folder's stale workload sentinels before
        # launch — mirrors the per-neighbor shm cleanup below. No-op on
        # non-master / single-node via the method's internal gate.
        self.group_sentinel_clean_up_master()
        if self.is_multi_node():

            shm_recvs = self.get_shm_names(recieve=True)
            shm_sends = self.get_shm_names(recieve=False)
            for i in range(self.get_neighbor_count()):
                shm_recv = shm_recvs[i]
                shm_send = shm_sends[i]
                net_dev = self.pdes_net_devs[i]
                # Make sure no file exists for this shm name
                # rm -f /dev/shm/{shm_recv} /dev/shm/{shm_send}
                # IMPORTANT TODO: this will rely on master being started first, need to automate nodes starting to prevent other things from happening
                if (self.is_master_node()):
                    print(f"Cleaning up shared memory files for neighbor {self.neighbor_node_list[i]}: {shm_recv} and {shm_send}")
                    os.system(f"rm -f /dev/shm/{shm_recv}")
                    os.system(f"rm -f /dev/shm/{shm_send}")

                sync = self.syncs_list[i]
                latency_ns = self.latencies_ns_list[i]
                # TODO: expose this derived MAC to interaction_script (e.g. an env var)
                # so expect scripts don't hard-code 52:54:00:aa:bb:<node*10+i>.
                mac_address = f"mac=52:54:00:aa:bb:{self.node_number * 10 + i:02x}"
                if net_dev == 'e1000':
                    dev = f" -device e1000,netdev=net{i},{mac_address} "
                elif net_dev == 'virtio-net-pci':
                    pci_addr = 0x10 + i
                    dev = f" -device virtio-net-pci,netdev=net{i},bus=pcie.0,addr=0x{pci_addr:02x},{mac_address},rx_queue_size=1024,tx_queue_size=256{self.pdes_nic_opts} "
                else:
                    raise ValueError(f"Unsupported network device {net_dev} for neighbor {self.neighbor_node_list[i]}. Supported devices are 'e1000' and 'virtio-net-pci'.")
                # phantom=on makes the PDES engine seed self_ready at creation (CTRL_READY immediately, then
                # ride the master's CTRL_CLEANUP). Set for EVERY phantom node, every phase: a phantom runs no
                # detailed model that decides when it stops, so it announces exit-readiness right away. In the
                # TIMING phase it then serves the whole window (libphantomkraken/fw-qemu keeps advancing
                # until terminate). In init/FW it ALSO writes a checkpoint, but the early CTRL_READY can no
                # longer drop it: the master's checkpoint-exit gate keys on CTRL_CKP_DONE (the post-save ACK in
                # qemu-pdes), not ready_peers — so the master always waits for every node's savevm to finalise.
                phantom_opt = ",phantom=on" if self.all_phantom_cores else ""
                nic_command = nic_command + f"""  -netdev pdes,id=net{i},shm-send=/{shm_send},shm-recv=/{shm_recv},latencyns={latency_ns},sync={sync},master={str(self.is_master_node()).lower()}{phantom_opt} {dev} """

        internet_pci_addr = 0x10 + self.get_neighbor_count()
        internet_nic = f' -netdev user,id=net_user -device e1000,netdev=net_user,bus=pcie.0,addr=0x{internet_pci_addr:02x} '
        nic_command = nic_command + internet_nic


        self.simulation_context.qemu_nic = nic_command.strip().lower()


        # Port auto-compute moved to compute_runtime_settings() so dry-run can call
        # it without filesystem side effects. Calling it here again is idempotent
        # (no-op when ports are already set) — keep it for safety against any
        # caller that bypasses prepare_for_execution.
        self.compute_runtime_settings()

    def core_info_rows(self) -> list[list]:
        """One row per vCPU in the 9-column format fw-qemu parses: constant model at the IPC of the vCPU's group
        (ipns = ipc x machine_freq_ghz); `train` later switches cores to the ipc-model. vCPU i is pinned to host core i."""
        rows = []
        for vcpu_idx, ipc in enumerate(self.workload.ipc_per_vcpu()):
            ipns = round(ipc * self.simulation_context.machine_freq_ghz, 2)
            rows.append([vcpu_idx, "constant", ipns] + [0.0] * len(CORE_INFO_COEFF_COLUMNS))
        return rows

    def run_core_info_path(self) -> str:
        return f'{self.get_experiment_folder_address()}/run/core_info.csv'

    def sized_core_info_sizes(self) -> List[int]:
        """Sampling-unit sizes S for which a run/core_info_<S>.csv exists, ascending."""
        import glob
        sizes = []
        for p in glob.glob(f'{self.get_experiment_folder_address()}/run/core_info_*.csv'):
            stem = os.path.basename(p)[len("core_info_"):-len(".csv")]
            if stem.isdigit():
                sizes.append(int(stem))
        return sorted(sizes)

    def get_ipns_csv(self) -> str:
        """
        Generates a CSV file containing IPNS information for each core to both cfg and run folders.
        """
        # TODO check on this as well as we talked about removing the dependancy between host and target
        # Check if file exists, if it does not exist create a default one
        target = f'{self.get_experiment_folder_address()}/cfg/core_info.csv'
        if not os.path.exists(target):
            df = pandas.DataFrame(self.core_info_rows(), columns=["host_core_idx", "model_type", "ipns"] + CORE_INFO_COEFF_COLUMNS)
            df.to_csv(target, index=False)
        else:
            print(f"============== core_info.csv already exists at {target}, not overwriting it. ==============")
        run_dir = f'{self.get_experiment_folder_address()}/run'
        # Step 1: always materialise the base core_info for this experiment's sample
        # unit (the cli/yaml value). Higher sizes are refined later by the result phase.
        base = f'{run_dir}/core_info_{self.sample_size}.csv'
        if not os.path.exists(base):
            os.system(f"cp {target} {base}")
        # Step 2: point the hardcoded core_info.csv (read by other code) at the biggest
        # core_info_<size>.csv on disk. Atomic tmp+mv: 16 partition leaves run this concurrently
        # while their flexus instances READ core_info.csv — an rm+cp window would hand a reader a
        # missing/partial file.
        sym_target = self.run_core_info_path()
        biggest = self.sized_core_info_sizes()[-1]
        os.system(f"cp {run_dir}/core_info_{biggest}.csv {sym_target}.tmp.{os.getpid()} && mv -f {sym_target}.tmp.{os.getpid()} {sym_target}")


        


def find_prebuilt_config(working_folder: str, image_folder: str, experiment_name: str, prebuilt_workload: str) -> dict | None:
    """
    config.json of the prebuilt workload of the experiment: run/prebuilt.json once the experiment is set up
    (so later commands do not need prebuilt_workload), else the downloaded one. None without a prebuilt workload.
    """
    record = f"{working_folder}/experiments/{experiment_name}/run/prebuilt.json"
    if os.path.exists(record):
        with open(record) as f:
            config = json.load(f)
        # The experiment keeps the config.json it was set up with; tell the user when the download changed since.
        source = get_prebuilt_folder(image_folder, config["id"])
        if os.path.isfile(f"{source}/config.json") and load_prebuilt_config(source) != {k: v for k, v in config.items() if k != "id"}:
            print(f"Warning: {record} differs from {source}/config.json, which changed after the experiment was set up. "
                  f"The experiment keeps using {record}; start a new experiment to use the new config.json.", file=sys.stderr)
        return config
    if not prebuilt_workload:
        return None
    source = get_prebuilt_folder(image_folder, prebuilt_workload)
    if not os.path.isfile(f"{source}/config.json"):
        raise FileNotFoundError(f"Error: prebuilt workload {prebuilt_workload} not found in {source}. Download it with `./qflex image pull {prebuilt_workload} --working-folder {working_folder}`.")
    return load_prebuilt_config(source)


def create_experiment_context(
    quantum_size: Annotated[int, Field(description="Quantum size for the simulator in nanoseconds.")],
    llc_size_per_tile_mb: Annotated[int, Field(description="LLC size per tile in MB.")],
    is_parallel: Annotated[bool, Field(description="Whether the simulation is parallel or not.")],
    # Machine and workload: read from the config.json of --prebuilt-workload when not given
    core_count: Annotated[Optional[int], Field(description="Number of simulated cores. Default with prebuilt_workload: from its config.json.")] = None,
    doubled_vcpu: Annotated[Optional[bool], Field(description="Double the vCPUs for the client (phantom cores). Default with prebuilt_workload: from its config.json.")] = None,
    network: Annotated[Optional[str], Field(description="Network mode, either user or none, this is in addition to connecting to internet and other nodes that are there by default. Default with prebuilt_workload: from its config.json.")] = None,
    memory_gb: Annotated[Optional[int], Field(description="Memory size for the VM in GB. Default with prebuilt_workload: from its config.json.")] = None,
    workload_name: Annotated[Optional[str], Field(description="Workload name. Default with prebuilt_workload: from its config.json.")] = None,
    groups: Annotated[Optional[List[CoreGroup]], Field(description='vCPU groups as name:cores[:ipc], e.g. "dc:0-7:0.6,ws:8-15:4.2,phantom:16-31:4" (IPC defaults: 2, phantom 4). Default: from the config.json of prebuilt_workload, else one group over all cores (plus phantom with doubled_vcpu; an all_phantom_cores node is one phantom group).')] = None,
    population_seconds: Annotated[Optional[float], Field(description="Population length of functional warming in simulated seconds. Default with prebuilt_workload: its suggested population.")] = None,
    prebuilt_workload: Annotated[str, Field(description="Start from a prebuilt workload, e.g. 16c/dc (see ./qflex image list; download it with ./qflex image pull). The first command copies its disk into the experiment's run folder; later commands reuse it. loadvm_name defaults to base.")] = "",
    # experiment sections
    image_folder: Annotated[str, Field(description="Folder where images are stored. Empty = <working_folder>/images.")] = "",
    experiment_name: Annotated[str, Field(description="Name of the experiment. Used for organizing output files.")] = "default-experiment",
    image_name: Annotated[str, Field(description="Name of the image file to load.")] = "root.qcow2",
    original_image_name: Annotated[str, Field(description="Optional pristine source image (settable via CLI --original-image-name or YAML). Single-node only: when image_name doesn't exist in image_folder yet, it's copied from this. Multi-node bakes per-node copying in (copy_image_for_node / parent_image_name), so this is ignored there.")] = "",
    use_image_directly: Annotated[bool, Field(description="Whether to use the image directly from the image folder or copy it to the experiment folder.")] = False,
    loadvm_name: Annotated[str, Field(description="Name of the loadvm to use in QEMU, optional.")] = "",
    use_gdb: Annotated[bool, Field(description="Wrap the qemu invocation in `gdb -ex run --args ...`. Defaults to False — qemu runs directly; opt in when you actually want the gdb wrap.")] = False,
    binaries_folder: Annotated[str, Field(description="Folder with qemu-system-aarch64 + vanilla-qemu-system-aarch64 that override the ./*-saved/build/ binaries (parity harness: `make stash-build LABEL=...`). Empty = use the -saved trees.")] = "",
    extra_qemu_args: Annotated[str, Field(description="Verbatim extra qemu arguments appended to every phase's qemu command line (e.g. '-d nochain,int'). Empty = unchanged.")] = "",
    pdes_nic_opts: Annotated[str, Field(description="Verbatim options appended to every PDES virtio-net-pci -device clause (e.g. ',ioeventfd=off,tx=timer,x-txtimer=0'). Empty = unchanged.")] = "",
    working_folder: Annotated[str, Field(description="Working folder of qflex: experiments are created in <working_folder>/experiments (and images are kept in <working_folder>/images unless image_folder is set).")] = ".",
    check_period_quantum_coeff: Annotated[float, Field(description="Coefficient to determine the check period based on quantum size. The value multiplied by quantum size to get check period.")] = 53.0,
    use_cd_rom: Annotated[bool, Field(description="Whether to use a CD-ROM for initial setup.")] = False,
    machine_freq_ghz: Annotated[float, Field(description="Machine frequency in GHz.")] = 2.0,
    all_phantom_cores: Annotated[bool, Field(description="If True, this whole node has zero detailed-modeled cores: every core advances at the phantom IPC instead of being warmed/timed. How it's realized depends on multi_modal.")] = False,
    multi_modal: Annotated[bool, Field(description="Only meaningful when all_phantom_cores. True (default) = multi-fidelity: the phantom node runs a different binary (parallel qemu) with plugins dropped. False = uniform: same binary+plugins as every node, all cores phantom (libphantomkraken in timing, worm warming zero cores in FW).")] = True,
    # Multi-node parameters
    node_number: Annotated[int, Field(description="Node number in multi-node setup, -1 means single node. 0 is the master node.")] = -1,
    neighbor_node_list: Annotated[Optional[List[int]], Field(description="List of neighbor node numbers in multi-node setup, only used if node_number is not -1.")] = None,
    latencies_ns_list: Annotated[Optional[List[int]], Field(description="List of latencies to neighbor nodes in nanoseconds, only used if node_number is not -1. Order matches neighbor_node_list.")] = None,
    syncs_list: Annotated[Optional[List[str]], Field(description="List of sync options to neighbor nodes ('true' or 'false'), only used if node_number is not -1. Order matches neighbor_node_list.")] = None,
    nics: Annotated[Optional[List[NicLink]], Field(description="This node's PDES NICs in NIC-id order; NIC i is wired to NIC peer_nic of node peer_node. Replaces neighbor_node_list/latencies_ns_list/syncs_list/pdes_net_devs (give one spelling, not both). CLI entry: peer_node:peer_nic:dev:latency_ns:sync, e.g. 1:0:virtio-net-pci:100000:true.")] = None,
    seed_image_name: Annotated[str, Field(description="Name of the seed image file to use in multi-node setup.")] = "",
    telnet_port: Annotated[int, Field(description="Telnet port for QEMU monitor instead of stdio.")] = -1,
    use_telnet_monitor: Annotated[bool, Field(description="Whether to use telnet monitor for QEMU instead of stdio.")] = False,
    partition_number: Annotated[int, Field(description="Partition number for the nodes to run things in parallel.")] = -1,
    partition_count: Annotated[int, Field(description="Number of partitions the per-sampling-unit checkpoints are split into for parallel timing runs.")] = 16,
    sample_size: Annotated[int, Field(description="Number of sampling units the `fw` phase emits checkpoints for. Only the `fw` command consumes this; other phases ignore it.")] = 30,
    save_next_core_info: Annotated[bool, Field(description="Whether the `result` phase saves the refined IPC as core_info_<next>.csv. Default False so a standalone/rerun `result` doesn't accidentally write one; the statistical-sample loop forces it True.")] = False,
    warming_ratio: Annotated[int, Field(description="Detailed-warming prefix length within each sampling unit, in units of `stat_interval_cycles`. Consumed by the timing-phase commands `run-partition` / `run-single-partition` / `run-idx`; ignored by every other phase.")] = 2,
    measurement_ratio: Annotated[int, Field(description="Measurement segment length within each sampling unit, in units of `stat_interval_cycles`. Consumed by the timing-phase commands `run-partition` / `run-single-partition` / `run-idx`; ignored by every other phase.")] = 1,
    stat_interval_cycles: Annotated[int, Field(description="Flexus stats-dump interval in cycles (the `:B` in the libqflex `cycles=A:B` arg) and the unit in which warming_ratio / measurement_ratio are expressed. Timing phase only.")] = 100000,
    idx: Annotated[int, Field(description="Index of the partition to run, used for some qemu options.")] = -1,
    pdes_net_devs: Annotated[Optional[List[str]], Field(description="List of network device models ('e1000' or 'virtio-net-pci') to use for each neighbor node in multi-node setup. Order matches neighbor_node_list.")] = None,
    sub_experiments: Annotated[Optional[List[ExperimentContext]], Field(description="Optional sub-experiments. If non-empty, this is a group node — leaf-level fields are inherited (e.g. via YAML extends) but unused, and the executor recurses into each sub-experiment in parallel.")] = None,
    wait_for_nodes: Annotated[Optional[List[int]], Field(description="Node-numbers whose .started sentinel must exist before this leaf may proceed. Empty for the master; set e.g. [0] to wait for the master.")] = None,
    serial_telnet_port: Annotated[int, Field(description="Telnet port for QEMU serial console (Path A). -1 -> auto = 55600 + node_number.")] = -1,
    interaction_script: Annotated[str, Field(description="Path to an executable script that drives QEMU on this leaf during boot/load. Receives TELNET_SERIAL_PORT, TELNET_MONITOR_PORT, SERIAL_LOG_PATH, EXP_FOLDER, NODE_NUMBER as env vars. Auto-enables monitor-on-telnet + serial-on-telnet. A .j2 path is rendered with the interaction template variables before running.")] = "",
    server_cores: Annotated[str, Field(description="cpuset string for the server workload container, substituted into interaction-script templates as {{ server_cores }}. Set explicitly in YAML/CLI — never computed.")] = "",
    client_cores: Annotated[str, Field(description="cpuset string for the client workload container, substituted into interaction-script templates as {{ client_cores }}. Set explicitly in YAML/CLI — never computed.")] = "",
    interactive_tmux: Annotated[bool, Field(description="If True, run boot/load in a fresh tmux window (one per leaf). Requires a running tmux server. Other phases ignore this field.")] = False,
    start_point: Annotated[str, Field(description="Pipeline phase the `simulate` command starts from. One of: boot, load, initialize, fw, partition, run-partition. Only the `simulate` command consumes this; other phases ignore it.")] = "boot",
    end_point: Annotated[str, Field(description="Pipeline phase the `simulate` command stops at (inclusive). One of: boot, load, initialize, fw, partition, run-partition, result. Defaults to run-partition; set to result to also aggregate. Only the `simulate` command consumes this; other phases ignore it.")] = "run-partition",
    acceptable_error: Annotated[float, Field(description="Acceptable sampling error of the U-IPC estimate that `result` sizes the sample against (REQUIRED_SAMPLE_SIZE); 0.05 = 5 %.")] = 0.05,
    full_timing: Annotated[bool, Field(description="Timing as ONE continuous detailed run from init_warmed instead of FW sampling units: `simulate` chains boot, load, initialize, full-timing, result; `result` reports one mean over the run (REQUIRED/NEXT are meaningless then).")] = False,
    full_timing_cycles: Annotated[int, Field(description="Cycle budget of the full-timing run; 0 = the whole population (population_seconds x machine_freq_ghz x 1e9, e.g. 1e10 for a 5 s population at 2 GHz).")] = 0,
) -> ExperimentContext:
    neighbor_node_list = neighbor_node_list or []
    latencies_ns_list = latencies_ns_list or []
    syncs_list = syncs_list or []
    pdes_net_devs = pdes_net_devs or []
    sub_experiments = sub_experiments or []
    wait_for_nodes = wait_for_nodes or []

    creation_kwargs = {k: v for k, v in locals().items()}
    is_group = len(sub_experiments) > 0

    # One NIC description, two spellings: `nics` is the source when given, the legacy lists otherwise (peer_nic 0).
    if nics:
        assert not neighbor_node_list, "give nics or neighbor_node_list, not both"
        nics = [n if isinstance(n, NicLink) else NicLink(**n) for n in nics]
        neighbor_node_list = [n.peer_node for n in nics]
        latencies_ns_list = [n.latency_ns for n in nics]
        syncs_list = [str(n.sync).lower() for n in nics]
        pdes_net_devs = [n.dev for n in nics]
    else:
        nics = [NicLink(peer_node=n, dev=d, latency_ns=l, sync=s == 'true')
                for n, d, l, s in zip(neighbor_node_list, pdes_net_devs, latencies_ns_list, syncs_list)]

    # assert False
    # TODO add how to create experiment name

    neighbers_length = min([len(neighbor_node_list), len(latencies_ns_list), len(syncs_list)])
    if not is_group and (neighbers_length > 0 or node_number != -1):

        for value in set(syncs_list):
            assert value in ['true', 'false'], "syncs values must be either 'true' or 'false'"

        assert len(neighbor_node_list) == len(latencies_ns_list) == len(syncs_list) == len(pdes_net_devs)
        assert node_number != -1, "node_number must be set when neighbor nodes are specified."
        assert len({(n.peer_node, n.peer_nic) for n in nics}) == len(nics), "two NICs are wired to the same peer NIC"
        for i, n in enumerate(nics):
            if n.peer_node == node_number:   # self-link: the peer NIC must point back at this one
                assert nics[n.peer_nic].peer_node == node_number and nics[n.peer_nic].peer_nic == i, f"self-link NIC {i} -> NIC {n.peer_nic} is not mutual"
        assert neighbers_length > 0, "neighbor_node_list, latencies_ns_list, and syncs_list must have at least one entry when node_number is set."
        for net_devs in set(pdes_net_devs):
            assert net_devs in ['e1000', 'virtio-net-pci'], "pdes_net_devs values must be either 'e1000' or 'virtio-net-pci'"
    
    # TODO check this to make sure it doesn't have edge cases
    working_folder = os.path.abspath(working_folder)
    image_folder = os.path.abspath(image_folder) if image_folder else get_images_folder(working_folder)

    # A prebuilt workload describes its machine and workload; given values take precedence
    # (set_up_prebuilt_image rejects machine values that do not match the snapshot).
    config = find_prebuilt_config(working_folder, image_folder, experiment_name, prebuilt_workload)
    if config is not None:
        measured = config["measured_core_count"]
        core_count = measured if core_count is None else core_count
        doubled_vcpu = config["cpu_cores"] == 2 * measured if doubled_vcpu is None else doubled_vcpu
        network = config["network_card"] if network is None else network
        memory_gb = parse_memory_gb(config["memory"]) if memory_gb is None else memory_gb
        workload_name = workload_name or config["workload"]
        # Older config.json files have no groups nor population: one group with the default IPCs.
        if groups is None and "groups" in config:
            groups = [CoreGroup(**g) for g in config["groups"]]
        if population_seconds is None:
            population_seconds = config.get("suggested_population_seconds")
    if groups is not None:
        groups = [g if isinstance(g, CoreGroup) else CoreGroup(**g) for g in groups]
    missing = [name for name, value in [("core_count", core_count), ("doubled_vcpu", doubled_vcpu),
                                        ("network", network), ("memory_gb", memory_gb)] if value is None]
    if not is_group and missing:
        raise ValueError(f"Error: missing {', '.join(missing)} (required without prebuilt_workload).")

    workload = create_workload(
        workload_name=workload_name or "workload",
        groups=groups,
        core_count=core_count,
        doubled_vcpu=doubled_vcpu,
        population_seconds=population_seconds,
        all_phantom=all_phantom_cores,
    )

    if image_name is None:
        image_name = f"root.qcow2"

    if experiment_name is None:
        experiment_name: str = 'default-experiment'

    # Stamp this group's name onto every sub leaf so they share an shm namespace. A leaf with
    # its own image_name (distinct from the parent's) uses it directly; one without falls back
    # to the parent's image_name and gets the per-node -node<N> copy.
    if is_group:
        new_subs = []
        for s in sub_experiments:
            updates = {"experiment_group_name": experiment_name}
            if s.image_name and s.image_name != image_name:
                updates["copy_image_per_node"] = False
                updates["parent_image_name"] = image_name
            else:
                updates["image_name"] = image_name
            new_subs.append(s.model_copy(update=updates))
        sub_experiments = new_subs

    simulation_context = create_simulation_context(
        core_count=core_count,
        quantum_size=quantum_size,
        doubled_vcpu=doubled_vcpu,
        llc_size_per_tile_mb=llc_size_per_tile_mb,
        is_parallel=is_parallel,
        network=network,
        memory_gb=memory_gb,
        check_period_quantum_coeff=check_period_quantum_coeff,
        use_cd_rom=use_cd_rom,
        machine_freq_ghz=machine_freq_ghz,
    )

    

    
    e = ExperimentContext(
        experiment_name=experiment_name,
        image_folder=image_folder,
        image_name=image_name,
        original_image_name=original_image_name,
        simulation_context=simulation_context,
        workload=workload,
        working_folder=working_folder,
        use_image_directly=use_image_directly,
        image_address="", # will be set up during initialization based on other parameters
        loadvm_name=loadvm_name,
        prebuilt_workload=prebuilt_workload,
        use_gdb=use_gdb,
        binaries_folder=binaries_folder,
        extra_qemu_args=extra_qemu_args,
        pdes_nic_opts=pdes_nic_opts,
        all_phantom_cores=all_phantom_cores,
        multi_modal=multi_modal,
        node_number=node_number,
        neighbor_node_list=neighbor_node_list,
        latencies_ns_list=latencies_ns_list,
        syncs_list=syncs_list,
        seed_image_name=seed_image_name,
        telnet_port=telnet_port,
        use_telnet_monitor=use_telnet_monitor,
        partition_number=partition_number,
        partition_count=partition_count,
        sample_size=sample_size,
        save_next_core_info=save_next_core_info,
        warming_ratio=warming_ratio,
        measurement_ratio=measurement_ratio,
        stat_interval_cycles=stat_interval_cycles,
        idx=idx,
        pdes_net_devs=pdes_net_devs,
        nics=nics,
        sub_experiments=sub_experiments,
        wait_for_nodes=wait_for_nodes,
        serial_telnet_port=serial_telnet_port,
        interaction_script=interaction_script,
        server_cores=server_cores,
        client_cores=client_cores,
        interactive_tmux=interactive_tmux,
        start_point=start_point,
        end_point=end_point,
        acceptable_error=acceptable_error,
        full_timing=full_timing,
        full_timing_cycles=full_timing_cycles,
    )

    e._creation_kwargs = creation_kwargs
    # A machine whose only neighbors are itself (self-linked NICs) is still one machine: keep its own image.
    if node_number >= 0 and nics and all(n.peer_node == node_number for n in nics):
        e = e.model_copy(update={"copy_image_per_node": False})
        e._creation_kwargs = creation_kwargs

    # TODO add a print config so every one sees the final config
    return e

def clone_experiment_context(
    source: ExperimentContext,
    **overrides
) -> ExperimentContext:
    """
    Re-create an ExperimentContext from scratch via create_experiment_context,
    using the original creation params with any overrides applied.
    """
    if not source._creation_kwargs:
        raise ValueError("Source ExperimentContext has no stored creation kwargs. "
                         "Was it created via create_experiment_context?")

    kwargs = {**source._creation_kwargs, **overrides}
    cloned = create_experiment_context(**kwargs)
    # These are stamped post-construction by the group's factory call (not in _creation_kwargs), so re-apply from source — else a clone reverts copy_image_per_node to its default and looks for a non-existent -node<N> image.
    return cloned.model_copy(update={
        "experiment_group_name": source.experiment_group_name,
        "copy_image_per_node": source.copy_image_per_node,
        "parent_image_name": source.parent_image_name,
    })


def get_capital_dict(variable: BaseModel):
    """
    Converts a list of variable names to a dictionary with uppercase keys.
    """
    return {var.upper(): getattr(variable, var) for var in variable.__fields__.keys()}
