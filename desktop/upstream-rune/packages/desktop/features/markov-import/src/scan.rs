//! Read-only third-party project and OpenCode config scanner (`desktop/src/native/importing.ts`).
//!
//! Safety invariants (S6):
//! - Zero writes to any source SQLite directory: source databases with `-wal`/`-shm` sidecars are
//!   copied into `<MARKOV_HOME>/imports/cache/` before opening; quiet databases open strictly via
//!   `file:<uri>?immutable=1`, falling back to a private cache copy on failure.
//! - Scan errors are propagated into `SourceScan.note` instead of masquerading as "not found".
//! - Antigravity `last_modified_time` is parsed into `last_used` for accurate recency ordering.
//! - Canonical `project_key` is computed once on the background scan thread and stored on
//!   [`ScannedProject::key`] so the UI thread never calls `fs::canonicalize()`.

#![forbid(unsafe_code)]

use std::collections::{BTreeMap, HashMap, HashSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::time::UNIX_EPOCH;

use serde::{Deserialize, Serialize};
use serde_json::Value;

const LIMIT: i64 = 500;
const ANTIGRAVITY_LIMIT: i64 = 2000;
const MAX_JSON_BYTES: u64 = 20 * 1024 * 1024;
pub(crate) const MAX_CONFIG_BYTES: u64 = 2 * 1024 * 1024;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum ImportSource {
    Opencode,
    Claude,
    Antigravity,
}

impl ImportSource {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Opencode => "opencode",
            Self::Claude => "claude",
            Self::Antigravity => "antigravity",
        }
    }

    pub fn label(self) -> &'static str {
        match self {
            Self::Opencode => "OpenCode",
            Self::Claude => "Claude Code",
            Self::Antigravity => "Antigravity",
        }
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ScannedProject {
    pub source: ImportSource,
    /// Precomputed canonical deduplication key (computed off the UI thread).
    pub key: String,
    pub directory: String,
    pub name: String,
    pub last_used: Option<i64>,
    pub sessions: Option<usize>,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ScannedConfig {
    pub path: String,
    pub format: &'static str,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct SourceScan {
    pub source: ImportSource,
    pub label: &'static str,
    pub detected: bool,
    pub config: Option<ScannedConfig>,
    pub projects: Vec<ScannedProject>,
    pub note: Option<String>,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ImportScan {
    pub home: String,
    pub target_config_exists: bool,
    pub sources: Vec<SourceScan>,
}

/// Canonical deduplication key matching host platform directory comparison semantics.
///
/// Only call on background threads; UI code reads [`ScannedProject::key`].
pub fn project_key(directory: &str) -> String {
    let path = Path::new(directory);
    let resolved = fs::canonicalize(path).unwrap_or_else(|_| path.to_path_buf());
    let text = resolved.to_string_lossy();
    if cfg!(windows) {
        text.to_ascii_lowercase()
    } else {
        text.into_owned()
    }
}

fn dir_exists(path: &str) -> bool {
    Path::new(path).is_dir()
}

fn name_of(directory: &str) -> String {
    Path::new(directory)
        .file_name()
        .and_then(|n| n.to_str())
        .filter(|s| !s.is_empty())
        .unwrap_or(directory)
        .to_owned()
}

fn env_lookup(extra: &BTreeMap<String, String>, key: &str) -> Option<String> {
    if let Some(v) = extra.get(key).filter(|s| !s.trim().is_empty()) {
        return Some(v.clone());
    }
    std::env::var(key).ok().filter(|s| !s.trim().is_empty())
}

fn effective_home(extra: &BTreeMap<String, String>, fallback: &str) -> PathBuf {
    env_lookup(extra, "HOME")
        .or_else(|| env_lookup(extra, "USERPROFILE"))
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from(fallback))
}

fn read_json_capped(path: &Path) -> Result<Value, String> {
    let meta = fs::metadata(path).map_err(|e| format!("stat {}: {e}", path.display()))?;
    if !meta.is_file() {
        return Err(format!("{} is not a regular file", path.display()));
    }
    if meta.len() > MAX_JSON_BYTES {
        return Err(format!("{} exceeds {MAX_JSON_BYTES}-byte read cap", path.display()));
    }
    let raw = fs::read_to_string(path).map_err(|e| format!("read {}: {e}", path.display()))?;
    serde_json::from_str(&raw).map_err(|e| format!("parse {}: {e}", path.display()))
}

fn mtime_ms(path: &Path) -> Option<i64> {
    let dur = fs::metadata(path).ok()?.modified().ok()?.duration_since(UNIX_EPOCH).ok()?;
    i64::try_from(dur.as_millis()).ok()
}

fn engine_config_exists(markov_home: &Path) -> bool {
    let dir = markov_home.join("engine").join("config").join("opencode");
    dir.join("opencode.json").is_file() || dir.join("opencode.jsonc").is_file()
}

fn opencode_config(extra: &BTreeMap<String, String>, home: &Path) -> Option<ScannedConfig> {
    let config_home = env_lookup(extra, "XDG_CONFIG_HOME")
        .map(PathBuf::from)
        .unwrap_or_else(|| home.join(".config"));
    let configured = env_lookup(extra, "MARKOV_IMPORT_OPENCODE_CONFIG")
        .or_else(|| env_lookup(extra, "OPENCODE_CONFIG"))
        .map(PathBuf::from);
    let config_dir = env_lookup(extra, "MARKOV_IMPORT_OPENCODE_CONFIG_DIR")
        .or_else(|| env_lookup(extra, "OPENCODE_CONFIG_DIR"))
        .map(PathBuf::from)
        .unwrap_or_else(|| config_home.join("opencode"));

    let mut candidates = Vec::with_capacity(3);
    if let Some(c) = configured {
        candidates.push(c);
    }
    candidates.push(config_dir.join("opencode.jsonc"));
    candidates.push(config_dir.join("opencode.json"));

    for cand in candidates {
        let Ok(meta) = fs::metadata(&cand) else {
            continue;
        };
        if !meta.is_file() || meta.len() == 0 || meta.len() > MAX_CONFIG_BYTES {
            continue;
        }
        let path_str = cand.to_string_lossy().into_owned();
        let format = if path_str.to_ascii_lowercase().ends_with(".jsonc") {
            "jsonc"
        } else {
            "json"
        };
        return Some(ScannedConfig { path: path_str, format });
    }
    None
}

fn opencode_databases(extra: &BTreeMap<String, String>, home: &Path) -> Vec<PathBuf> {
    let data_home = env_lookup(extra, "XDG_DATA_HOME")
        .map(PathBuf::from)
        .unwrap_or_else(|| home.join(".local").join("share"));
    let data_dir = data_home.join("opencode");
    let mut files = Vec::new();
    if let Some(custom) = env_lookup(extra, "MARKOV_IMPORT_OPENCODE_DB")
        && custom != ":memory:"
    {
        let p = PathBuf::from(&custom);
        files.push(if p.is_absolute() { p } else { data_dir.join(p) });
    }
    for name in [
        "opencode.db",
        "opencode-next.db",
        "opencode-dev.db",
        "opencode-beta.db",
        "opencode-latest.db",
        "opencode-prod.db",
    ] {
        files.push(data_dir.join(name));
    }
    let mut seen = HashSet::new();
    let mut existing: Vec<PathBuf> = files
        .into_iter()
        .filter(|p| p.is_file() && seen.insert(p.clone()))
        .collect();
    existing.sort_by(|a, b| mtime_ms(b).unwrap_or(0).cmp(&mtime_ms(a).unwrap_or(0)));
    existing
}

#[cfg(not(target_arch = "wasm32"))]
struct TempDbCopy(PathBuf);

#[cfg(not(target_arch = "wasm32"))]
impl Drop for TempDbCopy {
    fn drop(&mut self) {
        for suffix in ["", "-wal", "-shm"] {
            let mut os = self.0.as_os_str().to_os_string();
            os.push(suffix);
            let _ = fs::remove_file(PathBuf::from(os));
        }
    }
}

#[cfg(not(target_arch = "wasm32"))]
fn sidecar_path(file: &Path, suffix: &str) -> PathBuf {
    let mut os = file.as_os_str().to_os_string();
    os.push(suffix);
    PathBuf::from(os)
}

#[cfg(not(target_arch = "wasm32"))]
fn has_live_sidecars(file: &Path) -> bool {
    sidecar_path(file, "-wal").exists()
        || sidecar_path(file, "-shm").exists()
        || sidecar_path(file, "-journal").exists()
}

#[cfg(not(target_arch = "wasm32"))]
fn open_immutable_db(path: &Path) -> Result<rusqlite::Connection, String> {
    use rusqlite::{Connection, OpenFlags};
    let mut uri = url::Url::from_file_path(path)
        .map_err(|()| format!("cannot convert {} to file URI", path.display()))?;
    uri.set_query(Some("immutable=1"));
    Connection::open_with_flags(
        uri.as_str(),
        OpenFlags::SQLITE_OPEN_URI | OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX,
    )
    .map_err(|e| format!("open immutable {}: {e}", path.display()))
}

#[cfg(not(target_arch = "wasm32"))]
fn open_private_copy_db(path: &Path) -> Result<rusqlite::Connection, String> {
    use rusqlite::{Connection, OpenFlags};
    Connection::open_with_flags(
        path,
        OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX,
    )
    .map_err(|e| format!("open snapshot {}: {e}", path.display()))
}

#[cfg(not(target_arch = "wasm32"))]
fn create_private_dir(dir: &Path) -> Result<(), String> {
    #[cfg(unix)]
    {
        use std::os::unix::fs::DirBuilderExt;
        fs::DirBuilder::new()
            .recursive(true)
            .mode(0o700)
            .create(dir)
            .map_err(|e| format!("create {}: {e}", dir.display()))
    }
    #[cfg(not(unix))]
    {
        fs::create_dir_all(dir).map_err(|e| format!("create {}: {e}", dir.display()))
    }
}

/// Strictly non-mutating SQLite query:
/// - When no WAL/SHM/journal sidecar exists, opens in place with `file:<uri>?immutable=1`
///   (guaranteed zero `-shm` creation or lock touches in the source folder).
/// - When sidecars exist (or immutable open fails), copies `db` + `-wal`/`-shm` into our private
///   `<MARKOV_HOME>/imports/cache/` folder and queries the isolated copy.
#[cfg(not(target_arch = "wasm32"))]
fn query_readonly_snapshot<T>(
    file: &Path,
    cache_dir: &Path,
    query: impl Fn(&rusqlite::Connection) -> Result<T, String>,
) -> Result<T, String> {
    if !has_live_sidecars(file)
        && let Ok(conn) = open_immutable_db(file)
        && let Ok(res) = query(&conn)
    {
        return Ok(res);
    }
    use std::hash::{BuildHasher, RandomState};
    create_private_dir(cache_dir)?;
    let nonce = RandomState::new().hash_one((std::process::id(), file));
    let copy_path = cache_dir.join(format!("import-{nonce:016x}.db"));
    let _guard = TempDbCopy(copy_path.clone());
    fs::copy(file, &copy_path).map_err(|e| format!("snapshot {}: {e}", file.display()))?;
    for suffix in ["-wal", "-shm"] {
        let src = sidecar_path(file, suffix);
        if src.is_file() {
            let dst = sidecar_path(&copy_path, suffix);
            fs::copy(&src, &dst).map_err(|e| format!("snapshot {}: {e}", src.display()))?;
        }
    }
    let conn = open_private_copy_db(&copy_path)?;
    query(&conn)
}

#[cfg(not(target_arch = "wasm32"))]
fn query_opencode_projects(conn: &rusqlite::Connection) -> Result<Vec<ScannedProject>, String> {
    let has_table: bool = conn
        .query_row(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'project'",
            [],
            |_| Ok(true),
        )
        .unwrap_or(false);
    if !has_table {
        return Err("missing project table".to_owned());
    }
    let mut stmt = conn
        .prepare("SELECT worktree, name, time_active FROM project WHERE time_archived IS NULL ORDER BY time_active DESC LIMIT ?1")
        .map_err(|e| format!("prepare project query: {e}"))?;
    let rows = stmt
        .query_map([LIMIT], |row| {
            Ok((
                row.get::<_, String>(0)?,
                row.get::<_, Option<String>>(1)?,
                row.get::<_, Option<i64>>(2)?,
            ))
        })
        .map_err(|e| format!("query projects: {e}"))?;
    let mut out = Vec::new();
    for item in rows {
        let (worktree, name, time_active) =
            item.map_err(|e| format!("decode project row: {e}"))?;
        if !dir_exists(&worktree) {
            continue;
        }
        let display = name.filter(|s| !s.is_empty()).unwrap_or_else(|| name_of(&worktree));
        let key = project_key(&worktree);
        out.push(ScannedProject {
            source: ImportSource::Opencode,
            key,
            directory: worktree,
            name: display,
            last_used: time_active,
            sessions: None,
        });
    }
    Ok(out)
}

fn read_opencode(extra: &BTreeMap<String, String>, home: &Path, cache: &Path) -> SourceScan {
    let config = opencode_config(extra, home);
    let dbs = opencode_databases(extra, home);
    let mut projects = Vec::new();
    let mut last_err: Option<String> = None;
    #[cfg(not(target_arch = "wasm32"))]
    for candidate in &dbs {
        match query_readonly_snapshot(candidate, cache, query_opencode_projects) {
            Ok(found) => {
                projects = found;
                last_err = None;
                break;
            }
            Err(err) => {
                last_err = Some(format!("Could not read {}: {err}", candidate.display()));
            }
        }
    }
    #[cfg(target_arch = "wasm32")]
    let _ = cache;
    let detected = config.is_some() || !dbs.is_empty();
    let note = if let Some(err) = last_err {
        Some(err)
    } else if !detected {
        Some("No project database was found.".to_owned())
    } else {
        None
    };
    SourceScan {
        source: ImportSource::Opencode,
        label: ImportSource::Opencode.label(),
        detected,
        config,
        projects,
        note,
    }
}

fn count_claude_transcripts(root: &Path, directory: &str) -> Option<usize> {
    let enc1: String = directory
        .chars()
        .map(|c| if c.is_ascii_alphanumeric() { c } else { '-' })
        .collect();
    let enc2: String = directory
        .chars()
        .map(|c| if matches!(c, '/' | '\\' | ':') { '-' } else { c })
        .collect();
    let enc3: String = directory
        .chars()
        .map(|c| if matches!(c, '/' | '\\') { '-' } else { c })
        .collect();
    for encoded in [enc1, enc2, enc3] {
        let Ok(entries) = fs::read_dir(root.join(encoded)) else {
            continue;
        };
        let count = entries
            .flatten()
            .filter(|e| e.file_name().to_str().is_some_and(|n| n.ends_with(".jsonl")))
            .count();
        return Some(count);
    }
    None
}

fn sort_by_recent(projects: &mut [ScannedProject]) {
    projects.sort_by(|a, b| {
        b.last_used
            .unwrap_or(0)
            .cmp(&a.last_used.unwrap_or(0))
            .then_with(|| a.name.to_lowercase().cmp(&b.name.to_lowercase()))
    });
}

fn read_claude(extra: &BTreeMap<String, String>, home: &Path) -> SourceScan {
    let claude_env = env_lookup(extra, "CLAUDE_CONFIG_DIR");
    let config_dir = claude_env
        .as_deref()
        .map(PathBuf::from)
        .unwrap_or_else(|| home.join(".claude"));
    let candidates: Vec<PathBuf> = if claude_env.is_some() {
        vec![config_dir.join(".claude.json"), home.join(".claude.json")]
    } else {
        vec![home.join(".claude.json")]
    };
    let file = candidates.into_iter().find(|p| p.is_file());
    let transcripts = config_dir.join("projects");
    let mut found = Vec::new();
    let mut read_err: Option<String> = None;
    if let Some(ref f) = file {
        match read_json_capped(f) {
            Ok(doc) => {
                if let Some(projects) = doc.get("projects").and_then(Value::as_object) {
                    for (directory, val) in projects {
                        if !dir_exists(directory) {
                            continue;
                        }
                        let last_used = val
                            .get("lastSessionModified")
                            .and_then(|v| v.as_i64().or_else(|| v.as_f64().map(|f| f as i64)));
                        found.push(ScannedProject {
                            source: ImportSource::Claude,
                            key: project_key(directory),
                            name: name_of(directory),
                            sessions: count_claude_transcripts(&transcripts, directory),
                            directory: directory.clone(),
                            last_used,
                        });
                    }
                }
            }
            Err(err) => {
                read_err = Some(format!("Could not read Claude Code projects: {err}"));
            }
        }
    }
    sort_by_recent(&mut found);
    let detected = file.is_some();
    let note = read_err.or_else(|| (!detected).then(|| "No Claude Code configuration was found.".to_owned()));
    SourceScan {
        source: ImportSource::Claude,
        label: ImportSource::Claude.label(),
        detected,
        config: None,
        projects: found,
        note,
    }
}

/// Parses an Antigravity `last_modified_time` timestamp (RFC3339/ISO-8601 UTC or numeric epoch
/// seconds/milliseconds) into Unix milliseconds.
#[cfg(not(target_arch = "wasm32"))]
fn parse_timestamp_ms(raw: &str) -> Option<i64> {
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return None;
    }
    if let Ok(num) = trimmed.parse::<i64>() {
        return Some(if num.abs() < 10_000_000_000 { num.saturating_mul(1000) } else { num });
    }
    let bytes = trimmed.as_bytes();
    if bytes.len() < 19 || bytes[4] != b'-' || bytes[7] != b'-' || (bytes[10] != b'T' && bytes[10] != b' ') {
        return None;
    }
    let year: i64 = trimmed.get(0..4)?.parse().ok()?;
    let month: i64 = trimmed.get(5..7)?.parse().ok()?;
    let day: i64 = trimmed.get(8..10)?.parse().ok()?;
    let hour: i64 = trimmed.get(11..13)?.parse().ok()?;
    let min: i64 = trimmed.get(14..16)?.parse().ok()?;
    let sec: i64 = trimmed.get(17..19)?.parse().ok()?;
    if !(1..=12).contains(&month) || !(1..=31).contains(&day) || hour > 23 || min > 59 || sec > 60 {
        return None;
    }
    // Howard Hinnant's civil-from-days inverse (UTC days since 1970-01-01).
    let y = year - i64::from(month <= 2);
    let era = y.div_euclid(400);
    let yoe = y - era * 400;
    let mp = month + if month > 2 { -3 } else { 9 };
    let doy = (153 * mp + 2) / 5 + day - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    let days = era * 146_097 + doe - 719_468;
    let mut ms = (days * 86_400 + hour * 3_600 + min * 60 + sec).saturating_mul(1000);
    let rest = &trimmed[19..];
    let tz_part = if let Some(after_dot) = rest.strip_prefix('.') {
        let digits: String = after_dot.chars().take_while(char::is_ascii_digit).collect();
        let frac_ms: i64 = match digits.len() {
            0 => 0,
            1 => digits.parse::<i64>().unwrap_or(0) * 100,
            2 => digits.parse::<i64>().unwrap_or(0) * 10,
            _ => digits[..3].parse::<i64>().unwrap_or(0),
        };
        ms = ms.saturating_add(frac_ms);
        &after_dot[digits.len()..]
    } else {
        rest
    };
    if let Some(sign) = tz_part.bytes().next().filter(|&b| b == b'+' || b == b'-') {
        let tz = &tz_part[1..];
        let (th, tm) = if let Some((h, m)) = tz.split_once(':') {
            (h.parse::<i64>().ok()?, m.parse::<i64>().ok()?)
        } else if tz.len() >= 4 {
            (tz[..2].parse::<i64>().ok()?, tz[2..4].parse::<i64>().ok()?)
        } else {
            return Some(ms);
        };
        let offset_ms = (th * 3_600 + tm * 60) * 1000;
        ms = if sign == b'+' { ms.saturating_sub(offset_ms) } else { ms.saturating_add(offset_ms) };
    }
    Some(ms)
}

#[cfg(not(target_arch = "wasm32"))]
fn query_antigravity_projects(
    conn: &rusqlite::Connection,
) -> Result<HashMap<String, ScannedProject>, String> {
    let mut stmt = conn
        .prepare("SELECT workspace_uris, last_modified_time FROM conversation_summaries ORDER BY last_modified_time DESC LIMIT ?1")
        .map_err(|e| format!("prepare antigravity query: {e}"))?;
    let rows = stmt
        .query_map([ANTIGRAVITY_LIMIT], |row| {
            let uris = row.get::<_, String>(0)?;
            let modified = match row.get_ref(1)? {
                rusqlite::types::ValueRef::Text(b) => Some(String::from_utf8_lossy(b).into_owned()),
                rusqlite::types::ValueRef::Integer(i) => Some(i.to_string()),
                rusqlite::types::ValueRef::Real(f) if f.is_finite() => Some((f as i64).to_string()),
                _ => None,
            };
            Ok((uris, modified))
        })
        .map_err(|e| format!("query antigravity summaries: {e}"))?;
    let mut found: HashMap<String, ScannedProject> = HashMap::new();
    for item in rows {
        let (uris_raw, modified_raw) =
            item.map_err(|e| format!("decode antigravity row: {e}"))?;
        let modified_ms = modified_raw.as_deref().and_then(parse_timestamp_ms);
        let Ok(uris) = serde_json::from_str::<Vec<String>>(&uris_raw) else {
            continue;
        };
        let mut seen = HashSet::new();
        for uri in uris {
            let Ok(parsed) = url::Url::parse(&uri) else { continue };
            if parsed.scheme() != "file" {
                continue;
            }
            let Ok(path) = parsed.to_file_path() else { continue };
            let directory = path.to_string_lossy().into_owned();
            if !dir_exists(&directory) {
                continue;
            }
            let key = project_key(&directory);
            if !seen.insert(key.clone()) {
                continue;
            }
            let entry = found.entry(key.clone()).or_insert_with(|| ScannedProject {
                source: ImportSource::Antigravity,
                key,
                name: name_of(&directory),
                directory,
                last_used: modified_ms,
                sessions: Some(0),
            });
            entry.sessions = Some(entry.sessions.unwrap_or(0) + 1);
            if let Some(ts) = modified_ms {
                entry.last_used = Some(entry.last_used.map_or(ts, |prev| prev.max(ts)));
            }
        }
    }
    Ok(found)
}

fn read_antigravity(extra: &BTreeMap<String, String>, home: &Path, cache: &Path) -> SourceScan {
    let root = env_lookup(extra, "GEMINI_HOME")
        .map(PathBuf::from)
        .unwrap_or_else(|| home.join(".gemini"));
    let dbs: Vec<PathBuf> = [
        root.join("antigravity-cli").join("conversation_summaries.db"),
        root.join("antigravity").join("conversation_summaries.db"),
    ]
    .into_iter()
    .filter(|p| p.is_file())
    .collect();
    let mut found: HashMap<String, ScannedProject> = HashMap::new();
    let mut last_err: Option<String> = None;
    #[cfg(not(target_arch = "wasm32"))]
    for file in &dbs {
        match query_readonly_snapshot(file, cache, query_antigravity_projects) {
            Ok(rows) => {
                for (k, proj) in rows {
                    found
                        .entry(k)
                        .and_modify(|cur| {
                            cur.sessions = Some(cur.sessions.unwrap_or(0) + proj.sessions.unwrap_or(0));
                            if let Some(ts) = proj.last_used {
                                cur.last_used = Some(cur.last_used.map_or(ts, |prev| prev.max(ts)));
                            }
                        })
                        .or_insert(proj);
                }
                last_err = None;
            }
            Err(err) => {
                last_err = Some(format!("Could not read {}: {err}", file.display()));
            }
        }
    }
    #[cfg(target_arch = "wasm32")]
    let _ = cache;

    let projects_file = root.join("projects.json");
    if found.is_empty() && projects_file.is_file() {
        match read_json_capped(&projects_file) {
            Ok(doc) => {
                if let Some(fallback) = doc.get("projects").and_then(Value::as_object) {
                    for (directory, val) in fallback {
                        if !dir_exists(directory) {
                            continue;
                        }
                        let name = val
                            .as_str()
                            .filter(|s| !s.is_empty())
                            .map(str::to_owned)
                            .unwrap_or_else(|| name_of(directory));
                        let last_used = mtime_ms(&root.join("history").join(&name))
                            .or_else(|| mtime_ms(&root.join("history").join(name_of(directory))));
                        let key = project_key(directory);
                        found.insert(
                            key.clone(),
                            ScannedProject {
                                source: ImportSource::Antigravity,
                                key,
                                directory: directory.clone(),
                                name,
                                last_used,
                                sessions: None,
                            },
                        );
                    }
                }
            }
            Err(err) => {
                if last_err.is_none() {
                    last_err = Some(format!("Could not read Antigravity projects.json: {err}"));
                }
            }
        }
    }
    let detected = !dbs.is_empty() || projects_file.is_file();
    let mut projects: Vec<ScannedProject> = found.into_values().collect();
    sort_by_recent(&mut projects);
    let note = if projects.is_empty() && let Some(err) = last_err {
        Some(err)
    } else if !detected {
        Some("No Antigravity project list was found.".to_owned())
    } else {
        None
    };
    SourceScan {
        source: ImportSource::Antigravity,
        label: ImportSource::Antigravity.label(),
        detected,
        config: None,
        projects,
        note,
    }
}

/// Scans OpenCode, Claude Code, and Antigravity project directories read-only.
pub fn scan_imports(
    user_home: &str,
    markov_home: &str,
    extra_env: &BTreeMap<String, String>,
) -> ImportScan {
    let home = effective_home(extra_env, user_home);
    let markov = PathBuf::from(markov_home);
    let cache = markov.join("imports").join("cache");
    let raw_sources = vec![
        read_opencode(extra_env, &home, &cache),
        read_claude(extra_env, &home),
        read_antigravity(extra_env, &home, &cache),
    ];
    let mut seen = HashSet::new();
    let sources = raw_sources
        .into_iter()
        .map(|mut src| {
            src.projects.retain(|proj| seen.insert(proj.key.clone()));
            src
        })
        .collect();
    ImportScan {
        home: markov_home.to_owned(),
        target_config_exists: engine_config_exists(&markov),
        sources,
    }
}
