//! Files and bytes counted together.

/// So many files and bytes. A file says itself how large it is, and anybody can make sparse
/// ones that say more than a figure holds between them: a count stays at the largest figure
/// then and never ends the run.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub(crate) struct Amount {
    pub(crate) files: i64,
    pub(crate) bytes: i64,
}

impl Amount {
    pub(crate) fn add(&mut self, files: i64, bytes: i64) {
        self.files = self.files.saturating_add(files);
        self.bytes = self.bytes.saturating_add(bytes);
    }
}

/// The sum of figures, the largest one where there is none for it.
pub(crate) fn total(figures: impl IntoIterator<Item = i64>) -> i64 {
    figures.into_iter().fold(0, i64::saturating_add)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sparse_files_past_the_largest_figure_end_no_run() {
        let sparse = 7 << 60;
        let mut all = Amount::default();
        all.add(1, sparse);
        all.add(1, sparse);
        assert_eq!((all.files, all.bytes), (2, i64::MAX));
        assert_eq!(total([sparse, sparse, 1]), i64::MAX);
        assert_eq!(total([3, 4]), 7);
    }
}
