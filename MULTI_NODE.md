# MULTI_NODE.md — QFlex multi-node and PDES

This document explains how QFlex simulates multiple machines together: the PDES wire, WWT quantum sync, where virtual time comes from, how sampling units stay aligned across nodes, distributed snapshots, and what each submodule contributes. This is the **comprehensive** doc; each submodule has a smaller `MULTI_NODE.md` focused on its own role and how it leans on the others.

For the four-phase pipeline (emulation → FW → sampling-unit selection → timing) and the sampling vocabulary (population / sample / sampling unit) see [CLAUDE.md](CLAUDE.md). This doc assumes you already know that vocabulary.

## Big picture

Multi-node QFlex = **N independent QEMU processes**, one per simulated machine, all running on the same host, glued together host-side by **PDES (Parallel Discrete-Event Simulation)** via POSIX shared-memory rings under `/dev/shm/pdes_*`. Inter-machine guest packets never touch a real OS network stack — they travel through shm.

- **Node 0 is the master.** `is_master_node()` ⇔ `node_number == 0`. Single-node uses `node_number == -1`.
- **Master must boot first.** It clears stale `/dev/shm/pdes*` files at startup; non-master nodes do not. If a non-master starts first, you silently reuse a previous run's state. This is now enforced in Python via per-leaf sentinel files plus the `wait_for_nodes: list[int]` field — see [Python-side dispatch](#python-side-dispatch-sub_experiments--mpprocess) below.
- The PDES sources live once in [qemu-pdes/](qemu-pdes/) (`net/pdes-*.c`, `include/net/pdes-*.h`) and are compiled into **both** [fw-qemu/](fw-qemu/) and [timing-qemu/](timing-qemu/). Multi-node works in both functional warming (fw-qemu) and timing simulation (timing-qemu); only one fork is in play at a time, depending on phase.
- Each node also gets its own copy of the qcow2 disk image, suffixed `-node<N>` (`copy_image_for_node` in [commands/config.py](commands/config.py)).

## Phase coverage

Multi-node is on for the entire execution of every phase that runs guests. In practice **what dominates is the timing-phase sampling-unit window** — that's where the most cross-node coordination happens, because Flexus and PDES interact tightly there.

## Per-node config

`ExperimentContext` ([commands/config.py](commands/config.py)) holds the multi-node config as `node_number` plus a list of PDES NICs, `nics` (`NicLink` in [commands/nic.py](commands/nic.py)). NIC `i` of this node is wired to NIC `peer_nic` of node `peer_node`:

| Field | Type | Meaning |
|---|---|---|
| `node_number` | `int` | This node's id. `0` = master, `-1` = single-node. |
| `nics[i].peer_node` | `int` | `node_number` of the machine NIC `i` is wired to (this node's own number for a self-link). |
| `nics[i].peer_nic` | `int` | Index of the NIC on `peer_node` that NIC `i` is wired to (0 unless the peer has several NICs). |
| `nics[i].dev` | `'e1000'` / `'virtio-net-pci'` | Guest-facing NIC model. |
| `nics[i].latency_ns` | `int` | One-way wire latency in ns; also the MNQ on this link. |
| `nics[i].sync` | `bool` | Whether to require WWT sync messages on this link. |

YAML: `nics: [{peer_node: 1, peer_nic: 0, dev: virtio-net-pci, latency_ns: 100000, sync: true}]`; CLI: `--nics 1:0:virtio-net-pci:100000:true` (repeatable). The factory mirrors `nics` into the deprecated parallel lists `neighbor_node_list` / `latencies_ns_list` / `syncs_list` (`'true'` / `'false'` strings) / `pdes_net_devs`, still accepted as an alternative spelling (never both), and asserts that `node_number` is set when any link exists.

`sync` controls **WWT message-level sync** on a link, not sampling-unit alignment — see [Sampling-unit alignment](#sampling-unit-alignment) below.

## Shared-memory naming

Per link, two unidirectional rings (send + receive). Names come from `get_shm_names()` and `setup_nic_args()` in [commands/config.py](commands/config.py):

```
pdes_<from>_to_<to>[partition_<P>][idx_<I>_]
```

The `partition_<P>` and `idx_<I>` suffixes appear when running parallelised partitions of the timing phase — they keep concurrent sampling-unit runs from clobbering each other's rings. After a crash, kill the experiment's leftover qemu processes by PID before retrying; the master wipes stale rings when it starts.

## Wire format

[qemu-pdes/include/net/pdes-communicator.h](qemu-pdes/include/net/pdes-communicator.h):

```c
#define MAX_MSG_SIZE 65536
#define RING_SIZE    8192

#define MSG_TYPE_NORMAL 0        /* a guest packet */
#define MSG_TYPE_SYNC   1        /* the quantum barrier message; all coordination rides it as CTRL_* bits */

#define CTRL_CKP_REQUEST  0x01   /* master->peer: checkpoint at this sync's round (format+name follow) */
#define CTRL_CKP_INIT     0x02   /* peer->master: warmed and ready to checkpoint */
#define CTRL_READY        0x04   /* peer->master: this node's Flexus is ready to stop */
#define CTRL_CLEANUP      0x08   /* master->peer: everyone is ready, terminate */
#define CTRL_CKP_FINAL    0x10   /* master->peer: last FW snapshot; exit after writing it */
#define CTRL_CKP_DONE     0x20   /* peer->master: my coordinated checkpoint is on disk */

typedef struct {
    uint64_t ts_ns;          /* virtual-time timestamp */
    uint32_t len;
    uint8_t  data[MAX_MSG_SIZE];
    uint8_t  type;
} Message;
```

Ring depth = 8192 entries, max payload = 64 KiB (so each ring is 512 MiB of `/dev/shm`, two per link). `ts_ns` is in **virtual time** (ns) — that's what makes this discrete-event simulation rather than wall-clock messaging.

## Engine + WWT (Wisconsin Wind Tunnel)

Two layers, both singletons per QEMU process:

- **`PDESEngine`** ([qemu-pdes/include/net/pdes-engine.h](qemu-pdes/include/net/pdes-engine.h), [qemu-pdes/net/pdes-engine.c](qemu-pdes/net/pdes-engine.c)) — owns the comm rings, virtual-time bookkeeping, drain-on-savevm, and a 5 µs `QEMU_CLOCK_HOST` poll timer that pulls messages off the recv ring.
- **`PDESWWT`** ([qemu-pdes/net/pdes-wwt.c](qemu-pdes/net/pdes-wwt.c)) — wraps the engine and adds Wisconsin Wind Tunnel quantum sync.

WWT in one paragraph: the simulator advances virtual time in **quanta**. The MNQ (multi-node quantum) on a link is the link's wire latency: `wwt->quantum_ns = latencyns` (qemu-pdes/net/pdes-wwt.c). Within a quantum, a node may freely send packets timestamped within that window; at each quantum boundary, neighbours exchange `MSG_TYPE_SYNC` messages so no node runs ahead and produces a packet that should already have been delivered to a neighbour. `current_quantum_round` and the `sync_counts` hash table track the protocol. `quantum_size` (the YAML/CLI knob) is the **PWQ** (intra-machine) quantum, surfaced to QEMU by `quantum_args()` in [commands/qemu.py](commands/qemu.py):

- **boot/load/FW (fw-qemu)**: `-icount shift=0,align=off,sleep=off,q=<quantum_size>,check_period=<quantum_size × check_period_quantum_coeff>` (or `-quantum size=...` when `is_parallel`)
- **Timing (timing-qemu)**: bare `-icount shift=0,align=off,sleep=off` — no quantum/check_period; virtual time comes from the Flexus tick, and the MNQ is `latencyns` as above. `quantum_size` never reaches the timing phase.

`latencyns` (per-link) adds wire latency to outgoing message timestamps. `first_sync_virtual_time` is computed once at engine create time to reconcile checkpoints that have different virtual-time origins (e.g. when each node was independently checkpointed during FW and resumed for timing).

## Virtual-time source — the headline

PDES asks "what time is it?" at every send/recv. The answer comes from a **different submodule depending on the phase**:

| Phase | Binary | Virtual-time source | Mechanism |
|---|---|---|---|
| 1–3 (emulation, FW, sample selection) | [fw-qemu](fw-qemu/) | `-icount shift=…,q=…` | QEMU's instruction count translated to ns by the icount machinery. |
| 4 (timing) | [timing-qemu](timing-qemu/) + [middleware](timing-qemu/middleware/) + [flexus](flexus/) | **Flexus cycle count** via the middleware `tick` | `flexus->tick()` callback updates QEMU's notion of virtual time on every cycle; PDES reads that. |

This is the single most important thing to know about multi-node QFlex: **in the timing phase, Flexus is the clock**. Any change to how Flexus drives `tick` (see Flexus's `features/multi-node` branch — recent work on tick-based cycle counting) is by definition a multi-node change.

## Pause is bidirectional

When WWT decides this node has run past a sync boundary, the middleware can pause **both** QEMU's main loop **and** Flexus. That's why `pause`, `resume`, and `is_paused` are part of `FLEXUS_API_t` ([timing-qemu/middleware/libqflex/libqflex-legacy-api.h](timing-qemu/middleware/libqflex/libqflex-legacy-api.h)):

- Without Flexus honouring pause, the timing model would race ahead while the engine waits for a neighbour, and virtual time would be wrong by the time the neighbour caught up.
- Likewise, the middleware exposes `PauseStatusCallBack` to the engine ([qemu-pdes/include/net/pdes-engine.h](qemu-pdes/include/net/pdes-engine.h), `is_waiting_for_quanta`) so PDES knows when a peer (and thereby this node's tick path) is currently blocked.

The QEMU side of this lives in [timing-qemu/](timing-qemu/) and [timing-qemu/middleware/](timing-qemu/middleware/).

## Send / receive flow

Guest TX (this node sends a packet to a neighbour):

```
guest NIC driver
  → pdes_net_receive   (qemu-pdes/net/pdes-netdev.c)
  → wwt_send           (qemu-pdes/net/pdes-wwt.c)
  → pdes_comm_send     (qemu-pdes/net/pdes-communicator.c)
  → /dev/shm/pdes_<self>_to_<neighbour>
```

Guest RX (a neighbour's packet arrives):

```
PDESEngine 5 µs poll timer
  → pdes_comm_recv     (drains shm recv ring)
  → wwt_recivied_callback   (qemu-pdes/net/pdes-wwt.c)
  → pdes_recv_callback (qemu-pdes/net/pdes-netdev.c)
  → qemu_send_packet
  → guest NIC
```

Same code path, same source files, in both QEMU forks.

## Distributed snapshot

[qemu-pdes/net/pdes-checkpoint.c](qemu-pdes/net/pdes-checkpoint.c) and [qemu-pdes/include/net/pdes-checkpoint.h](qemu-pdes/include/net/pdes-checkpoint.h):

- Every send schedules a delivery via `pdes_inflight_add`; every successful deliver removes it.
- On `savevm`, the master arms the checkpoint and announces it on its next SYNC (`CTRL_CKP_REQUEST` with the round, format and name); every node saves at that quantum round, serialises its in-flight messages to JSON, persists its CPU+memory state via [timing-qemu/middleware/snapvm-external/](timing-qemu/middleware/snapvm-external/) and reports `CTRL_CKP_DONE` back to the master.
- On `loadvm`, `pdes_inflight_restore_and_schedule` reschedules the previously in-flight messages so the run resumes in a coherent state.
- Exit is coordinated the same way: each node announces `CTRL_READY` (timing) or `CTRL_CKP_DONE` after the final FW snapshot (`CTRL_CKP_FINAL`), and the master broadcasts `CTRL_CLEANUP` once everyone is ready.

The checkpoint takes effect at **a quantum-aligned virtual time** — see next section.

## Sampling-unit alignment

Each node has its own sampling unit, but **virtual time is global**, so the sampling units across nodes line up. That alignment comes from the **quantum boundary**, not from the links' `sync` flag:

- `nics[i].sync` controls whether WWT *message-level* sync (the `MSG_TYPE_SYNC` exchange) is required on that link.
- Sampling-unit start/end always happens at a quantum boundary, regardless of `sync`.

That's also why WormCache doesn't have to know about multi-node: when it fires `savevm_cb`, it just signals "snapshot now" and yields to PDES, which lands the actual checkpoint at the next quantum-aligned virtual time. See [WormCache/MULTI_NODE.md](WormCache/MULTI_NODE.md).

## Per-submodule responsibilities (the "hub" view)

One paragraph each. Each submodule has its own `MULTI_NODE.md` for the full story.

- **[qemu-pdes/](qemu-pdes/)** — owns the PDES source (`net/pdes-*.c`, `include/net/pdes-*.h`): engine, WWT, shm communicator, distributed-snapshot drain. Compiled into both QEMU forks; edit it once.
- **[fw-qemu/](fw-qemu/)** ([MULTI_NODE.md](fw-qemu/MULTI_NODE.md)) — the FW fork. Provides virtual time during phases 1–3 via icount. Loads [WormCache](WormCache/) as a `-plugin`. The fork that the `multi` Typer command launches.
- **[timing-qemu/](timing-qemu/)** ([MULTI_NODE.md](timing-qemu/MULTI_NODE.md)) — the timing fork, used in phase 4. Provides virtual time via Flexus cycle count surfaced by the middleware tick — **not** icount.
- **[timing-qemu/middleware/](timing-qemu/middleware/)** ([MULTI_NODE.md](timing-qemu/middleware/MULTI_NODE.md)) — owns the pause handshake (`pause`/`resume`/`is_paused` in `FLEXUS_API_t`) and the virtual-time path (Flexus's `tick` callback into QEMU). `snapvm-external` writes the per-node CPU+memory state during distributed snapshots.
- **[flexus/](flexus/)** ([MULTI_NODE.md](flexus/MULTI_NODE.md)) — **is the clock** in the timing phase. Implements pause/resume/is_paused so PDES (via the middleware) can stall it on a sync boundary. Cycle count from `tick` is what becomes virtual time for PDES.
- **[WormCache/](WormCache/)** ([MULTI_NODE.md](WormCache/MULTI_NODE.md)) — multi-node-naive. The only multi-node-relevant moment is signalling "snapshot now" and yielding to PDES; PDES picks the quantum-aligned virtual time the snapshot lands at. NUMA in WormCache code is intra-chip, not multi-node.

## Python-side dispatch: `sub_experiments` + `mp.Process`

A single `./qflex <phase> -c tests/realrun/multi.yaml` now runs every node in one invocation. The YAML's unnamed `experiment_context` (the group node) carries `_deps_.sub_experiments` listing the per-node leaves; the DI graph builds them all up front. At execute time, `Executor._execute_group` ([commands/executer.py](commands/executer.py)) spawns one `multiprocessing.Process` per sub-experiment whose target sets `executor.experiment_context = sub` and re-enters `executor.execute()`. Each child process re-uses the parent executor (pickled via `mp.Process`) — no executor cloning, no kwargs stashing, no `ParallelExecutor` (that class was removed; this is the universal mechanism for any axis of parallelism).

Per-leaf ordering uses Python-side sentinels under `<group_folder>/.sentinels/`. Each leaf's `_execute_leaf`:

1. Polls `wait_for_nodes` upstream `.started` sentinels (`_wait_for_sentinels`).
2. Calls `experiment_context.prepare_for_execution()` (folder setup + nic args; replaces the side effects that used to live in `create_experiment_context`).
3. Touches its own `<phase>_part<P>_idx<I>_node<N>.started` sentinel.
4. Runs the bash via `subprocess.run`.
5. Touches `.done` on success.

The `_part<P>_idx<I>` suffixes appear when `partition_number` / `idx` are set on the context — so for `run-partition`, two nodes coordinate per-(partition, idx) leaf pair, not per-phase. `wait_for_nodes` is a generic primitive: master sets `[]`, node 1 sets `[0]`, node 3 can set `[2]`, etc. — chained orderings without code changes.

Both `RunPartitionCommand` (per-partition fan-out) and `RunSinglePartitionCommand` (per-idx sequential) now route through this same machinery. The full tree at `./qflex run-partition -c <multi.yaml>` is `top group → node ctx (per-partition fan-out) → partition ctx (per-idx sequential) → idx ctx (RunIdxCommand leaf bash)`.

See [tests/realrun/multi.yaml](tests/realrun/multi.yaml) for the canonical YAML, [tests/](tests/) (one `test_<phase>.py` per pipeline phase, all using the shared `assert_two_node_master_first` helper from [tests/conftest.py](tests/conftest.py)) for the assertions about ordering, and the `executor` and `multi-node` skills for the implementation details.

## Operational gotchas

- **Master must boot first.** Otherwise non-master nodes will silently reuse stale shm rings from a previous run. Enforced in Python now via the `wait_for_nodes` sentinel mechanism above; the master's leaf touches its `.started` sentinel before any waiter can proceed.
- **`--shm-size=64g` and `--pid=host`** on the parent's docker run are required for multi-node. Smaller shm = silent breakage.
- **After a crash, kill the experiment's leftover qemu processes by PID** before retrying (never a blanket `pkill qemu-system-aarch64`: the container shares the host PID namespace); the master removes stale `/dev/shm/pdes*` rings when it starts.
- **One `./qflex` invocation per phase, all nodes.** Use a multi-node YAML (see [tests/realrun/multi.yaml](tests/realrun/multi.yaml)) and the executor fans out automatically.
- **e1000 vs virtio-net-pci.** virtio-net-pci is cheaper — less I/O work simulated/emulated. Pick e1000 for higher fidelity, virtio for speed.
- **`sync` is a bool in `nics`;** only the deprecated `syncs_list` spelling takes `'true'` / `'false'` strings.
- **MAC addresses are derived from `node_number`.** `setup_nic_args()` in [commands/config.py](commands/config.py): `mac=52:54:00:aa:bb:<node_number*10 + i>` — guarantees uniqueness across nodes for up to 10 NICs per node.
- **Telnet monitor port:** if `use_telnet_monitor` is on, the port defaults to `55558 + node_number` so multiple nodes don't collide. For Path A (interaction_script on boot/load), a separate **serial** telnet port defaults to `55600 + node_number` — see the `boot-load-interactive` skill for the rationale (monitor-on-telnet for savevm; serial-on-telnet for the guest console; never multiplexed via Ctrl-A C when an `expect` script is in the loop).
- **`savevm` over the monitor is master-only under multi-node.** PDES `savevm` is announced on the master's next SYNC (`CTRL_CKP_REQUEST`) and every node saves its CPU+memory state at that quantum round as part of the distributed snapshot. Node 0 sends the command; non-master nodes use a *different* `interaction_script` whose job is to keep their QEMU alive (so they can participate in the drain) until the master finishes — typically by polling a sentinel file the master writes after `savevm` returns. Wiring the same `interaction_script` to every leaf when a snapshot is involved is a bug. See the MS boot pair for the canonical split ([conf/MS/expects/boot_savevm_booted_master.exp](conf/MS/expects/boot_savevm_booted_master.exp) for node 0, [conf/MS/expects/boot_savevm_booted_wait.exp](conf/MS/expects/boot_savevm_booted_wait.exp) for the rest) and the `boot-load-interactive` skill for more.

## See also

- [fw-qemu/MULTI_NODE.md](fw-qemu/MULTI_NODE.md) — the FW fork; FW-phase clock source.
- [timing-qemu/MULTI_NODE.md](timing-qemu/MULTI_NODE.md) — timing-phase QEMU; honours pause from PDES.
- [timing-qemu/middleware/MULTI_NODE.md](timing-qemu/middleware/MULTI_NODE.md) — the pause handshake and virtual-time path between QEMU and Flexus.
- [flexus/MULTI_NODE.md](flexus/MULTI_NODE.md) — the cycle-count clock that drives PDES in the timing phase.
- [WormCache/MULTI_NODE.md](WormCache/MULTI_NODE.md) — yields to PDES on snapshot; otherwise multi-node-naive.
- [qemu-pdes/](qemu-pdes/) — the PDES source both forks compile.
