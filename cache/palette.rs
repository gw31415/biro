//! Numeric styles only. Neither theme strings nor terminal sequences cross the ABI.
use serde_json::Value;
use std::io::Read;
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::PathBuf;

const ANSI: u32 = 1 << 24;
const RGB: u32 = 2 << 24;
const BOLD: u32 = 1 << 26;
const DIM: u32 = 1 << 27;
const ITALIC: u32 = 1 << 28;
const UNDERLINE: u32 = 1 << 29;
const STRIKE: u32 = 1 << 30;
const BLUE: u32 = ANSI | 4;
const TYPE: u32 = BOLD | BLUE;
const STRING: u32 = ANSI | 3;
const NUMBER: u32 = ANSI | 6;

pub struct Palette {
    pub signs: [u32; 2],
    config: Value,
}

impl Palette {
    pub fn load() -> Self {
        let config = read_config().unwrap_or_default();
        let theme = &config["theme"];
        let lookup = |key: &str| theme.get(key).and_then(style);
        let sign = |key, fallback| lookup(key).or_else(|| lookup("diff")).unwrap_or(fallback);
        Self {
            signs: [sign("diff.minus", ANSI | 1), sign("diff.plus", ANSI | 2)],
            config,
        }
    }

    pub fn capture(&self, name: &str) -> Option<u32> {
        match name.split('.').next()? {
            // diff signs are reserved for validated patch rows.
            "diff" | "spell" | "nospell" | "conceal" => return None,
            "none" => return Some(0),
            key if key.starts_with('_') => return None,
            _ => {}
        }
        let theme = &self.config["theme"];
        hierarchy(name, |key| theme.get(key).and_then(style)).or_else(|| {
            hierarchy(name, |key| {
                Some(match key {
                    "comment" | "markup.quote" => DIM,
                    "keyword" | "boolean" => ANSI | 5,
                    "string" | "regexp" | "character" | "markup.raw" => STRING,
                    "number" | "attribute" | "markup.list" => NUMBER,
                    "type" | "tag" | "markup.heading" => TYPE,
                    "function" | "constructor" | "keyword.directive" => BLUE,
                    "markup.strong" => BOLD,
                    "markup.italic" => ITALIC,
                    "markup.underline" => UNDERLINE,
                    "markup.strikethrough" => STRIKE,
                    "markup.link" => UNDERLINE | NUMBER,
                    _ => return None,
                })
            })
        })
    }
}

fn hierarchy(mut name: &str, lookup: impl Fn(&str) -> Option<u32>) -> Option<u32> {
    loop {
        if let Some(value) = lookup(name) {
            return Some(value);
        }
        name = name.rsplit_once('.')?.0;
    }
}

fn read_config() -> Option<Value> {
    const LIMIT: u64 = 256 * 1024;
    let base = match std::env::var_os("XDG_CONFIG_HOME").filter(|s| !s.is_empty()) {
        Some(dir) => PathBuf::from(dir),
        None => PathBuf::from(std::env::var_os("HOME")?).join(".config"),
    };
    if !base.is_absolute() {
        return None;
    }
    let file = std::fs::File::options()
        .read(true)
        .custom_flags(libc::O_NONBLOCK | libc::O_NOCTTY)
        .open(base.join("tree-sitter/config.json"))
        .ok()?;
    let meta = file.metadata().ok()?;
    // SAFETY: geteuid takes no arguments and has no preconditions.
    let uid = unsafe { libc::geteuid() };
    if !meta.is_file()
        || meta.len() > LIMIT
        || meta.mode() & 0o022 != 0
        || (meta.uid() != uid && meta.uid() != 0)
    {
        return None;
    }
    let mut data = Vec::new();
    file.take(LIMIT + 1).read_to_end(&mut data).ok()?;
    if data.len() as u64 > LIMIT {
        return None;
    }
    serde_json::from_slice(&data).ok()
}

fn color(value: &Value) -> Option<u32> {
    if let Some(n) = value.as_u64() {
        return Some(ANSI | u8::try_from(n).ok()? as u32);
    }
    let name = value.as_str()?;
    if let Some(hex) = name.strip_prefix('#') {
        if hex.len() != 6 || !hex.bytes().all(|b| b.is_ascii_hexdigit()) {
            return None;
        }
        return Some(RGB | u32::from_str_radix(hex, 16).ok()?);
    }
    Some(
        ANSI | match name.to_ascii_lowercase().as_str() {
            "black" => 0,
            "red" => 1,
            "green" => 2,
            "yellow" => 3,
            "blue" => 4,
            "purple" | "magenta" => 5,
            "cyan" => 6,
            "white" => 7,
            _ => return None,
        },
    )
}

fn style(value: &Value) -> Option<u32> {
    if !value.is_object() {
        return color(value);
    }
    let mut result = 0;
    if let Some(c) = value.get("color") {
        result = color(c)?;
    }
    for (name, bit) in [
        ("bold", BOLD),
        ("italic", ITALIC),
        ("underline", UNDERLINE),
        ("strikethrough", STRIKE),
    ] {
        if let Some(flag) = value.get(name)
            && flag.as_bool()?
        {
            result |= bit;
        }
    }
    Some(result)
}
