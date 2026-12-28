//! Written by `tools/shared_tables.py` from the Python package's vocab, slurm and sizes. Never edited by hand.

/// The state and QoS of a GPU a process outside any job uses.
pub const OUTSIDE_SLURM: &str = "unmanaged";

/// What a list of the past calls a `QoS` or a partition the site no longer has.
pub const PAST: &str = "earlier";

/// NVIDIA's generations, the oldest first, the models of each in order.
pub const GPU_GENERATIONS: &[&[&str]] = &[
    &["titan", "k80"], // sensitive-guard: allow (NVIDIA's models, not a site's)
    &["titan_x"], // sensitive-guard: allow (NVIDIA's models, not a site's)
    &["1080", "titan_xp", "p100", "p40"], // sensitive-guard: allow (NVIDIA's models, not a site's)
    &["titan_v", "v100"], // sensitive-guard: allow (NVIDIA's models, not a site's)
    &["2080", "titan_rtx", "t4", "rtx_6000", "rtx_8000"], // sensitive-guard: allow (NVIDIA's models, not a site's)
    &["3080", "3090", "a100", "a6000", "a40", "a10", "a30"], // sensitive-guard: allow (NVIDIA's models, not a site's)
    &["h100", "h200"], // sensitive-guard: allow (NVIDIA's models, not a site's)
    &["4080", "4090", "6000_ada", "l40", "l4", "l40s"], // sensitive-guard: allow (NVIDIA's models, not a site's)
    &["5080", "5090", "pro_4000", "pro_4500", "pro_5000", "pro_6000", "b200", "gb200", "b300", "gb300"], // sensitive-guard: allow (NVIDIA's models, not a site's)
];

/// The models in the order a name is searched for them.
pub const GPU_LOOKUP: &[&str] = &[
    "6000_ada", "titan_rtx", "titan_xp", "rtx_6000", "rtx_8000", "pro_4000", "pro_4500", "pro_5000", "pro_6000", "titan_x", "titan_v", "titan", "a6000", "gb200", "gb300", "1080", "p100", "v100", "2080", "3080", "3090", "a100", "h100", "h200", "4080", "4090", "l40s", "5080", "5090", "b200", "b300", "k80", "p40", "a40", "a10", "a30", "l40", "t4", "l4", // sensitive-guard: allow (NVIDIA's models, not a site's)
];

/// The tiers a QoS is shown by, the last served first.
pub const QOS_TIERS: &[&str] = &["low", "medium", "high"];

/// The first words of QoS names in order.
pub const QOS_ORDER: &[&str] = &["low", "medium", "high", "urgent"];

/// The words a node's state is one of.
pub const NODE_CLASSES: &[&str] = &["idle", "mix", "alloc", "maint", "drain", "down"];

/// The classes that still take new work.
pub const OPEN_CLASSES: &[&str] = &["alloc", "idle", "mix"];

/// Flags of a node nobody can use.
pub const DOWN: &[&str] = &["DOWN", "ERROR", "FAIL", "FAILING", "FUTURE", "INACTIVE", "INVAL", "INVALID", "INVALID_REG", "NOT_RESPONDING", "UNKNOWN"];

/// Flags of a node closed to new jobs.
pub const DRAIN: &[&str] = &["DRAIN", "DRAINED", "DRAINING", "REBOOT_ISSUED"];

/// The class of a node's base state.
pub const BASE: &[(&str, &str)] = &[
    ("IDLE", "idle"),
    ("MIXED", "mix"),
    ("ALLOCATED", "alloc"),
    ("COMPLETING", "alloc"),
    ("BLOCKED", "alloc"),
];

/// What each class means.
pub const NODE_HELP: &[(&str, &str)] = &[
    ("idle", "no jobs; takes work (a powered-down cloud node counts)"),
    ("mix", "running jobs, with room for more"),
    ("alloc", "fully allocated"),
    ("maint", "in a maintenance reservation: only its jobs start until the window ends"),
    ("drain", "closed to new jobs by an admin (drained, draining, rebooting)"),
    ("down", "unusable: down, not responding, failed, or registered wrongly"),
];

/// A job's state as a Korean sentence says it.
pub const JOB_STATE_KO: &[(&str, &str)] = &[
    ("COMPLETED", "완료"),
    ("FAILED", "실패"),
    ("CANCELLED", "취소"),
    ("TIMEOUT", "시간 초과"),
    ("OUT_OF_MEMORY", "메모리 부족"),
    ("NODE_FAIL", "노드 장애"),
    ("PREEMPTED", "선점"),
    ("BOOT_FAIL", "부팅 실패"),
    ("DEADLINE", "마감 시각 초과"),
    ("RUNNING", "실행 중"),
    ("PENDING", "대기 중"),
    ("BEGIN", "시작"),
    ("END", "종료"),
    ("FAIL", "실패"),
    ("REQUEUE", "다시 대기"),
    ("STAGE_OUT", "결과 전송"),
];

/// squeue's code for each state of a job.
pub const JOB_CODES: &[(&str, &str)] = &[
    ("PENDING", "PD"),
    ("RUNNING", "R"),
    ("SUSPENDED", "S"),
    ("COMPLETING", "CG"),
    ("COMPLETED", "CD"),
    ("CONFIGURING", "CF"),
    ("CANCELLED", "CA"),
    ("FAILED", "F"),
    ("TIMEOUT", "TO"),
    ("PREEMPTED", "PR"),
    ("NODE_FAIL", "NF"),
    ("BOOT_FAIL", "BF"),
    ("DEADLINE", "DL"),
    ("OUT_OF_MEMORY", "OOM"),
    ("STOPPED", "ST"),
    ("RESIZING", "RS"),
    ("REQUEUED", "RQ"),
    ("REQUEUE_HOLD", "RH"),
    ("REQUEUE_FED", "RF"),
    ("RESV_DEL_HOLD", "RD"),
    ("SPECIAL_EXIT", "SE"),
    ("SIGNALING", "SI"),
    ("STAGE_OUT", "SO"),
    ("REVOKED", "RV"),
];

/// States that still own their allocation.
pub const JOB_HOLDS: &[&str] = &["COMPLETING", "CONFIGURING", "RESIZING", "RUNNING", "SIGNALING", "STAGE_OUT", "STOPPED", "SUSPENDED"];

/// States of a job that has ended.
pub const JOB_FINISHED: &[&str] = &["BOOT_FAIL", "CANCELLED", "COMPLETED", "DEADLINE", "FAILED", "NODE_FAIL", "OUT_OF_MEMORY", "PREEMPTED", "REVOKED", "TIMEOUT"];

/// Reasons a job ended, never one to wait.
pub const ENDED_REASONS: &[&str] = &["DeadLine", "InactiveLimit", "NonZeroExitCode", "OutOfMemory", "RaisedSignal", "SystemFailure", "TimeLimit"];

/// The families of pending reasons, in order.
pub const REASON_CLASSES: &[&str] = &["wait", "limit", "over", "nodes", "start", "held", "error"];

/// The patterns of each family, tried in order.
pub const REASON_RULES: &[(&str, &[&str])] = &[
    ("wait", &["Priority", "Resources", "None", "Prolog", "Licenses", "Cleaning", "SchedDefer", "FedJobLock", "MpiPortsBusy", "NvidiaImexChannels", "BurstBuffer*", ""]),
    ("error", &["*NeverSatisfied*", "*Invalid*", "*NotAllowed*", "BadConstraints", "JobLaunchFailure"]),
    ("over", &["*PerJob*", "*PerNode*", "QOSMin*", "PartitionTimeLimit", "PartitionNodeLimit", "PartitionCpuLimit", "PartitionConfig", "MaxMemPerLimit"]),
    ("limit", &["QOSGrp*", "AssocGrp*", "QOSMax*", "AssocMax*", "Max*PerAccount", "Max*PerUser", "*JobsLimit", "AccountingPolicy", "Association*Limit", "QOS*Limit", "QOSUsageThreshold", "JobArrayTaskLimit"]),
    ("nodes", &["ReqNodeNotAvail", "Reservation*", "PartitionDown", "PartitionInactive", "HRESDisabled", "NodeDown", "Constraints", "MaxPoweredUpNodes"]),
    ("start", &["Dependency", "BeginTime"]),
    ("held", &["JobHeld*", "JobHoldMaxRequeue"]),
];

/// Each family's title.
pub const REASON_TITLE: &[(&str, &str)] = &[
    ("wait", "waiting its turn"),
    ("limit", "limit reached"),
    ("over", "request over a limit"),
    ("nodes", "nodes unavailable"),
    ("start", "start condition"),
    ("held", "held"),
    ("error", "cannot run"),
    ("other", "other"),
];

/// Codes each family has, for the help.
pub const REASON_CODES: &[(&str, &str)] = &[
    ("wait", "Priority, Resources"),
    ("limit", "QOSGrp*, AssocGrp*, QOSMax*PerUser"),
    ("over", "QOSMax*PerJob, AssocMax*PerJob, PartitionTimeLimit"),
    ("nodes", "ReqNodeNotAvail, Reservation, PartitionDown"),
    ("start", "Dependency, BeginTime"),
    ("held", "JobHeldUser, JobHeldAdmin"),
    ("error", "DependencyNeverSatisfied, Invalid*, BadConstraints"),
];

/// What each family means.
pub const REASON_HELP: &[(&str, &str)] = &[
    ("wait", "higher-priority jobs are ahead, or the resources are in use; it starts on its own"),
    ("limit", "a QoS or account total is used up; it starts once other jobs under it finish (see qos)"),
    ("over", "the request exceeds a per-job limit; it will not start until the request changes"),
    ("nodes", "the nodes it needs are down, drained or reserved"),
    ("start", "waiting for another job (Dependency) or a start time (BeginTime)"),
    ("held", "held by its owner or an admin; scontrol release <jobid> lets it run"),
    ("error", "cannot run as submitted; scontrol show job <jobid> says why"),
];

/// The Python's `vocab.REASON_JOIN`.
pub const REASON_JOIN: &str = " : ";

/// The Python's `vocab.UNRUNNABLE`.
pub const UNRUNNABLE: &str = "BadConstraints";

/// The Python's `vocab.UNRUNNABLE_KO`.
pub const UNRUNNABLE_KO: &str = "실행 불가";

/// The Python's `vocab.IO_SHARE`.
pub const IO_SHARE: &str = "I/O 점유율";

/// The Python's `vocab.IO_OVER`.
pub const IO_OVER: &str = "I/O 과다 점유";

/// The Python's `vocab.RULE_CANCEL_MARK`.
pub const RULE_CANCEL_MARK: &str = "cluster-rule-cancel";

/// Slurm's reasons for a job of more CPUs a node than its partition lets it have.
pub const OVER_CPU_LIMIT: &[&str] = &["PartitionConfig", "PartitionCpuLimit"];

/// The end of the name of a partition's twin for CPU jobs.
pub const TWIN: &str = ".cpu";

/// Seconds a Slurm client may take.
pub const TIMEOUT: u64 = 20;

/// How often one program may ask Slurm the same question.
pub const ASK_SECONDS: u64 = 2;

/// The host's shared Slurm read.
pub const SHARE_SOCKET: &str = "/run/slurm-share/slurm-share.sock";

/// The variable that names another socket, empty for none.
pub const SHARE_ENV: &str = "CLUSTER_TOOLS_SLURM_SHARE";

use crate::read::Query;

/// Every read of Slurm, and the fields relied on in it.
pub const QUERIES: &[Query] = &[
    Query {
        kind: "nodes",
        command: &["scontrol", "--all", "--json", "show", "nodes"],
        list: "nodes",
        fields: &["name", "state", "partitions", "cpus", "alloc_cpus", "effective_cpus", "real_memory", "alloc_memory", "specialized_memory", "threads", "res_cores_per_gpu", "gpu_spec", "gres", "tres", "tres_used", "reason", "reason_set_by_user", "reason_changed_at", "address", "boot_time", "reservation"],
        shared: true,
        of_one_cluster: false,
    },
    Query {
        kind: "partitions",
        command: &["scontrol", "--all", "--json", "show", "partitions"],
        list: "partitions",
        fields: &["name", "partition", "nodes", "qos", "maximums"],
        shared: true,
        of_one_cluster: false,
    },
    Query {
        kind: "jobs",
        command: &["scontrol", "--all", "--json", "show", "jobs"],
        list: "jobs",
        fields: &["job_id", "name", "user_name", "account", "partition", "qos", "job_state", "state_reason", "state_description", "nodes", "node_count", "cpus", "tres_req_str", "tres_alloc_str", "tres_per_node", "array_job_id", "array_task_id", "array_task_string", "het_job_id", "het_job_offset", "time_limit", "start_time", "submit_time", "priority", "tasks", "cpus_per_task", "cpus_per_tres", "memory_per_cpu", "licenses", "job_resources", "end_time", "suspend_time", "admin_comment"],
        shared: true,
        of_one_cluster: false,
    },
    Query {
        kind: "jobs_detail",
        command: &["scontrol", "--all", "-d", "--json", "show", "jobs"],
        list: "jobs",
        fields: &["job_id", "name", "user_name", "account", "partition", "qos", "job_state", "state_reason", "state_description", "nodes", "node_count", "cpus", "tres_req_str", "tres_alloc_str", "tres_per_node", "array_job_id", "array_task_id", "array_task_string", "het_job_id", "het_job_offset", "time_limit", "start_time", "submit_time", "priority", "tasks", "cpus_per_task", "cpus_per_tres", "memory_per_cpu", "licenses", "job_resources", "end_time", "suspend_time", "admin_comment", "gres_detail"],
        shared: false,
        of_one_cluster: false,
    },
    Query {
        kind: "reservations",
        command: &["scontrol", "--all", "--json", "show", "reservations"],
        list: "reservations",
        fields: &["name", "node_list", "start_time", "end_time"],
        shared: false,
        of_one_cluster: false,
    },
    Query {
        kind: "qos",
        command: &["sacctmgr", "--json", "show", "qos"],
        list: "qos",
        fields: &["name", "description", "priority", "preempt", "flags", "limits"],
        shared: false,
        of_one_cluster: false,
    },
    Query {
        kind: "config",
        command: &["scontrol", "--json", "show", "config"],
        list: "slurm_conf",
        fields: &["SelectTypeParameters", "PreemptType", "PreemptMode"],
        shared: false,
        of_one_cluster: false,
    },
    Query {
        kind: "associations",
        command: &["sacctmgr", "--json", "show", "assoc"],
        list: "associations",
        fields: &["cluster", "account", "parent_account", "user", "qos", "default", "is_default"],
        shared: false,
        of_one_cluster: true,
    },
    Query {
        kind: "accounting",
        command: &["sacct", "--json", "--clusters=all", "-j"],
        list: "jobs",
        fields: &["cluster", "job_id", "user", "account", "partition", "nodes", "state", "time", "array", "steps", "tres"],
        shared: false,
        of_one_cluster: false,
    },
    Query {
        kind: "usage",
        command: &["sacct", "--json", "--clusters=all", "--allusers", "--allocations", "--duplicates"],
        list: "jobs",
        fields: &["cluster", "job_id", "user", "account", "partition", "time", "tres", "qos"],
        shared: false,
        of_one_cluster: false,
    },
    Query {
        kind: "clusters",
        command: &["sacctmgr", "--json", "show", "clusters"],
        list: "clusters",
        fields: &["name", "controller"],
        shared: false,
        of_one_cluster: false,
    },
];

use crate::sizes::Form;

/// Each tool's way of writing a size.
pub const FORMS: &[Form] = &[
    Form {
        name: "systemd",
        reader: "systemd (systemd.resource-control(5), journald.conf(5))",
        units: &[("", 1), ("B", 1), ("K", 1024), ("M", 1048576), ("G", 1073741824), ("T", 1099511627776), ("P", 1125899906842624), ("E", 1152921504606846976)],
        decimal: &[],
        bare: 1,
        fold: false,
        percent: true,
        fractions: true,
    },
    Form {
        name: "docker",
        reader: "Docker (go-units RAMInBytes: k, m, g, t, p, base 1024, \"b\" or \"ib\" after)",
        units: &[("", 1), ("B", 1), ("K", 1024), ("KB", 1024), ("KIB", 1024), ("M", 1048576), ("MB", 1048576), ("MIB", 1048576), ("G", 1073741824), ("GB", 1073741824), ("GIB", 1073741824), ("T", 1099511627776), ("TB", 1099511627776), ("TIB", 1099511627776), ("P", 1125899906842624), ("PB", 1125899906842624), ("PIB", 1125899906842624)],
        decimal: &[],
        bare: 1,
        fold: true,
        percent: false,
        fractions: true,
    },
    Form {
        name: "prometheus",
        reader: "Prometheus (B, KB, MB, GB, TB, PB, EB, powers of 2: 128GB is 128 GiB)",
        units: &[("B", 1), ("KB", 1024), ("KiB", 1024), ("MB", 1048576), ("MiB", 1048576), ("GB", 1073741824), ("GiB", 1073741824), ("TB", 1099511627776), ("TiB", 1099511627776), ("PB", 1125899906842624), ("PiB", 1125899906842624), ("EB", 1152921504606846976), ("EiB", 1152921504606846976)],
        decimal: &[],
        bare: 0,
        fold: false,
        percent: false,
        fractions: false,
    },
    Form {
        name: "kubernetes",
        reader: "Kubernetes (quantities: Ki, Mi, Gi, Ti binary; k, M, G, T decimal)",
        units: &[("", 1), ("Ki", 1024), ("Mi", 1048576), ("Gi", 1073741824), ("Ti", 1099511627776), ("Pi", 1125899906842624), ("Ei", 1152921504606846976)],
        decimal: &[("k", 1000), ("M", 1000000), ("G", 1000000000), ("T", 1000000000000), ("P", 1000000000000000), ("E", 1000000000000000000)],
        bare: 1,
        fold: false,
        percent: false,
        fractions: true,
    },
    Form {
        name: "nginx",
        reader: "nginx (k, m, g in either case, base 1024)",
        units: &[("", 1), ("K", 1024), ("M", 1048576), ("G", 1073741824)],
        decimal: &[],
        bare: 1,
        fold: true,
        percent: false,
        fractions: false,
    },
    Form {
        name: "galera",
        reader: "Galera (wsrep_provider_options: k, m, g, t in either case, base 1024)",
        units: &[("", 1), ("K", 1024), ("M", 1048576), ("G", 1073741824), ("T", 1099511627776)],
        decimal: &[],
        bare: 1,
        fold: true,
        percent: false,
        fractions: false,
    },
    Form {
        name: "rsyslog",
        reader: "rsyslog (k, m, g, t base 1024; K, M, G, T base 1000)",
        units: &[("", 1), ("k", 1024), ("m", 1048576), ("g", 1073741824), ("t", 1099511627776), ("p", 1125899906842624), ("e", 1152921504606846976)],
        decimal: &[("K", 1000), ("M", 1000000), ("G", 1000000000), ("T", 1000000000000), ("P", 1000000000000000), ("E", 1000000000000000000)],
        bare: 1,
        fold: false,
        percent: false,
        fractions: false,
    },
    Form {
        name: "victorialogs",
        reader: "VictoriaLogs (KiB, MiB, GiB, TiB base 1024; KB, MB, GB, TB base 1000)",
        units: &[("", 1), ("KIB", 1024), ("MIB", 1048576), ("GIB", 1073741824), ("TIB", 1099511627776)],
        decimal: &[("KB", 1000), ("MB", 1000000), ("GB", 1000000000), ("TB", 1000000000000)],
        bare: 1,
        fold: true,
        percent: false,
        fractions: true,
    },
    Form {
        name: "kernel",
        reader: "the kernel (memparse: k, m, g, t, p, e in either case, base 1024)",
        units: &[("", 1), ("K", 1024), ("M", 1048576), ("G", 1073741824), ("T", 1099511627776), ("P", 1125899906842624), ("E", 1152921504606846976)],
        decimal: &[],
        bare: 1,
        fold: true,
        percent: true,
        fractions: false,
    },
    Form {
        name: "dnf",
        reader: "dnf (dnf.conf(5) storage size: bytes, or k, M, G, base 1024)",
        units: &[("", 1), ("k", 1024), ("M", 1048576), ("G", 1073741824)],
        decimal: &[],
        bare: 1,
        fold: false,
        percent: true,
        fractions: true,
    },
    Form {
        name: "human_to_bytes",
        reader: "Ansible (human_to_bytes: K, M, G, T, P, E, an optional B, base 1024)",
        units: &[("", 1), ("B", 1), ("K", 1024), ("KB", 1024), ("M", 1048576), ("MB", 1048576), ("G", 1073741824), ("GB", 1073741824), ("T", 1099511627776), ("TB", 1099511627776), ("P", 1125899906842624), ("PB", 1125899906842624), ("E", 1152921504606846976), ("EB", 1152921504606846976)],
        decimal: &[],
        bare: 1,
        fold: true,
        percent: false,
        fractions: true,
    },
    Form {
        name: "quota",
        reader: "quota limits (setquota, mmsetquota: KiB, or K, M, G, T, base 1024)",
        units: &[("", 1024), ("K", 1024), ("M", 1048576), ("G", 1073741824), ("T", 1099511627776)],
        decimal: &[],
        bare: 1024,
        fold: false,
        percent: false,
        fractions: false,
    },
    Form {
        name: "slurm",
        reader: "Slurm (MiB, or K, M, G, T, P, E, base 1024)",
        units: &[("", 1048576), ("K", 1024), ("M", 1048576), ("G", 1073741824), ("T", 1099511627776), ("P", 1125899906842624), ("E", 1152921504606846976)],
        decimal: &[],
        bare: 1048576,
        fold: true,
        percent: false,
        fractions: true,
    },
    Form {
        name: "people",
        reader: "a size as people write it (120G, 1.5T, 800MiB: base 1024)",
        units: &[("", 1), ("B", 1), ("K", 1024), ("KB", 1024), ("KIB", 1024), ("M", 1048576), ("MB", 1048576), ("MIB", 1048576), ("G", 1073741824), ("GB", 1073741824), ("GIB", 1073741824), ("T", 1099511627776), ("TB", 1099511627776), ("TIB", 1099511627776), ("P", 1125899906842624), ("PB", 1125899906842624), ("PIB", 1125899906842624), ("E", 1152921504606846976), ("EB", 1152921504606846976), ("EIB", 1152921504606846976)],
        decimal: &[],
        bare: 1,
        fold: true,
        percent: false,
        fractions: true,
    },
    Form {
        name: "bytes",
        reader: "a number of bytes",
        units: &[("", 1)],
        decimal: &[],
        bare: 1,
        fold: false,
        percent: false,
        fractions: false,
    },
    Form {
        name: "KiB",
        reader: "a number of KiB",
        units: &[("", 1024)],
        decimal: &[],
        bare: 1024,
        fold: false,
        percent: false,
        fractions: false,
    },
    Form {
        name: "MiB",
        reader: "a number of MiB",
        units: &[("", 1048576)],
        decimal: &[],
        bare: 1048576,
        fold: false,
        percent: false,
        fractions: false,
    },
    Form {
        name: "GiB",
        reader: "a number of GiB",
        units: &[("", 1073741824)],
        decimal: &[],
        bare: 1073741824,
        fold: false,
        percent: false,
        fractions: false,
    },
];

/// Values that set no size.
pub const NO_SIZE: &[&str] = &["", "0", "infinity", "none", "unlimited"];
