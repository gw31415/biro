// Only the upstream file-settings module is compiled, with no LSP frontend.
use crate::{config, install, settings};
use std::io::{self, Read};
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::Path;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};

// The CLI owns one synchronous document at a time. Projection and injection loads share
// its budget and can report a fatal failure even when upstream caches a miss.
const QUERY_LIMIT: usize = 8 << 20;
static LOADS: AtomicUsize = AtomicUsize::new(0);
static QUERY_BYTES: AtomicUsize = AtomicUsize::new(0);
static FAILED: AtomicBool = AtomicBool::new(false);

#[must_use]
pub struct Document;

impl Drop for Document {
    fn drop(&mut self) {
        unsafe extern "C" {
            fn biro_close_query_dir();
        }
        // SAFETY: this releases only the current thread's cache descriptor.
        unsafe { biro_close_query_dir() };
    }
}

pub fn begin() -> Document {
    LOADS.store(0, Ordering::Relaxed);
    QUERY_BYTES.store(0, Ordering::Relaxed);
    FAILED.store(false, Ordering::Relaxed);
    Document
}

pub fn fail() {
    FAILED.store(true, Ordering::Relaxed);
}

pub fn failed() -> bool {
    FAILED.load(Ordering::Relaxed)
}

pub fn charge_load() -> bool {
    if failed() || LOADS.fetch_add(1, Ordering::Relaxed) >= crate::MAX_LOADS {
        fail();
        return false;
    }
    true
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

pub fn open(path: &Path) -> io::Result<std::fs::File> {
    std::fs::File::options()
        .read(true)
        .custom_flags(libc::O_NONBLOCK | libc::O_NOCTTY)
        .open(path)
}

pub fn read_query(path: &Path) -> io::Result<String> {
    let file = open(path)?;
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
    if !path.is_absolute() {
        return None;
    }
    let home = dirs::home_dir();
    let home = home.as_deref().and_then(Path::to_str);
    let env = |key: &str| std::env::var(key).ok();
    let files = settings::user_layers(&path, home, env)?;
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
