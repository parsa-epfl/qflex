#!/usr/bin/env python3

import os
import sys
import math
import glob

'''
How this program works:
1. Scan the snapshot_*.bxdb-meta files under the current folder, and get the count.
2. Calculate the number of files that each partition should have.
3. Create a folder for each partition.
4. Move the snapshot files to the corresponding partition folder.
5. Create symbolic links for the necessary binary files in the current folder.
6. Copy the starting_script to each partition folder.
The partitions are then run by `./qflex run-partition` (one RunIdxCommand per snapshot).
'''

# A fully-phantom node has normal qemu checkpoints only (no worm .uarch / Flexus configs); --phantom
# tells us to skip those when moving snapshots and linking binaries.
PHANTOM = '--phantom' in sys.argv
positional = [a for a in sys.argv[1:] if a != '--phantom']

# By default the partition is equal to the number of CPU cores.
if len(positional) != 1:
    print("Default PARTITION_COUNT is the number of CPU cores.")
    cpu_count = os.cpu_count()
    if cpu_count is None:
        print("Error: Unable to determine the number of CPU cores.")
        sys.exit(1)
    PARTITION_COUNT: int = cpu_count
else:
    PARTITION_COUNT = int(positional[0])
    print(f"Setting partition count to {PARTITION_COUNT}")


os.chdir("./run")

# Scan the snapshot files
snapshot_files = []
for file in os.listdir('.'):
    if file.startswith('snapshot_') and file.endswith('.bxdb-meta'):
        snapshot_files.append(file)

if snapshot_files:   # no FW snapshots (full-timing mode): keep the requested count, folders get links only
    PARTITION_COUNT = min(PARTITION_COUNT, len(snapshot_files))

# Create partition folder.
for p in range(PARTITION_COUNT):
    os.makedirs(f'partition_{p}', exist_ok=False)

# Move the snapshot files to the corresponding partition folder.
for snapshot_idx in range(len(snapshot_files)):
    partition_idx = snapshot_idx // (math.ceil(len(snapshot_files) / PARTITION_COUNT))

    os.rename(
        f"snapshot_{snapshot_idx}.bxdb-meta",
        f"partition_{partition_idx}/snapshot_{snapshot_idx}.bxdb-meta"
    )

    os.rename(
        f"snapshot_{snapshot_idx}.state.zstd",
        f"partition_{partition_idx}/snapshot_{snapshot_idx}.state.zstd"
    )

    # The microarch warm state only exists for detailed nodes; a fully-phantom node's
    # checkpoints are plain qemu state with no .uarch.
    if not PHANTOM:
        os.rename(
            f"snapshot_{snapshot_idx}.uarch",
            f"partition_{partition_idx}/snapshot_{snapshot_idx}.uarch"
        )

    # PDES in-flight messages saved at the checkpoint barrier (written only when nonzero).
    if os.path.exists(f"snapshot_{snapshot_idx}_in_flight.json"):
        os.rename(
            f"snapshot_{snapshot_idx}_in_flight.json",
            f"partition_{partition_idx}/snapshot_{snapshot_idx}_in_flight.json"
        )

#TODO this needs to be fixed later to get it from exp config
# Find the file with root*.qcow2 in the current folder, and check if there is exactly one such file.
qcow2_files = glob.glob("root*.qcow2")
assert len(qcow2_files) == 1, "There should be exactly one qcow2 file in the current folder."
qcow2_file_name = qcow2_files[0]

# The bxdb database holds the memory of every checkpoint (named after the base snapshot, e.g. init_warmed.bxdb);
# every partition links it, and -loadvm ...,on-demand reads the pages through it.
db_folder_name = glob.glob("*.bxdb")
assert len(db_folder_name) == 1, "There should be exactly one bxdb database directory in the current folder."
db_folder_name = db_folder_name[0]
base_snapshot = db_folder_name.removesuffix(".bxdb")

# Create symbolic links for the necessary binary files in the current folder. A fully-phantom
# node carries only the qemu boot files + its own checkpoints; it has no Flexus configs (and
# won't run Flexus), so skip those. It does need core_info.csv (per-core IPNS, the parallel
# binary's PWQ time source) — symlinked so it tracks run/core_info.csv.
if PHANTOM:
    NECESSARY_BINARY_FILES = [
        "QEMU_EFI.fd",
        qcow2_file_name,
        "efi-e1000.rom",
        "efi-virtio.rom",
        "core_info.csv",
        db_folder_name,
    ]
else:
    NECESSARY_BINARY_FILES = [
        "QEMU_EFI.fd",
        qcow2_file_name,
        "debug.cfg",
        "../cfg/flexus_configuration.json",
        "../cfg/timing.cfg",
        "../bin/checkpoint_conversion",
        "efi-e1000.rom",
        "efi-virtio.rom",
        db_folder_name,
        base_snapshot + ".bxdb-meta",     # full-timing -loadvm's the base snapshot itself...
        base_snapshot + ".uarch",         # ...converts its uarch state...
        base_snapshot + ".state.zstd",    # ...and reads its device state
    ]

for p in range(PARTITION_COUNT):
    for file in NECESSARY_BINARY_FILES:
        if not os.path.exists(file):
            raise FileNotFoundError(f"Error: {file} not found.")
        os.symlink(
            f"../{file}",
            f"partition_{p}/{file.split('/')[-1]}"
        )
print(f"Created {PARTITION_COUNT} partitions.")

folder_list = []

# Copy the starting_script to each partition folder.
for p in range(PARTITION_COUNT):
    os.system(f"cp ../scripts/run_flexus.sh partition_{p}/run_flexus.sh")
    folder_list.append(f"run/partition_{p}")

print(f"Created {' '.join(folder_list)}.")
