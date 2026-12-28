//! Atomic config backup/replace with rollback, local-sidecar registration tracking, and
//! `imports.jsonl` ledger writer (`desktop/src/native/importing.ts`; B10, S4).

#![forbid(unsafe_code)]

use std::collections::{BTreeSet, HashMap};
use std::fs::{self, File, OpenOptions};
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

#[derive(Clone, Debug, Serialize)]
pub struct FailedProject {
    pub source: ImportSource,
    pub directory: String,
    pub error: String,
}

/// Result returned by the desktop host's local-sidecar registration & reload runner.
#[derive(Clone, Debug, Default)]
pub struct LocalApplyOutcome {
    /// Directories that actually registered on the owned local sidecar.
    pub registered: Vec<String>,
    /// Directories whose registration failed `(directory, error)`.
    pub failed: Vec<(String, String)>,
    /// Optional error returned by `POST /api/location/reload` when config reload was requested.
    pub reload_error: Option<String>,
}

#[derive(Clone, Debug)]
pub struct ImportResult {
    pub config: Option<AppliedConfig>,
    pub projects: Vec<AppliedProject>,
    pub failed_projects: Vec<FailedProject>,
    pub reload_error: Option<String>,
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
    #[serde(skip_serializing_if = "Vec::is_empty")]
    failed_projects: &'a Vec<FailedProject>,
    sources: Vec<ImportSource>,
}

fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as u64)
        .unwrap_or(0)
}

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

fn write_ledger(markov_home: &Path, entry: &LedgerEntry<'_>) -> Result<String, String> {
    let dir = markov_home.join("imports");
    create_private_dir(&dir)?;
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
    handle.sync_all().map_err(|e| format!("sync imports ledger: {e}"))?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = fs::set_permissions(&file, fs::Permissions::from_mode(0o600));
    }
    Ok(file.to_string_lossy().into_owned())
}

/// Atomically stages, backs up (both target and alternate `.json`/`.jsonc`), and replaces the
/// canonical OpenCode config under `<MARKOV_HOME>/engine/config/opencode/` with rollback on failure.
fn replace_config_atomic(
    home: &Path,
    source_path: &str,
    format: &str,
    at: u64,
) -> Result<AppliedConfig, String> {
    let src_path = Path::new(source_path);
    let meta = fs::metadata(src_path).map_err(|_| "OPENCODE_CONFIG_UNREADABLE".to_owned())?;
    if !meta.is_file() || meta.len() == 0 || meta.len() > MAX_CONFIG_BYTES {
        return Err("OPENCODE_CONFIG_UNREADABLE".to_owned());
    }
    let bytes = fs::read(src_path).map_err(|e| format!("read OpenCode config: {e}"))?;
    if bytes.is_empty() || (bytes.len() as u64) > MAX_CONFIG_BYTES {
        return Err("OPENCODE_CONFIG_UNREADABLE".to_owned());
    }

    let target_dir = home.join("engine").join("config").join("opencode");
    create_private_dir(&target_dir)?;

    // Always write to the canonical filename (`opencode.jsonc` or `opencode.json`), regardless of
    // any custom filename supplied via `MARKOV_IMPORT_OPENCODE_CONFIG`.
    let (canonical_name, alternate_name) = if format.eq_ignore_ascii_case("jsonc") {
        ("opencode.jsonc", "opencode.json")
    } else {
        ("opencode.json", "opencode.jsonc")
    };
    let target = target_dir.join(canonical_name);
    let alternate = target_dir.join(alternate_name);
    let same_file =
        target.exists() && fs::canonicalize(src_path).ok() == fs::canonicalize(&target).ok();
    if same_file {
        return Ok(AppliedConfig {
            path: target.to_string_lossy().into_owned(),
            backup: None,
        });
    }

    // 1. Stage into a private temporary file in the same directory and `sync_all()`.
    let staged = target_dir.join(format!(".{canonical_name}.{at}.{}.tmp", std::process::id()));
    let stage_res = (|| -> std::io::Result<()> {
        let mut f = File::create(&staged)?;
        f.write_all(&bytes)?;
        f.sync_all()?;
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            f.set_permissions(fs::Permissions::from_mode(0o600))?;
        }
        Ok(())
    })();
    if let Err(err) = stage_res {
        let _ = fs::remove_file(&staged);
        return Err(format!("stage OpenCode config: {err}"));
    }

    // 2. Back up any existing target and alternate config files (checking every rename error).
    let mut target_bak: Option<PathBuf> = None;
    let mut alt_bak: Option<PathBuf> = None;
    if target.exists() {
        let bak = target_dir.join(format!("{canonical_name}.{at}.bak"));
        if let Err(err) = fs::rename(&target, &bak) {
            let _ = fs::remove_file(&staged);
            return Err(format!("backup existing {canonical_name}: {err}"));
        }
        target_bak = Some(bak);
    }
    if alternate.exists() {
        let bak = target_dir.join(format!("{alternate_name}.{at}.bak"));
        if let Err(err) = fs::rename(&alternate, &bak) {
            if let Some(ref tb) = target_bak {
                let _ = fs::rename(tb, &target);
            }
            let _ = fs::remove_file(&staged);
            return Err(format!("backup existing {alternate_name}: {err}"));
        }
        alt_bak = Some(bak);
    }

    // 3. Atomically move staged file into place; roll back backups if rename fails.
    if let Err(err) = fs::rename(&staged, &target) {
        let _ = fs::remove_file(&staged);
        if let Some(ref ab) = alt_bak {
            let _ = fs::rename(ab, &alternate);
        }
        if let Some(ref tb) = target_bak {
            let _ = fs::rename(tb, &target);
        }
        return Err(format!("replace OpenCode config: {err}"));
    }

    Ok(AppliedConfig {
        path: target.to_string_lossy().into_owned(),
        backup: target_bak
            .or(alt_bak)
            .map(|p| p.to_string_lossy().into_owned()),
    })
}

/// Applies confirmed config/project import using `local_runner` to register projects and reload
/// the owned local sidecar BEFORE finalizing `imports.jsonl`.
pub fn apply_import(
    request: &ImportRequest,
    scan: &ImportScan,
    markov_home: &str,
    local_runner: Option<&(dyn Fn(&[String], bool) -> LocalApplyOutcome + Send)>,
) -> Result<ImportResult, String> {
    let home = PathBuf::from(markov_home);
    let at = now_ms();

    let mut allowed: HashMap<String, (ImportSource, String)> = HashMap::new();
    for src in &scan.sources {
        for proj in &src.projects {
            allowed.insert(proj.key.clone(), (src.source, proj.directory.clone()));
        }
    }
    let mut candidate_projects = Vec::new();
    let mut seen_out = BTreeSet::new();
    for (_, raw_dir) in &request.projects {
        let key = project_key(raw_dir);
        if let Some((source, canonical_dir)) = allowed.get(&key)
            && seen_out.insert(key)
        {
            candidate_projects.push((*source, canonical_dir.clone()));
        }
    }

    if !candidate_projects.is_empty() && local_runner.is_none() {
        return Err(
            "Local MarkovStudio engine is not running. Start or reconnect your local engine before importing projects."
                .to_owned(),
        );
    }

    let mut applied_config: Option<AppliedConfig> = None;
    let mut config_source_path: Option<String> = None;
    if request.config {
        let source = scan
            .sources
            .iter()
            .find(|s| s.source == ImportSource::Opencode)
            .and_then(|s| s.config.as_ref())
            .ok_or_else(|| "OPENCODE_CONFIG_NOT_FOUND".to_owned())?;
        applied_config = Some(replace_config_atomic(&home, &source.path, source.format, at)?);
        config_source_path = Some(source.path.clone());
    }

    let mut registered_projects = Vec::new();
    let mut failed_projects = Vec::new();
    let mut reload_error: Option<String> = None;

    if !candidate_projects.is_empty() || applied_config.is_some() {
        if let Some(runner) = local_runner {
            let dirs: Vec<String> = candidate_projects.iter().map(|(_, d)| d.clone()).collect();
            let outcome = runner(&dirs, applied_config.is_some());
            reload_error = outcome.reload_error;
            let reg_set: BTreeSet<String> = outcome.registered.into_iter().collect();
            let fail_map: HashMap<String, String> = outcome.failed.into_iter().collect();
            for (source, directory) in candidate_projects {
                if reg_set.contains(&directory) {
                    registered_projects.push(AppliedProject { source, directory });
                } else {
                    let error = fail_map
                        .get(&directory)
                        .cloned()
                        .unwrap_or_else(|| "Local engine did not confirm project registration".to_owned());
                    failed_projects.push(FailedProject { source, directory, error });
                }
            }
        } else if applied_config.is_some() {
            reload_error = Some(
                "Configuration was copied, but the local engine is not running; changes will apply when it starts."
                    .to_owned(),
            );
        }
    }

    if applied_config.is_none() && registered_projects.is_empty() && !failed_projects.is_empty() {
        let first = &failed_projects[0];
        return Err(format!(
            "Could not register {} project(s) with local engine (first failure: {}: {}).",
            failed_projects.len(),
            first.directory,
            first.error
        ));
    }

    let mut sources: Vec<ImportSource> = Vec::new();
    if applied_config.is_some() {
        sources.push(ImportSource::Opencode);
    }
    for proj in &registered_projects {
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
        projects: &registered_projects,
        failed_projects: &failed_projects,
        sources,
    };
    let ledger = write_ledger(&home, &ledger_entry)?;
    Ok(ImportResult {
        config: applied_config,
        projects: registered_projects,
        failed_projects,
        reload_error,
        ledger,
    })
}
