// Keep startup layer construction inside the module that owns its invariants.
// load_settings(Some(...)) consumes these layers without reopening user files.
include!("../upstream/src/lsp/settings.rs");

fn read_layer(path: &Path) -> std::io::Result<ConfigFileSettings> {
    use std::io::{ErrorKind, Read};
    let file = crate::preferences::open(path)?;
    let meta = file.metadata()?;
    if !crate::preferences::trusted(&meta) || meta.len() > MAX_CONFIG_FILE_BYTES {
        return Err(ErrorKind::InvalidData.into());
    }
    let mut text = String::new();
    file.take(MAX_CONFIG_FILE_BYTES + 1)
        .read_to_string(&mut text)?;
    if text.len() as u64 > MAX_CONFIG_FILE_BYTES {
        return Err(ErrorKind::InvalidData.into());
    }
    toml::from_str(&text).map_err(|_| ErrorKind::InvalidData.into())
}

// Both validation and final conversion eagerly expand every base chain.
// Bound that work before entering either pass, including cross-file chains.
// Loading charges the actual grammar hops separately and only on demand.
fn bound_chains(settings: &RawWorkspaceSettings) -> Option<()> {
    const MAX_CONFIG_HOPS: usize = 128;
    let languages = &settings.languages;
    for name in languages.keys() {
        let mut current = name.as_str();
        let mut seen = Vec::new();
        loop {
            let base = languages
                .get(current)
                .and_then(|s| s.base.as_deref())
                .unwrap_or("_");
            if base == current || seen.contains(&base) {
                break;
            }
            if seen.len() >= MAX_CONFIG_HOPS {
                return None;
            }
            seen.push(current);
            current = base;
        }
    }
    Some(())
}

pub(crate) fn user_layers(
    path: &Path,
    home: Option<&str>,
    env: impl Fn(&str) -> Option<String>,
) -> Option<ConfigFileLayers> {
    let env = crate::config::expand::with_kakehashi_defaults(env);
    let entry = read_layer(path).ok()?;
    let bases = entry.base_config_files.unwrap_or_default();
    if bases.len() > MAX_BASE_CONFIG_FILES_PER_ENTRY {
        return None;
    }
    let dir = config_file_base(path).ok()?;
    let mut layers = Vec::with_capacity(bases.len() + 1);
    for name in bases {
        let base = resolve_base_config_path(path, &dir, &name, home, &env).ok()?;
        let mut layer = match read_layer(&base) {
            Ok(file) if file.base_config_files.is_none() => Some(file.settings),
            // Like load_toml_file, inspect only the named base. A missing
            // ancestor makes it absent, a dangling final link makes it invalid.
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => match base.symlink_metadata() {
                Ok(meta) if !meta.is_symlink() => None,
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => None,
                _ => return None,
            },
            _ => return None,
        };
        if let Some(raw) = &layer {
            bound_chains(raw)?;
        }
        validate_and_anchor_explicit_layer(&mut layer, &base, home, &env).ok()?;
        layers.push(layer);
    }
    bound_chains(&entry.settings)?;
    let mut layer = Some(entry.settings);
    validate_and_anchor_explicit_layer(&mut layer, path, home, env).ok()?;
    layers.push(layer);
    if layers.len() > 1 {
        bound_chains(&fold_layers(layers.iter().cloned())?)?;
    }
    Some(ConfigFileLayers {
        layers,
        events: Vec::new(),
        deprecated_keys: Default::default(),
        fatal_error: None,
    })
}
