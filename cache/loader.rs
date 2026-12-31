#[path = "../../upstream/src/language/loader.rs"]
mod upstream;
pub(crate) use upstream::{ParserLoadError, static_node_kind};

use crate::preferences;
use std::path::Path;

#[derive(Default)]
pub(crate) struct ParserLoader(upstream::ParserLoader);

impl ParserLoader {
    pub(crate) fn new() -> Self {
        Self::default()
    }

    pub(crate) fn load_language(
        &mut self,
        path: &Path,
        name: &str,
    ) -> Result<tree_sitter::Language, ParserLoadError> {
        if !path.is_absolute() || !path.is_file() {
            if !matches!(path.symlink_metadata(), Err(e) if e.kind() == std::io::ErrorKind::NotFound)
                || crate::config::user::contains_broken_symlink(path)
            {
                preferences::fail();
            }
            return Err(ParserLoadError::CacheError(
                "not a regular parser file".into(),
            ));
        }
        self.0
            .load_language(path, name)
            .inspect_err(|_| preferences::fail())
    }
}
