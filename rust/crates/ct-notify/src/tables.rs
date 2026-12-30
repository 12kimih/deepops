//! Written by `tools/shared_tables.py` from the Python package's emoji, cards, notices and slack. Never edited by hand.

/// Before the title of a usage report.
pub const REPORT: &str = ":bar_chart:";

/// The mark of a rule's state, empty for one that needs nothing.
pub const STATE: &[(&str, &str)] = &[
    ("ok", ""),
    ("warn", ":large_orange_circle:"),
    ("act", ":red_circle:"),
    ("off", ""),
    ("elsewhere", ""),
    ("?", ""),
];

/// The mark of an alert's severity, and of one resolved.
pub const ALERT: &[(&str, &str)] = &[
    ("critical", ":red_circle:"),
    ("warning", ":large_orange_circle:"),
    ("info", ":large_blue_circle:"),
    ("resolved", ":white_check_mark:"),
];

/// The word of an alert's severity, the worst first.
pub const SEVERITY: &[(&str, &str)] = &[
    ("critical", "Critical"),
    ("warning", "Warning"),
    ("info", "Notice"),
];

/// The title of each section and list.
pub const TITLES: &[(&str, &str)] = &[
    ("top", "Top users"),
    ("past_users", "Users over the warning level"),
    ("past_projects", "Projects over the warning level"),
    ("per_user", "Usage by user"),
    ("per_project", "Usage by project"),
    ("other_accounts", "System and other accounts"),
    ("cleanup", "Cleanup candidates"),
    ("idle_jobs", "Idle GPU jobs"),
    ("cancelled", "Auto-cancelled jobs and processes"),
    ("down_nodes", "Unavailable nodes"),
    ("pending_jobs", "Pending jobs"),
    ("peak_pending_jobs", "Peak pending jobs"),
    ("running_jobs", "Running GPU jobs by user"),
    ("by_kind", "GPU hours by type and QoS"),
    ("by_type", "GPU hours by type"),
    ("open_alerts", "Open alerts"),
    ("missing", "Missing figures"),
    ("limits_ahead", "Upcoming limits"),
];

/// What each status message is the status of, and its period's word.
pub const STATUS_MESSAGES: &[(&str, (&str, &str))] = &[
    ("usage", ("GPU", "Daily")),
    ("weekly", ("GPU", "Weekly")),
    ("monthly", ("GPU", "Monthly")),
    ("disk", ("storage", "Daily")),
];

/// What a status message's title ends with.
pub const STATUS: &str = "usage";

/// Each day log's name, then what one entry is and what more are.
pub const DAY_LOGS: &[(&str, (&str, &str, &str))] = &[
    ("dm-log", ("Notices to people", "notice", "notices")),
    ("delete-log", ("Delete log", "delete", "deletes")),
    ("data-log", ("Data removal log", "shared entry removed", "shared entries removed")),
    ("data-would-log", ("Data removal preview", "shared entry the cleanup would remove", "shared entries the cleanup would remove")),
];

/// The header of each column of a status message's table, and whether it holds figures.
pub const COLUMNS: &[(&str, (&str, bool))] = &[
    ("user", ("User", false)),
    ("account", ("Account", false)),
    ("project", ("Project", false)),
    ("place", ("Location", false)),
    ("server", ("Server", false)),
    ("mount", ("Mount", false)),
    ("kind", ("Type", false)),
    ("folder", ("Folder", false)),
    ("owner", ("Owner", false)),
    ("gpu", ("GPU", false)),
    ("qos", ("QoS", false)),
    ("top", ("Top users", false)),
    ("node", ("Node", false)),
    ("state", ("State", false)),
    ("since", ("Since", false)),
    ("by", ("Set by", false)),
    ("reason", ("Reason", false)),
    ("util", ("Util", false)),
    ("used", ("Used", true)),
    ("size", ("Size", true)),
    ("full", ("Use%", false)),
    ("day", ("1 day", true)),
    ("warn", ("Warn", true)),
    ("limit", ("Limit", true)),
    ("unused", ("Unused", true)),
    ("gpus", ("GPUs", true)),
    ("jobs", ("Jobs", true)),
    ("wait", ("Longest wait", true)),
    ("hours", ("Hours", true)),
    ("total", ("Total", true)),
    ("idle", ("Idle", true)),
];

/// The columns whose cells are people.
pub const PEOPLE: &[&str] = &["user", "owner"];

use crate::notices::Kind;

/// What each kind of notice is of.
pub const KINDS: &[(&str, Kind)] = &[
    ("ssh-block", Kind::State),
    ("outbound-connections", Kind::State),
    ("disk-hard", Kind::State),
    ("tunnel", Kind::Action),
    ("gpu-outside-job", Kind::Action),
    ("process-outside-job", Kind::Action),
    ("login-leftovers", Kind::Action),
    ("login-load", Kind::Action),
    ("container-outside-slurm", Kind::Action),
    ("gpu-per-node", Kind::Action),
    ("unrunnable-job", Kind::Action),
    ("login-limits", Kind::Action),
    ("scratch-purge", Kind::Event),
    ("maintenance-cancel", Kind::Event),
    ("maintenance-cancelled", Kind::Action),
    ("maintenance-move", Kind::Event),
];

/// The Web API methods known to reach no person.
pub const REACHES_NOBODY: &[&str] = &["apps.connectManager", "apps.manifest.export", "apps.manifest.update", "auth.test", "bookmarks.add", "bookmarks.edit", "bookmarks.list", "bookmarks.remove", "bots.info", "canvases.delete", "chat.delete", "chat.getPermalink", "conversations.history", "conversations.info", "conversations.list", "conversations.replies", "conversations.setPurpose", "conversations.setTopic", "pins.add", "pins.remove", "usergroups.list", "users.lookupByEmail"];

/// Those that go by their place and what they say.
pub const POSTS: &[&str] = &["chat.postMessage", "chat.update"];

/// Those that write a canvas, which go so too.
pub const CANVASES: &[&str] = &["canvases.create", "canvases.edit", "conversations.canvases.create"];

/// What the client itself gives a post or an edit.
pub const POST_PARAMS: &[&str] = &["attachments", "blocks", "channel", "metadata", "text", "thread_ts", "ts", "unfurl_links", "unfurl_media"];

/// The language of each role a channel has, and of a DM.
pub const LANGUAGE: &[(&str, &str)] = &[
    ("admin", "en"),
    ("status", "en"),
    ("help", "ko"),
    ("announce", "ko"),
    ("dm", "ko"),
];
