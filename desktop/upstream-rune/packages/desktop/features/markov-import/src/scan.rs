//! Read-only third-party project and OpenCode config scanner (`desktop/src/native/importing.ts`).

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

fn read_json_capped(path: &Path) -> Option<Value> {
    let meta = fs::metadata(path).ok()?;
    if !meta.is_file() || meta.len() > MAX_JSON_BYTES {
        return None;
    }
    let raw = fs::read_to_string(path).ok()?;
    serde_json::from_str(&raw).ok()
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
fn query_with_copy<T>(
    file: &Path,
    cache_dir: &Path,
    query: impl Fn(&Path) -> Option<T>,
) -> Option<T> {
    if let Some(direct) = query(file) {
        return Some(direct);
    }
    use std::hash::{BuildHasher, RandomState};
    let _ = fs::create_dir_all(cache_dir);
    let nonce = RandomState::new().hash_one((std::process::id(), file));
    let copy_path = cache_dir.join(format!("import-{nonce:016x}.db"));
    let _guard = TempDbCopy(copy_path.clone());
    fs::copy(file, &copy_path).ok()?;
    for suffix in ["-wal", "-shm"] {
        let mut src_os = file.as_os_str().to_os_string();
        src_os.push(suffix);
        let src = PathBuf::from(src_os);
        if src.is_file() {
            let mut dst_os = copy_path.as_os_str().to_os_string();
            dst_os.push(suffix);
            let _ = fs::copy(&src, PathBuf::from(dst_os));
        }
    }
    query(&copy_path)
}

#[cfg(not(target_arch = "wasm32"))]
fn open_readonly_db(path: &Path) -> Option<rusqlite::Connection> {
    use rusqlite::{Connection, OpenFlags};
    Connection::open_with_flags(
        path,
        OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX,
    )
    .ok()
}

#[cfg(not(target_arch = "wasm32"))]
fn query_opencode_projects(file: &Path) -> Option<Vec<ScannedProject>> {
    let conn = open_readonly_db(file)?;
    let has_table: bool = conn
        .query_row(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'project'",
            [],
            |_| Ok(true),
        )
        .unwrap_or(false);
    if !has_table {
        return None;
    }
    let mut stmt = conn
        .prepare("SELECT worktree, name, time_active FROM project WHERE time_archived IS NULL ORDER BY time_active DESC LIMIT ?1")
        .ok()?;
    let rows = stmt
        .query_map([LIMIT], |row| {
            Ok((
                row.get::<_, String>(0)?,
                row.get::<_, Option<String>>(1)?,
                row.get::<_, Option<i64>>(2)?,
            ))
        })
        .ok()?;
    let mut out = Vec::new();
    for item in rows.flatten() {
        let (worktree, name, time_active) = item;
        if !dir_exists(&worktree) {
            continue;
        }
        let display = name.filter(|s| !s.is_empty()).unwrap_or_else(|| name_of(&worktree));
        out.push(ScannedProject {
            source: ImportSource::Opencode,
            directory: worktree,
            name: display,
            last_used: time_active,
            sessions: None,
        });
    }
    Some(out)
}

fn read_opencode(extra: &BTreeMap<String, String>, home: &Path, cache: &Path) -> SourceScan {
    let config = opencode_config(extra, home);
    let mut projects = Vec::new();
    #[cfg(not(target_arch = "wasm32"))]
    for candidate in opencode_databases(extra, home) {
        if let Some(found) = query_with_copy(&candidate, cache, query_opencode_projects) {
            projects = found;
            break;
        }
    }
    #[cfg(target_arch = "wasm32")]
    let _ = cache;
    let detected = config.is_some() || !projects.is_empty();
    SourceScan {
        source: ImportSource::Opencode,
        label: ImportSource::Opencode.label(),
        detected,
        config,
        projects,
        note: (!detected).then(|| "No project database was found.".to_owned()),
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
    if let Some(ref f) = file
        && let Some(projects) = read_json_capped(f)
            .and_then(|v| v.get("projects").and_then(Value::as_object).cloned())
    {
        for (directory, val) in projects {
            if !dir_exists(&directory) {
                continue;
            }
            let last_used = val
                .get("lastSessionModified")
                .and_then(|v| v.as_i64().or_else(|| v.as_f64().map(|f| f as i64)));
            found.push(ScannedProject {
                source: ImportSource::Claude,
                name: name_of(&directory),
                sessions: count_claude_transcripts(&transcripts, &directory),
                directory,
                last_used,
            });
        }
    }
    sort_by_recent(&mut found);
    let detected = file.is_some();
    SourceScan {
        source: ImportSource::Claude,
        label: ImportSource::Claude.label(),
        detected,
        config: None,
        projects: found,
        note: (!detected).then(|| "No Claude Code configuration was found.".to_owned()),
    }
}

#[cfg(not(target_arch = "wasm32"))]
fn query_antigravity_projects(file: &Path) -> Option<HashMap<String, ScannedProject>> {
    let conn = open_readonly_db(file)?;
    let mut stmt = conn
        .prepare("SELECT workspace_uris, last_modified_time FROM conversation_summaries LIMIT ?1")
        .ok()?;
    let rows = stmt
        .query_map([ANTIGRAVITY_LIMIT], |row| {
            Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?))
        })
        .ok()?;
    let mut found: HashMap<String, ScannedProject> = HashMap::new();
    for item in rows.flatten() {
        let (uris_raw, _modified_raw) = item;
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
            let entry = found.entry(key).or_insert_with(|| ScannedProject {
                source: ImportSource::Antigravity,
                name: name_of(&directory),
                directory,
                last_used: None,
                sessions: Some(0),
            });
            entry.sessions = Some(entry.sessions.unwrap_or(0) + 1);
        }
    }
    Some(found)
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
    #[cfg(not(target_arch = "wasm32"))]
    for file in &dbs {
        if let Some(rows) = query_with_copy(file, cache, query_antigravity_projects) {
            for (k, proj) in rows {
                found.insert(k, proj);
            }
        }
    }
    #[cfg(target_arch = "wasm32")]
    let _ = cache;

    let projects_file = root.join("projects.json");
    if found.is_empty()
        && let Some(fallback) = read_json_capped(&projects_file)
            .and_then(|v| v.get("projects").and_then(Value::as_object).cloned())
    {
        for (directory, val) in fallback {
            if !dir_exists(&directory) {
                continue;
            }
            let name = val
                .as_str()
                .filter(|s| !s.is_empty())
                .map(str::to_owned)
                .unwrap_or_else(|| name_of(&directory));
            let last_used = mtime_ms(&root.join("history").join(&name))
                .or_else(|| mtime_ms(&root.join("history").join(name_of(&directory))));
            let key = project_key(&directory);
            found.insert(
                key,
                ScannedProject {
                    source: ImportSource::Antigravity,
                    directory,
                    name,
                    last_used,
                    sessions: None,
                },
            );
        }
    }
    let detected = !dbs.is_empty() || projects_file.is_file();
    let mut projects: Vec<ScannedProject> = found.into_values().collect();
    sort_by_recent(&mut projects);
    SourceScan {
        source: ImportSource::Antigravity,
        label: ImportSource::Antigravity.label(),
        detected,
        config: None,
        projects,
        note: (!detected).then(|| "No Antigravity project list was found.".to_owned()),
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
            src.projects.retain(|proj| seen.insert(project_key(&proj.directory)));
            src
        })
        .collect();
    ImportScan {
        home: markov_home.to_owned(),
        target_config_exists: engine_config_exists(&markov),
        sources,
    }
}
