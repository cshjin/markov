//! Config backup/copy and `imports.jsonl` ledger writer (`desktop/src/native/importing.ts`).

#![forbid(unsafe_code)]

use std::collections::{BTreeSet, HashMap};
use std::fs::{self, OpenOptions};
use std::io::Write as _;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

use serde::Serialize;

use crate::scan::{ImportScan, ImportSource, MAX_CONFIG_BYTES, project_key};

const MAX_LEDGER_BYTES: u64 = 5 * 1024 * 1024;

#[derive(Clone, Debug)]
pub struct ImportRequest {
    pub config: bool,
    pub projects: Vec<(String, String)>,
}

#[derive(Clone, Debug, Serialize)]
pub struct AppliedConfig {
    pub path: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub backup: Option<String>,
}

#[derive(Clone, Debug, Serialize)]
pub struct AppliedProject {
    pub source: ImportSource,
    pub directory: String,
}

#[derive(Clone, Debug)]
pub struct ImportResult {
    pub config: Option<AppliedConfig>,
    pub projects: Vec<AppliedProject>,
    pub ledger: String,
}

#[derive(Serialize)]
struct LedgerConfig<'a> {
    source: &'a str,
    target: &'a str,
    #[serde(skip_serializing_if = "Option::is_none")]
    backup: Option<&'a str>,
}

#[derive(Serialize)]
struct LedgerEntry<'a> {
    at: u64,
    #[serde(skip_serializing_if = "Option::is_none")]
    config: Option<LedgerConfig<'a>>,
    projects: &'a [AppliedProject],
    sources: Vec<ImportSource>,
}

fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as u64)
        .unwrap_or(0)
}

fn write_ledger(markov_home: &Path, entry: &LedgerEntry<'_>) -> Result<String, String> {
    let dir = markov_home.join("imports");
    fs::create_dir_all(&dir).map_err(|e| format!("create imports dir: {e}"))?;
    let file = dir.join("imports.jsonl");
    if let Ok(meta) = fs::metadata(&file)
        && meta.len() > MAX_LEDGER_BYTES
    {
        let rotated = dir.join(format!("imports-{}.jsonl", entry.at));
        let _ = fs::rename(&file, rotated);
    }
    let line = serde_json::to_string(entry).map_err(|e| format!("serialize ledger: {e}"))?;
    let mut handle = OpenOptions::new()
        .create(true)
        .append(true)
        .open(&file)
        .map_err(|e| format!("open imports ledger: {e}"))?;
    writeln!(handle, "{line}").map_err(|e| format!("write imports ledger: {e}"))?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = fs::set_permissions(&file, fs::Permissions::from_mode(0o600));
    }
    Ok(file.to_string_lossy().into_owned())
}

/// Backs up and copies the selected OpenCode config into `<MARKOV_HOME>/engine/config/opencode/`,
/// filters confirmed project directories against the scan snapshot, and appends to `imports.jsonl`.
pub fn apply_import(
    request: &ImportRequest,
    scan: &ImportScan,
    markov_home: &str,
) -> Result<ImportResult, String> {
    let home = PathBuf::from(markov_home);
    let at = now_ms();
    let mut applied_config: Option<AppliedConfig> = None;
    let mut config_source_path: Option<String> = None;

    if request.config {
        let source = scan
            .sources
            .iter()
            .find(|s| s.source == ImportSource::Opencode)
            .and_then(|s| s.config.as_ref())
            .ok_or_else(|| "OPENCODE_CONFIG_NOT_FOUND".to_owned())?;
        let src_path = Path::new(&source.path);
        let meta = fs::metadata(src_path).map_err(|_| "OPENCODE_CONFIG_UNREADABLE".to_owned())?;
        if !meta.is_file() || meta.len() == 0 || meta.len() > MAX_CONFIG_BYTES {
            return Err("OPENCODE_CONFIG_UNREADABLE".to_owned());
        }
        let target_dir = home.join("engine").join("config").join("opencode");
        fs::create_dir_all(&target_dir).map_err(|e| format!("create engine config dir: {e}"))?;
        let file_name = src_path
            .file_name()
            .and_then(|n| n.to_str())
            .unwrap_or("opencode.json");
        let target = target_dir.join(file_name);
        let mut backup: Option<String> = None;
        let same_file = fs::canonicalize(src_path).ok() == fs::canonicalize(&target).ok()
            && target.exists();
        if !same_file {
            if target.exists() {
                let bak = target_dir.join(format!("{file_name}.{at}.bak"));
                fs::rename(&target, &bak).map_err(|e| format!("backup existing config: {e}"))?;
                backup = Some(bak.to_string_lossy().into_owned());
            }
            let other = if file_name.to_ascii_lowercase().ends_with(".jsonc") {
                "opencode.json"
            } else {
                "opencode.jsonc"
            };
            let other_path = target_dir.join(other);
            if other_path.exists() {
                let other_bak = target_dir.join(format!("{other}.{at}.bak"));
                let _ = fs::rename(&other_path, other_bak);
            }
            fs::copy(src_path, &target).map_err(|e| format!("copy OpenCode config: {e}"))?;
            #[cfg(unix)]
            {
                use std::os::unix::fs::PermissionsExt;
                let _ = fs::set_permissions(&target, fs::Permissions::from_mode(0o600));
            }
        }
        config_source_path = Some(source.path.clone());
        applied_config = Some(AppliedConfig {
            path: target.to_string_lossy().into_owned(),
            backup,
        });
    }

    let mut allowed: HashMap<String, (ImportSource, String)> = HashMap::new();
    for src in &scan.sources {
        for proj in &src.projects {
            allowed.insert(project_key(&proj.directory), (src.source, proj.directory.clone()));
        }
    }
    let mut projects = Vec::new();
    let mut seen_out = BTreeSet::new();
    for (_, raw_dir) in &request.projects {
        let key = project_key(raw_dir);
        if let Some((source, canonical_dir)) = allowed.get(&key)
            && seen_out.insert(key)
        {
            projects.push(AppliedProject {
                source: *source,
                directory: canonical_dir.clone(),
            });
        }
    }

    let mut sources: Vec<ImportSource> = Vec::new();
    if applied_config.is_some() {
        sources.push(ImportSource::Opencode);
    }
    for proj in &projects {
        if !sources.contains(&proj.source) {
            sources.push(proj.source);
        }
    }

    let ledger_entry = LedgerEntry {
        at,
        config: applied_config.as_ref().map(|c| LedgerConfig {
            source: config_source_path.as_deref().unwrap_or(""),
            target: &c.path,
            backup: c.backup.as_deref(),
        }),
        projects: &projects,
        sources,
    };
    let ledger = write_ledger(&home, &ledger_entry)?;
    Ok(ImportResult {
        config: applied_config,
        projects,
        ledger,
    })
}
