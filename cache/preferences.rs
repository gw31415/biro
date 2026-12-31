// Only the upstream file-settings module is compiled, with no LSP frontend.
use crate::{config, install, settings};
use std::io::{self, Read};
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::Path;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};

// The CLI owns one synchronous document at a time. Injection workers share
// its budget and can report a fatal failure even when upstream caches a miss.
const QUERY_LIMIT: usize = 8 << 20;
static QUERY_BYTES: AtomicUsize = AtomicUsize::new(0);
static FAILED: AtomicBool = AtomicBool::new(false);

pub fn begin() {
    QUERY_BYTES.store(0, Ordering::Relaxed);
    FAILED.store(false, Ordering::Relaxed);
}

pub fn fail() {
    FAILED.store(true, Ordering::Relaxed);
}

pub fn failed() -> bool {
    FAILED.load(Ordering::Relaxed)
}

fn charge(bytes: usize) -> io::Result<()> {
    if failed()
        || QUERY_BYTES
            .fetch_add(bytes, Ordering::Relaxed)
            .saturating_add(bytes)
            > QUERY_LIMIT
    {
        fail();
        return Err(io::ErrorKind::InvalidData.into());
    }
    Ok(())
}

pub fn trusted(meta: &std::fs::Metadata) -> bool {
    // SAFETY: geteuid has no preconditions.
    let uid = unsafe { libc::geteuid() };
    meta.is_file() && meta.mode() & 0o022 == 0 && (meta.uid() == uid || meta.uid() == 0)
}

pub fn read_query(path: &Path) -> io::Result<String> {
    let file = std::fs::File::options()
        .read(true)
        .custom_flags(libc::O_NONBLOCK | libc::O_NOCTTY)
        .open(path)?;
    let meta = file.metadata()?;
    if !meta.is_file() {
        return Err(io::ErrorKind::InvalidData.into());
    }
    // Reserve before reading, even for repeated paths and inherited files.
    // A growing file cannot evade the reservation or produce a partial query.
    let size = meta.len().min(QUERY_LIMIT as u64) as usize;
    charge(size + 1)?;
    let mut text = String::with_capacity(size + 1);
    file.take(size as u64 + 1).read_to_string(&mut text)?;
    if text.len() > size {
        fail();
        return Err(io::ErrorKind::InvalidData.into());
    }
    Ok(text)
}

fn user() -> Option<config::WorkspaceSettings> {
    let path = config::user::user_config_path()?;
    if !path.is_absolute() || !path.is_file() {
        return None;
    }
    let home = dirs::home_dir();
    let home = home.as_deref().and_then(Path::to_str);
    let env = |key: &str| std::env::var(key).ok();
    let files = settings::load_discovered_startup_config(
        None,
        settings::StartupFilePolicy::Strict,
        home,
        env,
    );
    if files.fatal_error.is_some() {
        return None;
    }
    let mut ws = settings::load_settings(None, None, home, env, Some(files))
        .settings
        .ok()?;
    // Relative paths authored in TOML have already been anchored to their
    // declaring file. Never accept a relative result from env expansion.
    if config::paths::path_fields_mut(Some(&mut ws.search_paths), &mut ws.languages)
        .any(|path| !Path::new(path).is_absolute())
    {
        return None;
    }
    ws.auto_install = false;
    Some(ws)
}

pub fn load() -> Option<config::WorkspaceSettings> {
    user().or_else(|| {
        let dir = match std::env::var_os("KAKEHASHI_DATA_DIR") {
            Some(path) => std::path::PathBuf::from(path),
            None => install::default_data_dir()?,
        };
        if !dir.is_absolute() {
            return None;
        }
        Some(config::WorkspaceSettings {
            auto_install: false,
            search_paths: vec![dir.into_os_string().into_string().ok()?],
            ..Default::default()
        })
    })
}
