//! Dedicated bounded decoder for `plugin.markovstudio/research` during `drafts.sqlite` ->
//! `opencode.sqlite` migration (B1, B11, S9).
//!
//! Safety invariants:
//! - Independent completion flag (`FLAG_MARKOV_SEED_SETTLED`): runs even if Electron
//!   `window-state-*.json` files exist beside `drafts.sqlite` or if `migration-rune.json` write
//!   was interrupted on a prior launch.
//! - Reserved 4 MiB budget (independent of upstream's 128 KiB per-row / 1 MiB shared plugin cap);
//!   refuses silent skips on oversized or malformed state.
//! - Recursively strips any `encryptedCredential` field from all retained JSON values.
//! - Normalizes legacy `"local"` runtime across connections, bindings, runners, composite runner
//!   keys (`<connection>:<agent>:<runtime>`), and outbox `runnerKey` references (`S9`).
//! - Strictly validates every outbox receipt schema, rejects duplicate/conflicting attempt IDs,
//!   compares any pre-existing outbox file byte-for-byte (failing on conflict), `sync_all()`s
//!   every temp file before atomic rename, and refuses silent drop of pre-existing differing
//!   `plugin.markovstudio/research` rows in `opencode.sqlite`.

use std::collections::{HashMap, HashSet};
use std::ffi::OsStr;
use std::fs::File;
use std::io::Write as _;
use std::path::{Path, PathBuf};

use rusqlite::{Connection, OptionalExtension, TransactionBehavior};
use serde_json::{Map, Value};

use super::legacy::{LegacyStores, OfficialState};
use super::snapshot::{PickResult, pick_dir};
use crate::native::{boot_record, schema};

/// Reserved budget for `plugin.markovstudio/research` (4 MiB, separate from upstream's 1 MiB pool).
pub(super) const MAX_MARKOV_RESEARCH_BYTES: usize = 4 * 1024 * 1024;
const MAX_ITEMS: usize = 2048;
pub(crate) const MARKOV_NS: &str = "plugin.markovstudio";
pub(crate) const MARKOV_KEY: &str = "research";

/// Decoded MarkovStudio persistent research state ready for atomic SQLite + outbox commit.
#[derive(Clone, Debug)]
pub(crate) struct MigratedMarkov {
    pub(crate) state_json: String,
    pub(crate) outbox_files: Vec<(String, String)>,
    pub(crate) connections_count: usize,
    pub(crate) bindings_count: usize,
    pub(crate) runners_count: usize,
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

fn normalize_composite_runner_key(raw_key: &str, connection: &str, agent: &str, norm_runtime: &str) -> String {
    let legacy = format!("{connection}:{agent}:local");
    if raw_key == legacy {
        return format!("{connection}:{agent}:{norm_runtime}");
    }
    if let Some(prefix) = raw_key.strip_suffix(":local") {
        return format!("{prefix}:{norm_runtime}");
    }
    raw_key.to_owned()
}

/// Recursively removes any `encryptedCredential` key from arbitrary nested JSON objects/arrays.
fn strip_encrypted_credentials(val: &mut Value) {
    match val {
        Value::Object(map) => {
            map.remove("encryptedCredential");
            for v in map.values_mut() {
                strip_encrypted_credentials(v);
            }
        }
        Value::Array(items) => {
            for item in items {
                strip_encrypted_credentials(item);
            }
        }
        _ => {}
    }
}

fn req_str<'a>(obj: &'a Map<String, Value>, key: &str, ctx: &str) -> Result<&'a str, String> {
    obj.get(key)
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty())
        .ok_or_else(|| {
            format!("malformed {MARKOV_NS}/{MARKOV_KEY}: {ctx}.{key} must be a non-empty string")
        })
}

fn sanitize_user(v: &Value, ctx: &str) -> Result<Value, String> {
    let obj = v
        .as_object()
        .ok_or_else(|| format!("malformed {MARKOV_NS}/{MARKOV_KEY}: {ctx}.user must be an object"))?;
    let id = req_str(obj, "id", ctx)?;
    if !is_hex_id(id) {
        return Err(format!("malformed {MARKOV_NS}/{MARKOV_KEY}: invalid {ctx}.user.id"));
    }
    let name = obj
        .get("name")
        .and_then(Value::as_str)
        .ok_or_else(|| format!("malformed {MARKOV_NS}/{MARKOV_KEY}: missing {ctx}.user.name"))?;
    let handle = obj
        .get("handle")
        .and_then(Value::as_str)
        .ok_or_else(|| format!("malformed {MARKOV_NS}/{MARKOV_KEY}: missing {ctx}.user.handle"))?;
    let mut out = Map::with_capacity(3);
    out.insert("id".into(), Value::String(id.to_owned()));
    out.insert("name".into(), Value::String(name.to_owned()));
    out.insert("handle".into(), Value::String(handle.to_owned()));
    Ok(Value::Object(out))
}

fn sanitize_connections(raw: &Value) -> Result<Vec<Value>, String> {
    let arr = raw
        .as_array()
        .ok_or_else(|| format!("malformed {MARKOV_NS}/{MARKOV_KEY}: connections must be an array"))?;
    if arr.len() > MAX_ITEMS {
        return Err(format!("oversized {MARKOV_NS}/{MARKOV_KEY}: too many connections"));
    }
    let mut out = Vec::with_capacity(arr.len());
    for (idx, item) in arr.iter().enumerate() {
        let ctx = format!("connections[{idx}]");
        let obj = item
            .as_object()
            .ok_or_else(|| format!("malformed {MARKOV_NS}/{MARKOV_KEY}: {ctx} must be an object"))?;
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
        out.push(Value::Object(clean));
    }
    Ok(out)
}

fn sanitize_bindings(raw: &Value) -> Result<Vec<Value>, String> {
    let arr = raw
        .as_array()
        .ok_or_else(|| format!("malformed {MARKOV_NS}/{MARKOV_KEY}: bindings must be an array"))?;
    if arr.len() > MAX_ITEMS {
        return Err(format!("oversized {MARKOV_NS}/{MARKOV_KEY}: too many bindings"));
    }
    let mut out = Vec::with_capacity(arr.len());
    for (idx, item) in arr.iter().enumerate() {
        let ctx = format!("bindings[{idx}]");
        let obj = item
            .as_object()
            .ok_or_else(|| format!("malformed {MARKOV_NS}/{MARKOV_KEY}: {ctx} must be an object"))?;
        let native_server = normalize_runtime(Some(req_str(obj, "nativeServer", &ctx)?));
        let native_session = req_str(obj, "nativeSession", &ctx)?;
        let connection = req_str(obj, "connection", &ctx)?;
        let workspace = req_str(obj, "workspace", &ctx)?;
        if !is_hex_id(workspace) {
            return Err(format!("malformed {MARKOV_NS}/{MARKOV_KEY}: invalid {ctx}.workspace"));
        }
        let mut clean = Map::with_capacity(5);
        clean.insert("nativeServer".into(), Value::String(native_server));
        clean.insert("nativeSession".into(), Value::String(native_session.to_owned()));
        clean.insert("connection".into(), Value::String(connection.to_owned()));
        clean.insert("workspace".into(), Value::String(workspace.to_owned()));
        if let Some(project) = obj.get("project").filter(|v| !v.is_null()) {
            let proj = project
                .as_str()
                .filter(|s| is_hex_id(s))
                .ok_or_else(|| format!("malformed {MARKOV_NS}/{MARKOV_KEY}: invalid {ctx}.project"))?;
            clean.insert("project".into(), Value::String(proj.to_owned()));
        }
        out.push(Value::Object(clean));
    }
    Ok(out)
}

fn sanitize_runners(raw: &Value) -> Result<(Vec<Value>, HashMap<String, String>), String> {
    let arr = raw
        .as_array()
        .ok_or_else(|| format!("malformed {MARKOV_NS}/{MARKOV_KEY}: runners must be an array"))?;
    if arr.len() > MAX_ITEMS {
        return Err(format!("oversized {MARKOV_NS}/{MARKOV_KEY}: too many runners"));
    }
    let mut out = Vec::with_capacity(arr.len());
    let mut key_renames = HashMap::new();
    for (idx, item) in arr.iter().enumerate() {
        let ctx = format!("runners[{idx}]");
        let obj = item
            .as_object()
            .ok_or_else(|| format!("malformed {MARKOV_NS}/{MARKOV_KEY}: {ctx} must be an object"))?;
        let raw_key = req_str(obj, "key", &ctx)?;
        let connection = req_str(obj, "connection", &ctx)?;
        let agent = req_str(obj, "agent", &ctx)?;
        let runner = req_str(obj, "runner", &ctx)?;
        if !is_hex_id(agent) || !is_hex_id(runner) {
            return Err(format!("malformed {MARKOV_NS}/{MARKOV_KEY}: invalid id in {ctx}"));
        }
        let runtime = normalize_runtime(obj.get("runtime").and_then(Value::as_str));
        let key = normalize_composite_runner_key(raw_key, connection, agent, &runtime);
        if key != raw_key {
            key_renames.insert(raw_key.to_owned(), key.clone());
        }
        let mut clean = Map::with_capacity(5);
        clean.insert("key".into(), Value::String(key));
        clean.insert("connection".into(), Value::String(connection.to_owned()));
        clean.insert("agent".into(), Value::String(agent.to_owned()));
        clean.insert("runtime".into(), Value::String(runtime));
        clean.insert("runner".into(), Value::String(runner.to_owned()));
        out.push(Value::Object(clean));
    }
    Ok((out, key_renames))
}

fn validate_payload(payload: &Value, ctx: &str) -> Result<Value, String> {
    let obj = payload
        .as_object()
        .ok_or_else(|| format!("malformed {MARKOV_NS}/{MARKOV_KEY}: {ctx}.payload must be an object"))?;
    let epoch = obj
        .get("epoch")
        .and_then(|v| v.as_f64())
        .filter(|n| n.is_finite())
        .ok_or_else(|| format!("malformed {MARKOV_NS}/{MARKOV_KEY}: {ctx}.payload.epoch must be a finite number"))?;
    let _ = epoch;
    let manifest = obj
        .get("input_manifest_sha256")
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty())
        .ok_or_else(|| {
            format!("malformed {MARKOV_NS}/{MARKOV_KEY}: {ctx}.payload.input_manifest_sha256 must be a non-empty string")
        })?;
    let _ = manifest;
    let res = obj
        .get("result")
        .and_then(Value::as_object)
        .ok_or_else(|| format!("malformed {MARKOV_NS}/{MARKOV_KEY}: {ctx}.payload.result must be an object"))?;
    if !res.get("summary").is_some_and(Value::is_string) {
        return Err(format!("malformed {MARKOV_NS}/{MARKOV_KEY}: {ctx}.payload.result.summary must be a string"));
    }
    for field in ["citations", "unknowns"] {
        let Some(list) = res.get(field).and_then(Value::as_array) else {
            return Err(format!("malformed {MARKOV_NS}/{MARKOV_KEY}: {ctx}.payload.result.{field} must be a string array"));
        };
        if !list.iter().all(Value::is_string) {
            return Err(format!("malformed {MARKOV_NS}/{MARKOV_KEY}: {ctx}.payload.result.{field} must contain strings"));
        }
    }
    if !res.get("evidence").is_some_and(Value::is_object) {
        return Err(format!("malformed {MARKOV_NS}/{MARKOV_KEY}: {ctx}.payload.result.evidence must be an object"));
    }
    let mut clean = payload.clone();
    strip_encrypted_credentials(&mut clean);
    Ok(clean)
}

fn sanitize_outbox(
    raw: &Value,
    runner_renames: &HashMap<String, String>,
) -> Result<(Vec<Value>, Vec<(String, String)>), String> {
    let arr = raw
        .as_array()
        .ok_or_else(|| format!("malformed {MARKOV_NS}/{MARKOV_KEY}: outbox must be an array"))?;
    if arr.len() > MAX_ITEMS {
        return Err(format!("oversized {MARKOV_NS}/{MARKOV_KEY}: too many outbox items"));
    }
    let mut clean_items = Vec::with_capacity(arr.len());
    let mut files = Vec::new();
    let mut seen_ids = HashSet::with_capacity(arr.len());
    for (idx, item) in arr.iter().enumerate() {
        let ctx = format!("outbox[{idx}]");
        let obj = item
            .as_object()
            .ok_or_else(|| format!("malformed {MARKOV_NS}/{MARKOV_KEY}: {ctx} must be an object"))?;
        let id = obj
            .get("id")
            .or_else(|| obj.get("attemptId"))
            .and_then(Value::as_str)
            .filter(|s| is_hex_id(s))
            .ok_or_else(|| format!("malformed {MARKOV_NS}/{MARKOV_KEY}: invalid {ctx}.id"))?;
        if !seen_ids.insert(id.to_owned()) {
            return Err(format!(
                "refusing silent skip: duplicate outbox attempt id {id} in {MARKOV_NS}/{MARKOV_KEY}"
            ));
        }
        let task = obj
            .get("task")
            .or_else(|| obj.get("taskId"))
            .and_then(Value::as_str)
            .filter(|s| is_hex_id(s))
            .ok_or_else(|| format!("malformed {MARKOV_NS}/{MARKOV_KEY}: invalid {ctx}.task"))?;
        let connection = obj
            .get("connection")
            .or_else(|| obj.get("connectionId"))
            .and_then(Value::as_str)
            .filter(|s| !s.is_empty())
            .ok_or_else(|| format!("malformed {MARKOV_NS}/{MARKOV_KEY}: missing {ctx}.connection"))?;
        let raw_runner_key = req_str(obj, "runnerKey", &ctx)?;
        let runner_key = runner_renames
            .get(raw_runner_key)
            .cloned()
            .unwrap_or_else(|| {
                raw_runner_key
                    .strip_suffix(":local")
                    .map_or_else(|| raw_runner_key.to_owned(), |p| format!("{p}:sidecar"))
            });
        let payload = validate_payload(
            obj.get("payload")
                .ok_or_else(|| format!("malformed {MARKOV_NS}/{MARKOV_KEY}: missing {ctx}.payload"))?,
            &ctx,
        )?;
        let archived = match obj.get("archived") {
            None | Some(Value::Null) => false,
            Some(Value::Bool(b)) => *b,
            Some(_) => {
                return Err(format!(
                    "malformed {MARKOV_NS}/{MARKOV_KEY}: {ctx}.archived must be a boolean"
                ));
            }
        };
        let error = match obj.get("error") {
            None | Some(Value::Null) => None,
            Some(Value::String(s)) => Some(s.clone()),
            Some(_) => {
                return Err(format!(
                    "malformed {MARKOV_NS}/{MARKOV_KEY}: {ctx}.error must be a string"
                ));
            }
        };
        let kind = match obj.get("kind") {
            None | Some(Value::Null) => None,
            Some(Value::String(s)) if !s.is_empty() => Some(s.clone()),
            Some(_) => {
                return Err(format!(
                    "malformed {MARKOV_NS}/{MARKOV_KEY}: {ctx}.kind must be a non-empty string"
                ));
            }
        };

        let mut clean = Map::with_capacity(8);
        clean.insert("id".into(), Value::String(id.to_owned()));
        clean.insert("task".into(), Value::String(task.to_owned()));
        clean.insert("connection".into(), Value::String(connection.to_owned()));
        clean.insert("runnerKey".into(), Value::String(runner_key));
        clean.insert("payload".into(), payload);
        if let Some(k) = kind {
            clean.insert("kind".into(), Value::String(k));
        }
        if let Some(err) = error {
            clean.insert("error".into(), Value::String(err));
        }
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
    if !state.exists(MARKOV_NS, MARKOV_KEY)? {
        return Ok(None);
    }
    let raw = state
        .get(MARKOV_NS, MARKOV_KEY, MAX_MARKOV_RESEARCH_BYTES)?
        .ok_or_else(|| {
            format!(
                "refusing silent skip: {MARKOV_NS}/{MARKOV_KEY} exceeds reserved {MAX_MARKOV_RESEARCH_BYTES}-byte migration budget"
            )
        })?;
    let parsed: Value = serde_json::from_str(&raw)
        .map_err(|e| format!("refusing silent skip: malformed JSON in {MARKOV_NS}/{MARKOV_KEY}: {e}"))?;
    let obj = parsed
        .as_object()
        .ok_or_else(|| format!("refusing silent skip: {MARKOV_NS}/{MARKOV_KEY} root must be a JSON object"))?;

    let connections = sanitize_connections(
        obj.get("connections")
            .ok_or_else(|| format!("refusing silent skip: {MARKOV_NS}/{MARKOV_KEY} missing connections"))?,
    )?;
    let bindings = sanitize_bindings(
        obj.get("bindings")
            .ok_or_else(|| format!("refusing silent skip: {MARKOV_NS}/{MARKOV_KEY} missing bindings"))?,
    )?;
    let (runners, runner_renames) = sanitize_runners(
        obj.get("runners")
            .ok_or_else(|| format!("refusing silent skip: {MARKOV_NS}/{MARKOV_KEY} missing runners"))?,
    )?;
    let (outbox, outbox_files) = sanitize_outbox(
        obj.get("outbox")
            .ok_or_else(|| format!("refusing silent skip: {MARKOV_NS}/{MARKOV_KEY} missing outbox"))?,
        &runner_renames,
    )?;

    let mut clean = Map::with_capacity(5);
    clean.insert("connections".into(), Value::Array(connections));
    clean.insert("bindings".into(), Value::Array(bindings));
    clean.insert("runners".into(), Value::Array(runners));
    clean.insert("outbox".into(), Value::Array(outbox));
    if let Some(selected) = obj.get("selected").filter(|v| !v.is_null()) {
        let sel = selected
            .as_str()
            .filter(|s| !s.is_empty())
            .ok_or_else(|| format!("malformed {MARKOV_NS}/{MARKOV_KEY}: selected must be a non-empty string"))?;
        clean.insert("selected".into(), Value::String(sel.to_owned()));
    }
    let mut root_val = Value::Object(clean);
    strip_encrypted_credentials(&mut root_val);

    let connections_count = root_val["connections"].as_array().map_or(0, Vec::len);
    let bindings_count = root_val["bindings"].as_array().map_or(0, Vec::len);
    let runners_count = root_val["runners"].as_array().map_or(0, Vec::len);
    let state_json = serde_json::to_string(&root_val)
        .map_err(|e| format!("serialize migrated {MARKOV_NS}/{MARKOV_KEY}: {e}"))?;
    if state_json.len() > MAX_MARKOV_RESEARCH_BYTES {
        return Err(format!(
            "refusing silent skip: sanitized {MARKOV_NS}/{MARKOV_KEY} exceeds {MAX_MARKOV_RESEARCH_BYTES} bytes"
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
    let write_res = (|| -> std::io::Result<()> {
        let mut f = File::create(&tmp)?;
        f.write_all(bytes)?;
        f.sync_all()?;
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            f.set_permissions(std::fs::Permissions::from_mode(0o600))?;
        }
        Ok(())
    })();
    if let Err(e) = write_res {
        let _ = std::fs::remove_file(&tmp);
        return Err(format!("write {}: {e}", tmp.display()));
    }
    if let Err(e) = std::fs::rename(&tmp, path) {
        let _ = std::fs::remove_file(&tmp);
        return Err(format!("rename {} -> {}: {e}", tmp.display(), path.display()));
    }
    Ok(())
}

/// Verifies that no conflicting `plugin.markovstudio/research` row already exists in `opencode.sqlite`.
pub(super) fn verify_state_row_compatible(conn: &Connection, incoming_json: &str) -> Result<bool, String> {
    let existing: Option<String> = conn
        .query_row(
            "SELECT value FROM state WHERE name = ?1 AND key = ?2",
            [MARKOV_NS, MARKOV_KEY],
            |r| r.get(0),
        )
        .optional()
        .map_err(|e| format!("check existing {MARKOV_NS}/{MARKOV_KEY}: {e}"))?;
    match existing {
        None => Ok(false),
        Some(cur) if cur == incoming_json => Ok(true),
        Some(_) => Err(format!(
            "refusing silent skip: conflicting existing {MARKOV_NS}/{MARKOV_KEY} row in opencode.sqlite"
        )),
    }
}

/// Idempotently writes pending outbox receipts into `<data>/plugin-data/markovstudio/outbox/`
/// BEFORE committing settlement flags, verifying byte-for-byte identity if a file already exists.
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
            let existing = std::fs::read(&target)
                .map_err(|e| format!("read existing outbox receipt {}: {e}", target.display()))?;
            if existing == body.as_bytes() {
                continue;
            }
            return Err(format!(
                "refusing silent skip: conflicting existing outbox receipt {}",
                target.display()
            ));
        }
        write_atomic_private(&target, body.as_bytes())?;
    }
    Ok(())
}

/// Writes `<home>/migration-rune.json` atomically (`sync_all` + rename) after `opencode.sqlite` commits.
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

/// Independent Markov migration pass (`FLAG_MARKOV_SEED_SETTLED`): runs even if general Desktop
/// seed was skipped (e.g., due to Electron `window-state-*.json` files) or if a previous launch
/// was interrupted before writing `<home>/migration-rune.json`.
///
/// Returns `(next_flags, inserted_state_row)` so the caller can populate the live cache.
pub(crate) fn ensure_markov_migrated(
    conn: &mut Connection,
    official: &[PathBuf],
    scratch_parent: &Path,
    flags: u32,
    now_ms: i64,
) -> Result<(u32, Option<(String, String, String)>), String> {
    if flags & schema::FLAG_MARKOV_SEED_SETTLED != 0 {
        return Ok((flags, None));
    }
    if official.is_empty() {
        let next_flags = flags | schema::FLAG_MARKOV_SEED_SETTLED;
        schema::set_flags(conn, next_flags).map_err(|e| format!("set markov seed flag: {e}"))?;
        return Ok((next_flags, None));
    }
    let mut read_result: Option<(PathBuf, Option<MigratedMarkov>)> = None;
    for in_place in [true, false] {
        let (dir, snap) = match pick_dir(official, scratch_parent, in_place) {
            PickResult::None => {
                let next_flags = flags | schema::FLAG_MARKOV_SEED_SETTLED;
                schema::set_flags(conn, next_flags).map_err(|e| format!("set markov seed flag: {e}"))?;
                return Ok((next_flags, None));
            }
            PickResult::Failed(super::SeedFailure::Transient(why))
            | PickResult::Failed(super::SeedFailure::Invalid(why)) => return Err(why),
            PickResult::Picked(d, s) => (d, s),
        };
        let has_state = snap.has_table("state").map_err(|e| e.to_string())?;
        let mut notes = Vec::new();
        let legacy = LegacyStores::load(&dir, &mut notes)?;
        let state = OfficialState::new(snap.conn_opt(), has_state, &legacy);
        let decoded = collect_markov_research(&state);
        let held = snap.held();
        drop(snap);
        match decoded {
            Ok(opt) if held => {
                read_result = Some((dir, opt));
                break;
            }
            Err(why) if held => return Err(why),
            _ => {}
        }
    }
    let Some((source_dir, maybe_markov)) = read_result else {
        return Err("drafts.sqlite changed while reading plugin.markovstudio/research".to_owned());
    };
    let Some(migrated) = maybe_markov else {
        let next_flags = flags | schema::FLAG_MARKOV_SEED_SETTLED;
        schema::set_flags(conn, next_flags).map_err(|e| format!("set markov seed flag: {e}"))?;
        return Ok((next_flags, None));
    };

    let already_present = verify_state_row_compatible(conn, &migrated.state_json)?;
    stage_outbox_receipts(conn, &migrated)?;
    let inserted_row = if !already_present {
        let tx = conn
            .transaction_with_behavior(TransactionBehavior::Immediate)
            .map_err(|e| format!("begin markov migration tx: {e}"))?;
        tx.execute(
            "INSERT INTO state (name, key, value, updated_at) VALUES (?1, ?2, ?3, ?4)",
            (MARKOV_NS, MARKOV_KEY, &migrated.state_json, now_ms),
        )
        .map_err(|e| format!("insert {MARKOV_NS}/{MARKOV_KEY}: {e}"))?;
        boot_record::rebuild(&tx).map_err(|e| format!("rebuild boot record: {e}"))?;
        tx.commit().map_err(|e| format!("commit markov migration: {e}"))?;
        Some((MARKOV_NS.to_owned(), MARKOV_KEY.to_owned(), migrated.state_json.clone()))
    } else {
        None
    };
    write_migration_record(conn, &source_dir, &migrated, now_ms)?;
    let next_flags = flags | schema::FLAG_MARKOV_SEED_SETTLED;
    schema::set_flags(conn, next_flags).map_err(|e| format!("set markov seed flag: {e}"))?;
    Ok((next_flags, inserted_row))
}
