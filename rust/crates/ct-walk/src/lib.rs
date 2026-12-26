//! Trees of files on a filesystem: walked once, sized by folder, judged by when they were used.

mod folders;
mod matching;
mod walk;

pub use folders::{Candidate, Folders, Rest, SIZED_TOP, Sized, candidate_values, project_values};
pub use matching::{has_magic, matching, names_in};
pub use walk::{
    Clock, Known, clock_known, directory_use, last_use, names, on_disk, open_directory, walk,
};
