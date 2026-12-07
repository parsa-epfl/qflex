// BSD 3-Clause License
//
// Copyright (c) 2024, Parallel Systems Architecture Laboratory (PARSA), EPFL.
// All rights reserved.
//
// Redistribution and use in source and binary forms, with or without
// modification, are permitted provided that the following conditions are met:
//
// 1. Redistributions of source code must retain the above copyright notice, this
//    list of conditions and the following disclaimer.
//
// 2. Redistributions in binary form must reproduce the above copyright notice,
//    this list of conditions and the following disclaimer in the documentation
//    and/or other materials provided with the distribution.
//
// 3. Neither the name of the PARSA, EPFL
//    nor the names of its contributors may be used to endorse or promote
//    products derived from this software without specific prior written
//    permission.
//
// THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
// AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
// IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
// DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE
// FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
// DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
// SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
// CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY,
// OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
// OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

/// This file contains the parameters for the whole plugin.
/// All of them are compilation constants that the the compiler can propagate them during compilation.
use plugin_helper::PluginHelper;
use rustc_hash::FxHashMap;

/**
 * CORE_COUNT
 *
 * Number of vCPUs of QEMU.
 */
pub const CORE_COUNT: usize = 32;

/**
 * CACHE_HIERARCHY_FOR_HALF_OF_CORES
 *
 * Whether to use the cache hierarchy and the vtime calculation for half of the cores [0, CORE_COUNT/2)
 *
 * This option is specially for profiling online services images.
 *
 * TODO: This is not the best way to implement this feature. We should use a more flexible way to specify the cores.
 *
 * This option impact both the cache hierarchy component and the branch predictor component.
 */
pub const MEASURE_HALF_OF_CORES: bool = true;

// An assertion checker to make sure the CORE_COUNT is even if we use the CACHE_HIERARCHY_FOR_HALF_OF_CORES.
static_assertions::const_assert!(!MEASURE_HALF_OF_CORES || CORE_COUNT % 2 == 0);

pub const SIMULATED_CORE_COUNT: usize = if MEASURE_HALF_OF_CORES {
    CORE_COUNT / 2
} else {
    CORE_COUNT
};

/**
 * CHECKPOINT_POOL_SIZE
 *
 * Number of worker threads in the rayon thread pool used for parallel checkpoint serialization/deserialization.
 * SIMULATED_CORE_COUNT must be a multiple of this value.
 */
pub const CHECKPOINT_POOL_SIZE: usize = 1;
static_assertions::const_assert!(SIMULATED_CORE_COUNT % CHECKPOINT_POOL_SIZE == 0);


/**
 * CACHE_LINE_SIZE
 *
 * The size of a cache line, in number of bytes.
 */

pub const CACHE_LINE_SIZE: usize = 64;
static_assertions::const_assert!(CACHE_LINE_SIZE.is_power_of_two());

/**
 * BYPASSING_OS_SIMULATION
 *
 * Whether to bypass the OS simulation and only process the userspace trace.
 *
 */
pub const BYPASSING_OS_SIMULATION: bool = true;

/**
 * KERNEL_SPIN_HINT_INSN_WEIGHT
 *
 * Only used when BYPASSING_OS_SIMULATION is true. Kernel instructions then add no time to the quantum, so a core
 * spinning in the kernel (e.g., waiting for a lock held by another core) never reaches the quantum barrier, and the
 * other cores wait for it forever (livelock). To guarantee progress, each kernel WFE or YIELD (the spin-wait hints
 * of `smp_cond_load_*` / `__cmpwait` and `cpu_relax()` on arm64; WFE and YIELD are NOPs under parallel TCG)
 * is charged as this many user-space instructions to the time model. It does not appear in the `Instruction` statistics.
 */
pub const KERNEL_SPIN_HINT_INSN_WEIGHT: u32 = 100;
static_assertions::const_assert!(!BYPASSING_OS_SIMULATION || KERNEL_SPIN_HINT_INSN_WEIGHT > 0);

/**
 * ENABLE_MMU
 *
 * Whether to enable the MMU and the virtual memory translation. If false, all the memory accesses are treated as physical memory accesses, and no page walk will be modeled.
 */
pub const ENABLE_MMU: bool = true;

// Use FullyAssociativeTLB
pub const USE_HIGHLY_ASSOCIATIVE_L1TLB: bool = false;

// ITLB

pub const ITLB_ASSO: usize = 64;

pub const ITLB_SET: usize = 1;
static_assertions::const_assert!(!(ITLB_SET != 1 && USE_HIGHLY_ASSOCIATIVE_L1TLB));
static_assertions::const_assert!(ITLB_SET.is_power_of_two());

// DTLB

pub const DTLB_ASSO: usize = 64;

pub const DTLB_SET: usize = 1;
static_assertions::const_assert!(!(DTLB_SET != 1 && USE_HIGHLY_ASSOCIATIVE_L1TLB));
static_assertions::const_assert!(DTLB_SET.is_power_of_two());

// A debugging flag to see whether we should warm the L1 TLB.
pub const L1TLB_ENABLED: bool = false;

pub const STLB_ENABLED: bool = true;
static_assertions::const_assert!(!(STLB_ENABLED != true && USE_HIGHLY_ASSOCIATIVE_L1TLB));

/**
 * STLB_ASSO
 *
 * The associativity of the private & last-level TLB.
 */
pub const STLB_ASSO: usize = 5;

/**
 * STLB_SET
 *
 * The number of sets of the private & last-level TLB.
 */

pub const STLB_SET: usize = 256;
static_assertions::const_assert!(STLB_SET.is_power_of_two());

// No huge pages?
pub const NO_HUGE_PAGE: bool = true;

pub const COMPARE_TRANSLATION_RESULT_WITH_WALKER: bool = false;

/**
 * USE_UNIFIED_CACHE
 *
 * Whether to use the unified private cache.
 * If true, the private instruction cache and the private data cache are unified.
 * If false, the private instruction cache and the private data cache are separated, i.e., the Harvard architecture.
 */
pub const USE_UNIFIED_CACHE: bool = false;

/**
 * PRI_CACHE_ASSO
 *
 * The associativity of the private cache.
 * This parameter is only used when the unified private cache is enabled.
 */
pub const UNIFIED_PRI_CACHE_ASSO: usize = 4;
/**
 * PRI_CACHE_SET
 *
 * The number of sets of the private cache.
 * This parameter is only used when the unified private cache is enabled.
 */
pub const UNIFIED_PRI_CACHE_SET: usize = 64 * 1024 / UNIFIED_PRI_CACHE_ASSO / CACHE_LINE_SIZE;
static_assertions::const_assert!(UNIFIED_PRI_CACHE_SET.is_power_of_two());

/**
 * HARVARD_PRI_I_CACHE_ASSO
 *
 * The associativity of the private instruction cache.
 * This parameter is only used when the unified private cache is disabled.
 */
pub const HARVARD_PRI_I_CACHE_ASSO: usize = 4;

/**
 * HARVARD_PRI_I_CACHE_SET
 *
 * The number of sets of the private instruction cache.
 * This parameter is only used when the unified private cache is disabled.
 */
pub const HARVARD_PRI_I_CACHE_SET: usize = 256;
static_assertions::const_assert!(HARVARD_PRI_I_CACHE_SET.is_power_of_two());

/**
 * HARVARD_PRI_D_CACHE_ASSO
 *
 * The associativity of the private data cache.
 * This parameter is only used when the unified private cache is disabled.
 */
pub const HARVARD_PRI_D_CACHE_ASSO: usize = 4;

/**
 * HARVARD_PRI_D_CACHE_SET
 *
 * The number of sets of the private data cache.
 * This parameter is only used when the unified private cache is disabled.
 */
pub const HARVARD_PRI_D_CACHE_SET: usize = 256;
static_assertions::const_assert!(HARVARD_PRI_D_CACHE_SET.is_power_of_two());

/**
 * SHARED_CACHE_ASSO
 *
 * The associativity of the shared cache for traffic recording.
 */
pub const SHARED_CACHE_ASSO: usize = 16; // with 16 and 64, each cache set is 1KB.

/**
 * SHARED_CACHE_SET
 *
 * The number of sets of the shared cache for traffic recording.
 */
pub const SHARED_CACHE_SET: usize = SIMULATED_CORE_COUNT * 1024 * 1024 / (SHARED_CACHE_ASSO * CACHE_LINE_SIZE);
static_assertions::const_assert!(SHARED_CACHE_SET % SIMULATED_CORE_COUNT == 0);
static_assertions::const_assert!((SHARED_CACHE_SET / SIMULATED_CORE_COUNT).is_power_of_two());

/**
 * SHARED_CACHE_EXCLUSIVE
 *
 * Whether the shared cache is exclusive.
 * True if it is exclusive, false if it is non-inclusive.
 * Currently, we don't support inclusive shared cache.
 */
pub const SHARED_CACHE_EXCLUSIVE: bool = false;

/**
 * SHARED_CACHE_FILL_WITH_PRIVATE_CACHE
 *
 * Whether the shared cache is filled on a read-permission filling to the private cache.
 *
 * For private cache with exclusive state (MESI), this parameter does bring data-read caches to the shared cache
 *
 * This parameter cannot be true together with SHARED_CACHE_EXCLUSIVE.
 */
pub const SHARED_CACHE_FILL_WITH_PRIVATE_CACHE: bool = true;
static_assertions::const_assert!(!(SHARED_CACHE_EXCLUSIVE && SHARED_CACHE_FILL_WITH_PRIVATE_CACHE));

/**
 * SHARED_CACHE_FILL_ON_CLEAN_EVICTION
 *
 * Whether the shared cache is filled on a clean eviction from the private cache.
 *
 * This parameter cannot be true together with SHARED_CACHE_EXCLUSIVE.
 */
pub const SHARED_CACHE_FILL_ON_CLEAN_EVICTION: bool = true;
static_assertions::const_assert!(!(SHARED_CACHE_EXCLUSIVE && SHARED_CACHE_FILL_ON_CLEAN_EVICTION));

/**
 * SHARED_CACHE_FILL_ON_DIRTY_EVICTION
 *
 * Whether the shared cache is filled on a dirty eviction from the private cache.
 *
 * This parameter cannot be true together with SHARED_CACHE_EXCLUSIVE.
 */
pub const SHARED_CACHE_FILL_ON_DIRTY_EVICTION: bool = true;
static_assertions::const_assert!(!(SHARED_CACHE_EXCLUSIVE && SHARED_CACHE_FILL_ON_CLEAN_EVICTION));

/**
 * SHARED_CACHE_FILL_ON_REPLICA_CREATION
 *
 * Whether the shared cache is filled on a replica creation in private cache.
 *
 * This parameter cannot be true together with SHARED_CACHE_EXCLUSIVE.
 */
pub const SHARED_CACHE_FILL_ON_REPLICA_CREATION: bool = true;
static_assertions::const_assert!(
    !(SHARED_CACHE_EXCLUSIVE && SHARED_CACHE_FILL_ON_REPLICA_CREATION)
);

pub const USE_INFINITE_DIRECTORY: bool = false;

pub const INFINITE_DIRECTORY_SHARED_COUNT: usize = 32768;
static_assertions::const_assert!(INFINITE_DIRECTORY_SHARED_COUNT.is_power_of_two());

pub const FINITE_DIRECTORY_SET: usize = 512 * SIMULATED_CORE_COUNT;
static_assertions::const_assert!(FINITE_DIRECTORY_SET % SIMULATED_CORE_COUNT == 0);
static_assertions::const_assert!((FINITE_DIRECTORY_SET / SIMULATED_CORE_COUNT).is_power_of_two());

pub const FINITE_DIRECTORY_ASSO: usize = 16;

/**
* ADJACENT_LINE_PREFETCHING
*
* Whether to enable the adjacent (in PA) line prefetching for functional warming.
*/
pub const ADJACENT_LINE_PREFETCHING: bool = false;

/**
* Parameters for SMS Prefetching
*/
pub const SMS_PREFETCHING: bool = true;
pub const N_ACC: usize = 64; // Number of entries in the access table.
pub const N_FILTER: usize = 32; // Number of entries in the filter table.
pub const PHT_SETS: usize = 1024; // Number of sets in the PHT.
pub const PHT_WAYS: usize = 16; // Number of ways in the PHT.
pub const IDX_WIDTH: usize = 21; // Number of bits used to index the PHT.
pub const N_BLK: usize = 32; // Number of blocks in the region.
pub const PC_WIDTH: usize = IDX_WIDTH - N_BLK.trailing_zeros() as usize; // The number of PC bits used to index
pub const SAT_CNT: bool = false; // Whether to use saturating counters or store bit patterns
pub const SEP_RDWR: bool = false; // Whether to seperate read and write patterns
pub const ROT: bool = false; // Whether to rotate the patterns when stored
pub const PERFECT_PHT: bool = false; // Whether to use perfect PHT

pub const N_PRINT_LOW: u64 = 0; // The lower bound of the access counter to print the access.
pub const N_PRINT_UP: u64 = 100_000_000; // The upper bound of the access counter to print the access.

/**
 * BP_GSHARE_SET
 *
 * The number of sets of the gshare branch predictor.
 */
pub const BP_GSHARE_SET: usize = 2048;
static_assertions::const_assert!(BP_GSHARE_SET.is_power_of_two());

/**
 * BTB_SET
 *
 * The number of sets of the BTB.
 */
pub const BTB_SET: usize = 2048;
static_assertions::const_assert!(BTB_SET.is_power_of_two());

/**
 * BTB_ASSO
 *
 * The associativity of the BTB.
 */
pub const BTB_ASSO: usize = 3;

/**
 * BP_RAS_COUNT
 */
pub const BP_RAS_COUNT: usize = 32;

/**
 * The list of plugins.
 */
use crate::components::Plugin;

#[derive(PluginHelper)]
pub struct PluginList {
    // Please comment out the plugins that you don't want to use.
     _pb: crate::BranchPredictorPlugin,
     _lm: crate::ParallelCacheHierarchyPlugin,
    // _lm: crate::SingleCacheHierarchyPlugin,
    // _t: crate::TracePlugin,
}

/**
 * Whether to enable the statistics collection.
 */
pub const ENABLE_STATISTICS: bool = true;

/**
 * Whether to enable the shared cache statistics.
 *
 * Turning on this option can influence the memory consumption. It adds 128 bytes to each cache set.
 */
pub const ENABLE_SHARED_CACHE_STATISTICS: bool = false;

/**
 * Whether to enable the exclusive cache state and its coherence protocol.
 */
pub const ENABLE_EXCLUSIVE_CACHE_STATE: bool = true;

//////////////////////////////////////////////////////////////
/// The following parameters are for debugging and testing.
/// They are not supposed to be played for production use.
//////////////////////////////////////////////////////////////

/**
 * Whether to enable the cache line history.
 *
 * This is used to record the cache line coherence history so that you can debug the cache coherence protocol.
 */
pub const ENABLE_CACHE_LINE_HISTORY: bool = false;

/**
 * Checkpoint serialization format.
 *
 * When true, use rkyv for checkpoint serialization (faster and more compact).
 * When false, use JSON for checkpoint serialization (human-readable, backward compatible).
 *
 * Note: MMU serialization always uses JSON due to checkpoint conversion requirements.
 */
pub const USE_RKYV_SERIALIZATION: bool = true;

/**
 * Whether to record the on-chip network hop count for each memory access.
 *
 * This is used for a finer-grained IPC model that considers the on-chip network latency. It can be useful for debugging and testing the cache hierarchy and the coherence protocol.
 */
pub const RECORD_ON_CHIP_NETWORK_HOP: bool = true;
static_assertions::const_assert!(ENABLE_STATISTICS || !RECORD_ON_CHIP_NETWORK_HOP);

/**
 * Whether to record the on-chip network traffic (NocTraffic) for each memory access.
 *
 * Disabled by default because NocTraffic recording adds per-access overhead.
 * Enable only when the traffic matrix CSV output is needed.
 */
pub const RECORD_NOC_TRAFFIC: bool = false;
static_assertions::const_assert!(ENABLE_STATISTICS || !RECORD_NOC_TRAFFIC);

/**
 * The position of DRAM controller.
 *
 * This is used to calculate the on-chip network hop count for each memory access. The DRAM controller is considered as the root of the on-chip network, and the hop count is calculated based on the distance from the core to the DRAM controller.
 */
pub const DRAM_CONTROLLER_COUNT: usize = 2;
pub const DRAM_POSITION: [u64; DRAM_CONTROLLER_COUNT] = [7, 15];