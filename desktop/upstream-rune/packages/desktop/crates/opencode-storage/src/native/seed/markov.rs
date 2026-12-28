//! Dedicated bounded decoder for `plugin.markovstudio/research` during `drafts.sqlite` ->
//! `opencode.sqlite` first-run migration.
//!
//! Uses its own reserved 4 MiB budget (independent of upstream's 128 KiB per-row / 1 MiB shared
//! plugin budget), strips every `encryptedCredential` field, normalizes runtime keys, writes
//! idempotent atomic `outbox/<attempt_id>.json` receipts under
//! `<data>/plugin-data/markovstudio/outbox/`, records `<home>/migration-rune.json`, leaves
//! `drafts.sqlite` unmodified, and refuses silent skips on oversized or malformed state.

use std::ffi::OsStr;
use std::path::{Path, PathBuf};

use rusqlite::Connection;
use serde_json::{Map, Value};

use super::legacy::OfficialState;

/// Reserved budget for `plugin.markovstudio/research` (4 MiB, separate from upstream's 1 MiB pool).
pub(super) const MAX_MARKOV_RESEARCH_BYTES: usize = 4 * 1024 * 1024;
const MAX_ITEMS: usize = 2048;

/// Decoded MarkovStudio persistent research state ready for atomic SQLite + outbox commit.
#[derive(Clone, Debug)]
pub(crate) struct MigratedMarkov {
    pub(super) state_json: String,
    pub(super) outbox_files: Vec<(String, String)>,
    pub(super) connections_count: usize,
    pub(super) bindings_count: usize,
    pub(super) runners_count: usize,
}

fn is_hex_id(value: &str) -> bool {
    value.len() == 32 && value.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

fn normalize_runtime(raw: Option<&str>) -> String {
    match raw.map(str::trim).filter(|s| !s.is_empty()) {
        None | Some("local") => "sidecar".to_owned(),
        Some(other) => other.to_owned(),
    }
}

fn req_str<'a>(obj: &'a Map<String, Value>, key: &str, ctx: &str) -> Result<&'a str, String> {
    obj.get(key)
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty())
        .ok_or_else(|| format!("malformed plugin.markovstudio/research: {ctx}.{key} must be a non-empty string"))
}

fn sanitize_user(v: &Value, ctx: &str) -> Result<Value, String> {
    let obj = v
        .as_object()
        .ok_or_else(|| format!("malformed plugin.markovstudio/research: {ctx}.user must be an object"))?;
    let id = req_str(obj, "id", ctx)?;
    if !is_hex_id(id) {
        return Err(format!("malformed plugin.markovstudio/research: invalid {ctx}.user.id"));
    }
    let name = obj
        .get("name")
        .and_then(Value::as_str)
        .ok_or_else(|| format!("malformed plugin.markovstudio/research: missing {ctx}.user.name"))?;
    let handle = obj
        .get("handle")
        .and_then(Value::as_str)
        .ok_or_else(|| format!("malformed plugin.markovstudio/research: missing {ctx}.user.handle"))?;
    let mut out = Map::with_capacity(3);
    out.insert("id".into(), Value::String(id.to_owned()));
    out.insert("name".into(), Value::String(name.to_owned()));
    out.insert("handle".into(), Value::String(handle.to_owned()));
    Ok(Value::Object(out))
}

fn sanitize_connections(raw: &Value) -> Result<Vec<Value>, String> {
    let arr = raw
        .as_array()
        .ok_or_else(|| "malformed plugin.markovstudio/research: connections must be an array".to_owned())?;
    if arr.len() > MAX_ITEMS {
        return Err("oversized plugin.markovstudio/research: too many connections".to_owned());
    }
    let mut out = Vec::with_capacity(arr.len());
    for (idx, item) in arr.iter().enumerate() {
        let ctx = format!("connections[{idx}]");
        let obj = item
            .as_object()
            .ok_or_else(|| format!("malformed plugin.markovstudio/research: {ctx} must be an object"))?;
        let id = req_str(obj, "id", &ctx)?;
        let name = req_str(obj, "name", &ctx)?;
        let url = req_str(obj, "url", &ctx)?;
        let mut clean = Map::with_capacity(5);
        clean.insert("id".into(), Value::String(id.to_owned()));
        clean.insert("name".into(), Value::String(name.to_owned()));
        clean.insert("url".into(), Value::String(url.to_owned()));
        clean.insert(
            "runtime".into(),
            Value::String(normalize_runtime(obj.get("runtime").and_then(Value::as_str))),
        );
        if let Some(user) = obj.get("user").filter(|u| !u.is_null()) {
            clean.insert("user".into(), sanitize_user(user, &ctx)?);
        }
        // `encryptedCredential` is intentionally stripped: Electron safeStorage ciphertext
        // cannot be decrypted by Rune's `Secrets` backend.
        out.push(Value::Object(clean));
    }
    Ok(out)
}

fn sanitize_bindings(raw: &Value) -> Result<Vec<Value>, String> {
    let arr = raw
        .as_array()
        .ok_or_else(|| "malformed plugin.markovstudio/research: bindings must be an array".to_owned())?;
    if arr.len() > MAX_ITEMS {
        return Err("oversized plugin.markovstudio/research: too many bindings".to_owned());
    }
    let mut out = Vec::with_capacity(arr.len());
    for (idx, item) in arr.iter().enumerate() {
        let ctx = format!("bindings[{idx}]");
        let obj = item
            .as_object()
            .ok_or_else(|| format!("malformed plugin.markovstudio/research: {ctx} must be an object"))?;
        let native_server = normalize_runtime(Some(req_str(obj, "nativeServer", &ctx)?));
        let native_session = req_str(obj, "nativeSession", &ctx)?;
        let connection = req_str(obj, "connection", &ctx)?;
        let workspace = req_str(obj, "workspace", &ctx)?;
        if !is_hex_id(workspace) {
            return Err(format!("malformed plugin.markovstudio/research: invalid {ctx}.workspace"));
        }
        let mut clean = Map::with_capacity(5);
        clean.insert("nativeServer".into(), Value::String(native_server));
        clean.insert("nativeSession".into(), Value::String(native_session.to_owned()));
        clean.insert("connection".into(), Value::String(connection.to_owned()));
        clean.insert("workspace".into(), Value::String(workspace.to_owned()));
        if let Some(project) = obj.get("project").and_then(Value::as_str).filter(|s| !s.is_empty()) {
            if !is_hex_id(project) {
                return Err(format!("malformed plugin.markovstudio/research: invalid {ctx}.project"));
            }
            clean.insert("project".into(), Value::String(project.to_owned()));
        }
        out.push(Value::Object(clean));
    }
    Ok(out)
}

fn sanitize_runners(raw: &Value) -> Result<Vec<Value>, String> {
    let arr = raw
        .as_array()
        .ok_or_else(|| "malformed plugin.markovstudio/research: runners must be an array".to_owned())?;
    if arr.len() > MAX_ITEMS {
        return Err("oversized plugin.markovstudio/research: too many runners".to_owned());
    }
    let mut out = Vec::with_capacity(arr.len());
    for (idx, item) in arr.iter().enumerate() {
        let ctx = format!("runners[{idx}]");
        let obj = item
            .as_object()
            .ok_or_else(|| format!("malformed plugin.markovstudio/research: {ctx} must be an object"))?;
        let key = req_str(obj, "key", &ctx)?;
        let connection = req_str(obj, "connection", &ctx)?;
        let agent = req_str(obj, "agent", &ctx)?;
        let runner = req_str(obj, "runner", &ctx)?;
        if !is_hex_id(agent) || !is_hex_id(runner) {
            return Err(format!("malformed plugin.markovstudio/research: invalid id in {ctx}"));
        }
        let runtime = normalize_runtime(obj.get("runtime").and_then(Value::as_str));
        let mut clean = Map::with_capacity(5);
        clean.insert("key".into(), Value::String(key.to_owned()));
        clean.insert("connection".into(), Value::String(connection.to_owned()));
        clean.insert("agent".into(), Value::String(agent.to_owned()));
        clean.insert("runtime".into(), Value::String(runtime));
        clean.insert("runner".into(), Value::String(runner.to_owned()));
        // `encryptedCredential` is intentionally stripped.
        out.push(Value::Object(clean));
    }
    Ok(out)
}

fn sanitize_outbox(raw: &Value) -> Result<(Vec<Value>, Vec<(String, String)>), String> {
    let arr = raw
        .as_array()
        .ok_or_else(|| "malformed plugin.markovstudio/research: outbox must be an array".to_owned())?;
    if arr.len() > MAX_ITEMS {
        return Err("oversized plugin.markovstudio/research: too many outbox items".to_owned());
    }
    let mut clean_items = Vec::with_capacity(arr.len());
    let mut files = Vec::new();
    for (idx, item) in arr.iter().enumerate() {
        let ctx = format!("outbox[{idx}]");
        let obj = item
            .as_object()
            .ok_or_else(|| format!("malformed plugin.markovstudio/research: {ctx} must be an object"))?;
        let id = req_str(obj, "id", &ctx)?;
        let task = req_str(obj, "task", &ctx)?;
        let connection = req_str(obj, "connection", &ctx)?;
        let runner_key = req_str(obj, "runnerKey", &ctx)?;
        if !is_hex_id(id) || !is_hex_id(task) {
            return Err(format!("malformed plugin.markovstudio/research: invalid id in {ctx}"));
        }
        let payload = obj
            .get("payload")
            .filter(|v| v.is_object())
            .ok_or_else(|| format!("malformed plugin.markovstudio/research: {ctx}.payload must be an object"))?;
        let mut clean = Map::with_capacity(7);
        clean.insert("id".into(), Value::String(id.to_owned()));
        clean.insert("task".into(), Value::String(task.to_owned()));
        clean.insert("connection".into(), Value::String(connection.to_owned()));
        clean.insert("runnerKey".into(), Value::String(runner_key.to_owned()));
        clean.insert("payload".into(), payload.clone());
        if let Some(err) = obj.get("error").and_then(Value::as_str) {
            clean.insert("error".into(), Value::String(err.to_owned()));
        }
        let archived = obj.get("archived").and_then(Value::as_bool).unwrap_or(false);
        if archived {
            clean.insert("archived".into(), Value::Bool(true));
        }
        let item_val = Value::Object(clean);
        if !archived {
            let serialized = serde_json::to_string(&item_val)
                .map_err(|e| format!("serialize {ctx}: {e}"))?;
            files.push((id.to_owned(), serialized));
        }
        clean_items.push(item_val);
    }
    Ok((clean_items, files))
}

/// Decodes `plugin.markovstudio/research` from `drafts.sqlite` under its own 4 MiB budget.
///
/// Returns `Ok(None)` strictly when the row is absent. Any oversized or malformed row returns
/// `Err(...)` so the migration refuses silent skips.
pub(super) fn collect_markov_research(state: &OfficialState<'_>) -> Result<Option<MigratedMarkov>, String> {
    const NS: &str = "plugin.markovstudio";
    const KEY: &str = "research";
    if !state.exists(NS, KEY)? {
        return Ok(None);
    }
    let raw = state
        .get(NS, KEY, MAX_MARKOV_RESEARCH_BYTES)?
        .ok_or_else(|| {
            format!(
                "refusing silent skip: {NS}/{KEY} exceeds reserved {MAX_MARKOV_RESEARCH_BYTES}-byte migration budget"
            )
        })?;
    let parsed: Value = serde_json::from_str(&raw)
        .map_err(|e| format!("refusing silent skip: malformed JSON in {NS}/{KEY}: {e}"))?;
    let obj = parsed
        .as_object()
        .ok_or_else(|| format!("refusing silent skip: {NS}/{KEY} root must be a JSON object"))?;

    let connections = sanitize_connections(
        obj.get("connections")
            .ok_or_else(|| format!("refusing silent skip: {NS}/{KEY} missing connections"))?,
    )?;
    let bindings = sanitize_bindings(
        obj.get("bindings")
            .ok_or_else(|| format!("refusing silent skip: {NS}/{KEY} missing bindings"))?,
    )?;
    let runners = sanitize_runners(
        obj.get("runners")
            .ok_or_else(|| format!("refusing silent skip: {NS}/{KEY} missing runners"))?,
    )?;
    let (outbox, outbox_files) = sanitize_outbox(
        obj.get("outbox")
            .ok_or_else(|| format!("refusing silent skip: {NS}/{KEY} missing outbox"))?,
    )?;

    let mut clean = Map::with_capacity(5);
    clean.insert("connections".into(), Value::Array(connections));
    clean.insert("bindings".into(), Value::Array(bindings));
    clean.insert("runners".into(), Value::Array(runners));
    clean.insert("outbox".into(), Value::Array(outbox));
    if let Some(selected) = obj.get("selected").and_then(Value::as_str).filter(|s| !s.is_empty()) {
        clean.insert("selected".into(), Value::String(selected.to_owned()));
    }
    let connections_count = clean["connections"].as_array().map_or(0, Vec::len);
    let bindings_count = clean["bindings"].as_array().map_or(0, Vec::len);
    let runners_count = clean["runners"].as_array().map_or(0, Vec::len);
    let state_json = serde_json::to_string(&Value::Object(clean))
        .map_err(|e| format!("serialize migrated {NS}/{KEY}: {e}"))?;
    if state_json.len() > MAX_MARKOV_RESEARCH_BYTES {
        return Err(format!(
            "refusing silent skip: sanitized {NS}/{KEY} exceeds {MAX_MARKOV_RESEARCH_BYTES} bytes"
        ));
    }
    Ok(Some(MigratedMarkov {
        state_json,
        outbox_files,
        connections_count,
        bindings_count,
        runners_count,
    }))
}

fn target_data_dir(conn: &Connection) -> Result<Option<PathBuf>, String> {
    let bytes: Vec<u8> = conn
        .query_row(
            "SELECT coalesce(CAST(file AS BLOB), x'') FROM pragma_database_list WHERE name = 'main'",
            [],
            |r| r.get(0),
        )
        .map_err(|e| format!("locate Rune database: {e}"))?;
    if bytes.is_empty() {
        return Ok(None);
    }
    #[cfg(unix)]
    let path = {
        use std::os::unix::ffi::OsStrExt;
        Path::new(OsStr::from_bytes(&bytes)).to_path_buf()
    };
    #[cfg(not(unix))]
    let path = {
        let s = std::str::from_utf8(&bytes)
            .map_err(|e| format!("non-UTF-8 database path: {e}"))?;
        PathBuf::from(OsStr::new(s))
    };
    Ok(path.parent().map(Path::to_path_buf))
}

fn create_private_dir(dir: &Path) -> Result<(), String> {
    #[cfg(unix)]
    {
        use std::os::unix::fs::DirBuilderExt;
        std::fs::DirBuilder::new()
            .recursive(true)
            .mode(0o700)
            .create(dir)
            .map_err(|e| format!("create {}: {e}", dir.display()))
    }
    #[cfg(not(unix))]
    {
        std::fs::create_dir_all(dir).map_err(|e| format!("create {}: {e}", dir.display()))
    }
}

fn write_atomic_private(path: &Path, bytes: &[u8]) -> Result<(), String> {
    let parent = path
        .parent()
        .ok_or_else(|| format!("missing parent directory for {}", path.display()))?;
    create_private_dir(parent)?;
    let name = path
        .file_name()
        .and_then(OsStr::to_str)
        .ok_or_else(|| format!("invalid file name {}", path.display()))?;
    let tmp = parent.join(format!(".{name}.{}.tmp", std::process::id()));
    std::fs::write(&tmp, bytes).map_err(|e| format!("write {}: {e}", tmp.display()))?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        std::fs::set_permissions(&tmp, std::fs::Permissions::from_mode(0o600))
            .map_err(|e| format!("chmod {}: {e}", tmp.display()))?;
    }
    if let Err(e) = std::fs::rename(&tmp, path) {
        let _ = std::fs::remove_file(&tmp);
        return Err(format!("rename {} -> {}: {e}", tmp.display(), path.display()));
    }
    Ok(())
}

/// Idempotently writes pending outbox receipts into `<data>/plugin-data/markovstudio/outbox/`
/// BEFORE `FLAG_SEED_SETTLED` commits, so any I/O error fails and retries safely.
pub(super) fn stage_outbox_receipts(conn: &Connection, markov: &MigratedMarkov) -> Result<(), String> {
    if markov.outbox_files.is_empty() {
        return Ok(());
    }
    let Some(data_dir) = target_data_dir(conn)? else {
        return Ok(());
    };
    let outbox_dir = data_dir
        .join("plugin-data")
        .join("markovstudio")
        .join("outbox");
    create_private_dir(&outbox_dir)?;
    for (attempt_id, body) in &markov.outbox_files {
        let target = outbox_dir.join(format!("{attempt_id}.json"));
        if target.exists() {
            continue;
        }
        write_atomic_private(&target, body.as_bytes())?;
    }
    Ok(())
}

/// Writes `<home>/migration-rune.json` atomically after `opencode.sqlite` commits.
pub(super) fn write_migration_record(
    conn: &Connection,
    source_dir: &Path,
    markov: &MigratedMarkov,
    now_ms: i64,
) -> Result<(), String> {
    let Some(data_dir) = target_data_dir(conn)? else {
        return Ok(());
    };
    let home_dir = data_dir.parent().unwrap_or(&data_dir);
    let marker = home_dir.join("migration-rune.json");
    let record = serde_json::json!({
        "version": 1,
        "source": source_dir.to_string_lossy(),
        "at": now_ms,
        "connections": markov.connections_count,
        "bindings": markov.bindings_count,
        "runners": markov.runners_count,
        "outboxFiles": markov.outbox_files.iter().map(|(id, _)| id).collect::<Vec<_>>(),
    });
    let bytes = serde_json::to_vec_pretty(&record)
        .map_err(|e| format!("serialize migration-rune.json: {e}"))?;
    write_atomic_private(&marker, &bytes)
}
