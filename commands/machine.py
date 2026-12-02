from pydantic import BaseModel


class Machine(BaseModel):
    """
    Microarchitecture knobs shared by timing.cfg (Flexus), parameter.rs (WormCache) and flexus_configuration.json,
    so the three always describe the same machine. Defaults are main's Neoverse N1 description; a YAML `machine:`
    dict (or CLI `--machine key=value,...`) overrides single keys. Template keys are the upper-cased field names.
    """
    # caches, TLBs, predictors: sets x ways of 64 B lines
    btb_set: int = 2048
    btb_way: int = 3
    l1i_set: int = 256
    l1i_way: int = 4
    l1d_set: int = 256
    l1d_way: int = 4
    itlb_assoc: int = 64
    dtlb_assoc: int = 64
    stlb_set: int = 256
    stlb_way: int = 5
    sms_prefetching: bool = True
    sms_pht_set: int = 1024
    sms_pht_way: int = 16
    # clock Flexus counts its cycles on (cycles= and the stats interval); cores run at machine_freq_ghz
    uncore_freq_ghz: float = 1.0
    # front end
    fag_faddrs: int = 4
    fag_bpreds: int = 1
    ufetch_faq: int = 32
    ufetch_flines: int = 1
    ufetch_finst: int = 4
    ufetch_miss_queue_size: int = 32
    decoder_fiq: int = 32
    decoder_dispatch: int = 4
    # core
    uarch_rob: int = 128
    uarch_sb: int = 72
    uarch_naw_bypass_sb: int = 1
    uarch_retire: int = 8
    uarch_num_int_alu: int = 3
    uarch_legacy_timing: int = 0
    uarch_int_alu_op_pipeline_reset_time: int = 0
    uarch_int_mult_op_latency: int = 2
    uarch_int_mult_op_pipeline_reset_time: int = 0
    uarch_int_div_op_latency: int = 6
    uarch_int_div_op_pipeline_reset_time: int = 0
    uarch_num_fp_alu: int = 0
    uarch_fp_add_op_pipeline_reset_time: int = 0
    uarch_fp_cmp_op_pipeline_reset_time: int = 0
    uarch_fp_cvt_op_pipeline_reset_time: int = 0
    uarch_num_fp_mult: int = 0
    uarch_fp_mult_op_pipeline_reset_time: int = 0
    uarch_fp_div_op_pipeline_reset_time: int = 0
    uarch_fp_sqrt_op_pipeline_reset_time: int = 0
    # cache pipelines
    l1d_tag_lat: int = 0
    l1d_dup_tag_issue_lat: int = 0
    l1d_data_lat: int = 0
    l1d_data_issue_lat: int = 0
    l1d_maf_issue_lat: int = 0
    l2_tag_lat: int = 2
    l2_tag_issue_lat: int = 0
    l2_data_lat: int = 2
    l2_data_issue_lat: int = 0

    @classmethod
    def from_cli(cls, s: str) -> dict:
        """CLI spelling: key=value pairs separated by commas, e.g. uarch_rob=140,sms_prefetching=false."""
        pairs = dict(part.strip().split("=", 1) for part in s.split(",") if part.strip())
        # only the given keys, typed by the model, so the dict merges over YAML without resetting the rest
        return cls(**pairs).model_dump(include=set(pairs))
