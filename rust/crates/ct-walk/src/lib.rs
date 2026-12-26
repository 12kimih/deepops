//! Trees of files on a filesystem: walked once, sized by folder, judged by when they were used.

mod folders;
mod matching;
mod mounts;
#[expect(unreachable_pub, reason = "written by a tool that does not know which of them the crate shows")]
#[allow(clippy::unreadable_literal, clippy::doc_markdown, reason = "written by a tool, from the Python")]
#[rustfmt::skip]
mod tables;
mod walk;

pub use folders::{Candidate, Folders, Rest, SIZED_TOP, Sized, candidate_values, project_values};
pub use matching::{has_magic, matching, names_in};
pub use mounts::{MOUNTINFO, Mount, Mounts, is_network, is_parallel, mount_of, table, unescaped};
pub use walk::{Clock, Known, clock_known, directory_use, last_use, names, open_directory, walk};
