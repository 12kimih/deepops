//! Words people read, said in the language of the place they read them.
//!
//! Messages to people are written in Korean, which is each message's key; the table holds the
//! English of those the terminal shows. Slack and the docs speak Korean, the commands people
//! run English, as Slurm's own do. A message without its English is said in Korean.

use crate::tables::ENGLISH;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum Language {
    #[default]
    Korean,
    English,
}

/// The message (Korean, its own key) in the language; its {names} are the caller's to fill.
pub fn say(language: Language, message: &str) -> &str {
    if language == Language::Korean {
        return message;
    }
    let found = ENGLISH.binary_search_by_key(&message, |&(korean, _)| korean);
    found
        .ok()
        .and_then(|i| ENGLISH.get(i))
        .map_or(message, |&(_, english)| english)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_table_is_sorted_as_the_search_needs_it() {
        assert!(ENGLISH.is_sorted_by_key(|&(korean, _)| korean));
    }
}
