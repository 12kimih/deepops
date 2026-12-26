//! Written by `tools/shared_tables.py` from the Python package's rules and enforcement. Never edited by hand.

use crate::config::Kind;
use crate::rules::Rule;

/// Keys of the rules file, with their kinds.
pub const RULES_KEYS: &[(&str, Kind)] = &[
    ("prometheus_url", Kind::Text),
];

/// Keys of the rules file, with their kinds.
pub const RULES_OPTIONAL: &[(&str, Kind)] = &[
    ("gpu_idle", Kind::Map),
    ("disk", Kind::Map),
    ("scratch", Kind::Map),
    ("container_cache", Kind::Map),
    ("io", Kind::Map),
    ("login", Kind::Map),
    ("login_people", Kind::Map),
    ("login_tmp", Kind::Map),
    ("qos_licenses", Kind::Map),
    ("cpu_job_license", Kind::Text),
    ("ssh", Kind::Map),
    ("queued", Kind::Map),
    ("person_alerts", Kind::List),
    ("ends_dir", Kind::Text),
    ("warn_fraction", Kind::Number),
    ("notify_medium", Kind::Text),
    ("qos_order", Kind::List),
    ("qos_renamed", Kind::Map),
    ("account_order", Kind::List),
    ("job_accounts", Kind::List),
];

/// Keys an older rules file may still have.
pub const RULES_RETIRED: &[&str] = &["submit_policy"];

/// The rules file of a host.
pub const RULES_PATH: &str = "/etc/cluster-tools/usage.json";

/// Every rule, in the order each list has them.
pub const RULES: &[Rule] = &[
    Rule {
        id: "gpu-idle",
        title: "GPU 유휴 잡",
        action: "cancel",
        enforcer: "usage_report",
        settings: &["slurm_usage_report_idle_hours", "slurm_usage_report_idle_util_threshold", "cluster_cancel_idle_gpus"],
        check: "usage gpu",
        anchor: "policy/rules/#gpu-idle",
        group: "Jobs",
    },
    Rule {
        id: "disk",
        title: "스토리지 한도",
        action: "notice, hold",
        enforcer: "disk_report",
        settings: &["cluster_user_warn_fraction", "disk_quota_filesystems", "submit_holds_disk"],
        check: "usage storage",
        anchor: "policy/rules/#disk",
        group: "Storage",
    },
    Rule {
        id: "scratch-purge",
        title: "/scratch 정리",
        action: "purge",
        enforcer: "scratch_space",
        settings: &["scratch_space_stale_days", "scratch_space_grace_days", "scratch_space_purge_above_fill", "scratch_space_purge_down_to_fill", "scratch_space_projects_kept"],
        check: "usage storage",
        anchor: "policy/rules/#scratch",
        group: "Storage",
    },
    Rule {
        id: "io-heavy",
        title: "공유 스토리지 I/O 과다 점유",
        action: "notice, cancel",
        enforcer: "io_report",
        settings: &["slurm_usage_report_io_share", "slurm_usage_report_io_slow_nodes", "slurm_usage_report_io_minutes", "io_fairness_models", "slurm_usage_report_io_cancel_after_hours", "slurm_usage_report_io_cancel_window_hours", "prometheus_nfs_client_slow_ms", "slurm_usage_report_io_cancel_jobs", "slurm_usage_report_io_end_processes"],
        check: "usage io",
        anchor: "policy/rules/#io",
        group: "Storage",
    },
    Rule {
        id: "login-limits",
        title: "로그인 노드 한도",
        action: "limit",
        enforcer: "user_slice",
        settings: &["cluster_tools_user_slice_limits_defaults", "cluster_tools_user_slice_limits", "cluster_tools_user_slice_role_limits"],
        check: "usage login-node",
        anchor: "policy/rules/#login",
        group: "Login nodes",
    },
    Rule {
        id: "ssh-rate",
        title: "SSH 접속 빈도",
        action: "notice, refuse",
        enforcer: "ssh_rate",
        settings: &["ssh_rate_refuse_sessions", "ssh_rate_window_minutes", "ssh_rate_block_minutes", "ssh_rate_block_factor", "ssh_rate_repeat_hours", "ssh_rate_block_max_minutes", "ssh_rate_mode", "cluster_user_warn_fraction"],
        check: "usage",
        anchor: "policy/rules/#ssh-rate",
        group: "Login nodes",
    },
    Rule {
        id: "container-outside-slurm",
        title: "컴퓨팅 노드의 Slurm 잡 밖 컨테이너",
        action: "notice, end",
        enforcer: "person_alerts",
        settings: &["cluster_remove_containers"],
        check: "usage",
        anchor: "policy/rules/#containers",
        group: "Outside jobs",
    },
    Rule {
        id: "container-cache",
        title: "컨테이너 이미지 정리",
        action: "purge",
        enforcer: "container_gc",
        settings: &["container_storage_gc_unused_days", "container_storage_gc_max_used_percent"],
        check: "usage",
        anchor: "policy/rules/#container-cache",
        group: "Storage",
    },
    Rule {
        id: "tunnel",
        title: "터널 프로그램",
        action: "notice, end, refuse",
        enforcer: "person_alerts",
        settings: &["egress_policy_mode", "egress_policy_tunnel_programs", "egress_policy_tunnel_programs_allowed", "cluster_end_tunnels"],
        check: "usage",
        anchor: "policy/rules/#tunnel",
        group: "Network",
    },
    Rule {
        id: "gpu-outside-job",
        title: "Slurm 잡 밖 GPU 프로세스",
        action: "notice, end",
        enforcer: "person_alerts",
        settings: &["cluster_end_gpu_processes"],
        check: "usage",
        anchor: "policy/rules/#gpu-outside-job",
        group: "Outside jobs",
    },
    Rule {
        id: "process-outside-job",
        title: "컴퓨팅 노드의 Slurm 잡 밖 프로세스",
        action: "notice, end",
        enforcer: "person_alerts",
        settings: &["node_user_policy_jobs_only", "cluster_end_processes_outside_jobs"],
        check: "usage",
        anchor: "policy/rules/#process-outside-job",
        group: "Outside jobs",
    },
    Rule {
        id: "login-leftovers",
        title: "로그인 노드 잔여 프로세스",
        action: "notice, end",
        enforcer: "person_alerts",
        settings: &["login_leftovers_former_mode", "login_leftovers_stopped_mode", "login_leftovers_stopped_hours", "login_leftovers_ide_mode", "login_leftovers_ide_hours", "login_leftovers_multiplexer_mode", "login_leftovers_multiplexer_days", "login_leftovers_idle_mode", "login_leftovers_idle_hours", "login_leftovers_zombie_mode", "login_leftovers_zombie_minutes", "login_leftovers_cpu_percent"],
        check: "usage",
        anchor: "policy/rules/#login-leftovers",
        group: "Login nodes",
    },
    Rule {
        id: "login-load",
        title: "로그인 노드 과부하 프로그램",
        action: "notice, end",
        enforcer: "person_alerts",
        settings: &["login_load_polling_mode", "login_load_polling_minutes", "login_load_tree_size_mode", "login_load_tree_size_seconds"],
        check: "usage",
        anchor: "policy/rules/#login-load",
        group: "Login nodes",
    },
    Rule {
        id: "outbound-connections",
        title: "외부 새 접속 빈도",
        action: "notice, refuse",
        enforcer: "person_alerts",
        settings: &["egress_policy_connection_rate", "egress_policy_connection_burst", "egress_policy_denied_tcp_ports"],
        check: "usage",
        anchor: "policy/rules/#outbound-connections",
        group: "Network",
    },
    Rule {
        id: "gpu-per-node",
        title: "노드당 GPU 수",
        action: "notice, cancel",
        enforcer: "person_alerts",
        settings: &["slurm_job_submit_policy", "cluster_cancel_gpu_per_node"],
        check: "usage",
        anchor: "policy/rules/#gpu-per-node",
        group: "Jobs",
    },
    Rule {
        id: "unrunnable-job",
        title: "실행 불가 잡",
        action: "cancel",
        enforcer: "person_alerts",
        settings: &["cluster_cancel_unrunnable_jobs"],
        check: "usage",
        anchor: "policy/rules/#unrunnable-job",
        group: "Jobs",
    },
    Rule {
        id: "running-limits",
        title: "실행 자원 한도",
        action: "limit",
        enforcer: "slurm",
        settings: &["max_tres_per_user, max_jobs_per_user, grp_tres (accounting.yml)", "MaxTRESPerUser, MaxJobsPerUser, GrpTRES (a QoS)"],
        check: "usage submit",
        anchor: "policy/rules/#running",
        group: "Jobs",
    },
    Rule {
        id: "queued-jobs",
        title: "제출 잡 한도",
        action: "refuse",
        enforcer: "slurm",
        settings: &["max_submit_jobs (accounting.yml)", "MaxSubmitJobsPerUser (a QoS)"],
        check: "usage submit",
        anchor: "policy/rules/#submit",
        group: "Jobs",
    },
    Rule {
        id: "membership-end",
        title: "계정 종료",
        action: "hold",
        enforcer: "submit_holds",
        settings: &["people (ends)", "people_leave_grace_days"],
        check: "usage submit",
        anchor: "policy/rules/#leave",
        group: "Account",
    },
];

/// The states a rule can be in for a person.
pub const RULE_STATES: &[&str] = &["ok", "warn", "act", "off", "elsewhere", "?"];

/// What the rules are about, in the order a person reads them.
pub const GROUPS: &[&str] = &["Jobs", "Storage", "Login nodes", "Outside jobs", "Network", "Account"];

/// The Python's `rules.BARRED`.
pub const BARRED: &str = "금지";

/// The Python's `rules.MUST_STOP`.
pub const MUST_STOP: &str = "금지 (종료 필요)";

/// The Python's `rules.RULE`.
pub const RULE: &str = "규정:";

/// How full a limit is a warning, for a rules file that does not say.
pub const NEAR: f64 = 0.9;

/// What a tool that runs only when its rule is on reads.
pub const MODES: &[&str] = &["enforce", "report"];

/// What a site sets a rule to.
pub const SETTINGS: &[&str] = &["enforce", "report", "off"];

/// How a rule on report says that nothing is taken yet.
pub const REPORT_ONLY: &str = "시행 전 (기록만)";
