//! Written by `tools/shared_tables.py` from the Python package's earlier_titles. Never edited by hand.

/// The titles each status message had before, newest first.
pub const STATUS: &[(&str, &[&str])] = &[
    ("usage", &["GPU usage", "GPU 사용 현황", "일간 GPU 사용"]),
    ("weekly", &["주간 GPU 사용 현황", "주간 GPU 사용"]),
    ("monthly", &["월간 GPU 사용 현황"]),
    ("disk", &["Storage usage", "스토리지 사용 현황", "디스크 사용 현황", "디스크 사용량"]),
];
