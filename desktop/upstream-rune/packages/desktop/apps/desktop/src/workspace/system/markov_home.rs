//! MarkovStudio home layout (`MARKOV_HOME`), engine environment isolation, free-port
//! allocation, and bundled `markov-core` sidecar resolution.
//!
//! All paths under `<home>` (`$MARKOV_HOME` or `~/.markov`) stay strictly isolated from any
//! independently installed OpenCode CLI, daemon, or desktop profile.

#![forbid(unsafe_code)]

use std::collections::BTreeMap;
use std::ffi::OsString;
use std::net::TcpListener;
use std::path::{Path, PathBuf};
use std::sync::{Mutex, OnceLock};

/// Environment variable overriding MarkovStudio's data home (`~/.markov` by default).
pub const MARKOV_HOME_ENV: &str = "MARKOV_HOME";

/// OpenCode environment variables captured for explicit third-party import (`MARKOV_IMPORT_*`)
/// and stripped from MarkovStudio's bundled engine process.
const IMPORTED_OPENCODE_KEYS: &[&str] = &[
    "OPENCODE_CONFIG",
    "OPENCODE_CONFIG_DIR",
    "OPENCODE_CONFIG_CONTENT",
    "OPENCODE_DB",
];

/// Shell environment keys dropped before merging Unix login-shell vars into the engine env.
const DROPPED_SHELL_KEYS: &[&str] = &[
    "MARKOV_HOME",
    "MARKOV_ENGINE_ROOT",
    "OPENCODE_TEST_HOME",
    "OPENCODE_DESKTOP_TEST_ROOT",
    "OPENCODE_SERVER_URL",
    "OPENCODE_SERVER_PASSWORD",
];

/// Exact 12-key allowlist forwarded to `markov-core desktop-service` (`desktop/src/native/personal.ts`).
const PERSONAL_ENV_ALLOWLIST: &[&str] = &[
    "PATH",
    "LANG",
    "LC_ALL",
    "SYSTEMROOT",
    "WINDIR",
    "TEMP",
    "TMP",
    "TMPDIR",
    "PATHEXT",
    "USERPROFILE",
    "HOMEDRIVE",
    "HOMEPATH",
];

/// Resolved directory layout inside `MARKOV_HOME`.
#[derive(Clone, Debug)]
pub struct MarkovLayout {
    pub home: PathBuf,
    pub desktop: PathBuf,
    pub engine: PathBuf,
    pub engine_config: PathBuf,
    pub engine_state: PathBuf,
    pub engine_db: PathBuf,
    pub personal: PathBuf,
    pub imports: PathBuf,
    pub import_cache: PathBuf,
    pub browser_engine: PathBuf,
}

impl MarkovLayout {
    fn from_home(home: PathBuf) -> Self {
        let desktop = home.join("desktop");
        let engine = home.join("engine");
        let engine_config = engine.join("config").join("opencode");
        let engine_state = engine.join("state");
        let engine_db = engine.join("data").join("opencode").join("opencode.db");
        let personal = home.join("personal");
        let imports = home.join("imports");
        let import_cache = imports.join("cache");
        let browser_engine = desktop.join("browser-engine");
        Self {
            home,
            desktop,
            engine,
            engine_config,
            engine_state,
            engine_db,
            personal,
            imports,
            import_cache,
            browser_engine,
        }
    }

    pub fn service_registration(&self, filename: &str) -> PathBuf {
        self.engine_state.join("opencode").join(filename)
    }
}

fn env_trimmed(var: impl Fn(&str) -> Option<OsString>, key: &str) -> Option<PathBuf> {
    let raw = var(key)?;
    let s = raw.to_string_lossy();
    let trimmed = s.trim();
    (!trimmed.is_empty()).then(|| PathBuf::from(trimmed))
}

/// Resolves `MARKOV_HOME` from `var`, defaulting to `<user-home>/.markov`.
pub fn resolve_home_with(var: impl Fn(&str) -> Option<OsString>) -> Option<PathBuf> {
    if let Some(override_path) = env_trimmed(&var, MARKOV_HOME_ENV) {
        if override_path.is_absolute() {
            return Some(override_path);
        }
        return std::env::current_dir()
            .ok()
            .map(|cwd| cwd.join(&override_path))
            .or(Some(override_path));
    }
    let user_home = rune::dirs::home_from(&var)?;
    Some(user_home.join(".markov"))
}

fn create_dir_private(dir: &Path) -> std::io::Result<()> {
    #[cfg(unix)]
    {
        use std::os::unix::fs::DirBuilderExt;
        std::fs::DirBuilder::new().recursive(true).mode(0o700).create(dir)
    }
    #[cfg(not(unix))]
    {
        std::fs::create_dir_all(dir)
    }
}

fn ensure_layout_dirs(layout: &MarkovLayout) -> std::io::Result<()> {
    for dir in [
        &layout.home,
        &layout.desktop,
        &layout.engine,
        &layout.engine_config,
        &layout.engine_state,
        &layout.personal,
        &layout.imports,
        &layout.import_cache,
        &layout.browser_engine,
    ] {
        create_dir_private(dir)?;
    }
    if let Some(db_dir) = layout.engine_db.parent() {
        create_dir_private(db_dir)?;
    }
    create_dir_private(&layout.engine_state.join("opencode"))
}

static IMPORT_ENV: OnceLock<Mutex<BTreeMap<String, String>>> = OnceLock::new();

fn import_env_store() -> &'static Mutex<BTreeMap<String, String>> {
    IMPORT_ENV.get_or_init(|| {
        let mut captured = BTreeMap::new();
        for (k, v) in std::env::vars_os() {
            let (Ok(key), Ok(val)) = (k.into_string(), v.into_string()) else {
                continue;
            };
            if key.starts_with("MARKOV_IMPORT_") {
                captured.insert(key, val);
            } else if IMPORTED_OPENCODE_KEYS.iter().any(|cand| key_eq(&key, cand)) {
                let target = format!("MARKOV_IMPORT_{}", key.to_ascii_uppercase());
                captured.entry(target).or_insert(val);
            }
        }
        Mutex::new(captured)
    })
}

fn key_eq(a: &str, b: &str) -> bool {
    if cfg!(windows) { a.eq_ignore_ascii_case(b) } else { a == b }
}

fn remove_env_key(env: &mut BTreeMap<String, String>, target: &str) {
    if cfg!(windows) {
        env.retain(|k, _| !k.eq_ignore_ascii_case(target));
    } else {
        env.remove(target);
    }
}

fn set_env_key(env: &mut BTreeMap<String, String>, key: &str, value: String) {
    remove_env_key(env, key);
    env.insert(key.to_owned(), value);
}

/// Initializes MarkovStudio's home layout and snapshots inherited OpenCode env vars once at boot.
pub fn init() {
    let _ = import_env_store();
    if layout().is_none() {
        eprintln!("markovstudio: failed to resolve or create MARKOV_HOME layout");
    }
}

/// Returns MarkovStudio's resolved layout (creating required directories once per process).
///
/// Fails explicitly (`None`) if the home directory cannot be resolved or created — never falling
/// back to upstream `rune-opencode` directories.
pub fn layout() -> Option<&'static MarkovLayout> {
    static LAYOUT: OnceLock<Option<MarkovLayout>> = OnceLock::new();
    LAYOUT
        .get_or_init(|| {
            let _ = import_env_store();
            let home = resolve_home_with(|k| std::env::var_os(k))?;
            let layout = MarkovLayout::from_home(home);
            if let Err(err) = ensure_layout_dirs(&layout) {
                eprintln!(
                    "markovstudio: unable to prepare MARKOV_HOME {}: {err}",
                    layout.home.display()
                );
                return None;
            }
            Some(layout)
        })
        .as_ref()
}

/// Returns captured `MARKOV_IMPORT_*` environment values (inherited + Unix login shell).
pub fn imported_opencode_env() -> BTreeMap<String, String> {
    import_env_store()
        .lock()
        .map(|g| g.clone())
        .unwrap_or_default()
}

/// Sanitizes a probed Unix login-shell environment before merging it into the engine env:
/// records `OPENCODE_CONFIG*`/`OPENCODE_DB` under `MARKOV_IMPORT_*` and strips host/override keys.
#[cfg(unix)]
pub fn sanitize_shell_env(shell_env: &BTreeMap<String, String>) -> BTreeMap<String, String> {
    let mut clean = BTreeMap::new();
    let mut captured = Vec::new();
    for (k, v) in shell_env {
        if k.starts_with("MARKOV_IMPORT_") || DROPPED_SHELL_KEYS.iter().any(|d| d == k) {
            continue;
        }
        if IMPORTED_OPENCODE_KEYS.iter().any(|c| c == k) {
            captured.push((format!("MARKOV_IMPORT_{k}"), v.clone()));
            continue;
        }
        clean.insert(k.clone(), v.clone());
    }
    if !captured.is_empty()
        && let Ok(mut store) = import_env_store().lock()
    {
        for (k, v) in captured {
            store.entry(k).or_insert(v);
        }
    }
    clean
}

/// Applies MarkovStudio's protected engine isolation overrides to `env`.
///
/// Must run both when constructing `service_env` AND again after merging `saved_service_env`
/// so a saved `service.json` `env` block can never redirect the engine outside `MARKOV_HOME`.
pub fn apply_engine_isolation(env: &mut BTreeMap<String, String>) {
    let Some(layout) = layout() else { return };
    for key in [
        "OPENCODE_CONFIG",
        "OPENCODE_CONFIG_CONTENT",
        "OPENCODE_TEST_HOME",
        "OPENCODE_DESKTOP_TEST_ROOT",
        "OPENCODE_SERVER_URL",
        "OPENCODE_SERVER_PASSWORD",
    ] {
        remove_env_key(env, key);
    }
    set_env_key(env, "MARKOV_HOME", layout.home.to_string_lossy().into_owned());
    set_env_key(env, "MARKOV_ENGINE_ROOT", layout.engine.to_string_lossy().into_owned());
    set_env_key(env, "OPENCODE_CONFIG_DIR", layout.engine_config.to_string_lossy().into_owned());
    set_env_key(env, "OPENCODE_DB", layout.engine_db.to_string_lossy().into_owned());
    set_env_key(env, "XDG_STATE_HOME", layout.engine_state.to_string_lossy().into_owned());
}

fn port_occupied(port: u16) -> bool {
    TcpListener::bind(("127.0.0.1", port)).is_err()
}

fn allocate_free_port() -> Option<u16> {
    let listener = TcpListener::bind(("127.0.0.1", 0)).ok()?;
    let port = listener.local_addr().ok()?.port();
    drop(listener);
    (port > 0).then_some(port)
}

/// Allocates a free loopback port inside `<MARKOV_HOME>/engine/config/opencode/service.json`
/// when no active registration exists and the configured port is absent or occupied, so
/// MarkovStudio's bundled engine never collides with an independently running host OpenCode daemon.
pub fn ensure_engine_port(registration_file: &Path) {
    let Some(layout) = layout() else { return };
    if registration_file.exists() {
        return;
    }
    let _ = create_dir_private(&layout.engine_config);
    let config_file = layout.engine_config.join("service.json");
    let mut doc = std::fs::read_to_string(&config_file)
        .ok()
        .and_then(|raw| serde_json::from_str::<serde_json::Map<String, serde_json::Value>>(&raw).ok())
        .unwrap_or_default();
    let current = doc
        .get("port")
        .and_then(serde_json::Value::as_u64)
        .and_then(|p| u16::try_from(p).ok())
        .filter(|&p| p > 0);
    if current.is_some_and(|p| !port_occupied(p)) {
        return;
    }
    let Some(port) = allocate_free_port() else { return };
    doc.insert("port".to_owned(), serde_json::Value::from(port));
    let Ok(bytes) = serde_json::to_vec_pretty(&serde_json::Value::Object(doc)) else {
        return;
    };
    let tmp = layout.engine_config.join(format!(".service.json.{}.tmp", std::process::id()));
    if std::fs::write(&tmp, &bytes).is_ok() {
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let _ = std::fs::set_permissions(&tmp, std::fs::Permissions::from_mode(0o600));
        }
        if std::fs::rename(&tmp, &config_file).is_err() {
            let _ = std::fs::remove_file(&tmp);
        }
    }
}

fn is_bare_markov_core(program: &str) -> bool {
    #[cfg(windows)]
    {
        program.eq_ignore_ascii_case("markov-core")
            || program.eq_ignore_ascii_case("markov-core.exe")
    }
    #[cfg(not(windows))]
    {
        program == "markov-core"
    }
}

#[cfg(debug_assertions)]
fn parse_backend_command(raw: &str) -> Option<Vec<String>> {
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return None;
    }
    let parts = if trimmed.starts_with('[') {
        serde_json::from_str::<Vec<String>>(trimmed).ok()?
    } else {
        trimmed.split_whitespace().map(str::to_owned).collect()
    };
    if parts.is_empty() || parts.iter().any(|p| p.is_empty() || p.contains('\0')) {
        return None;
    }
    Some(parts)
}

fn find_bundled_markov_core() -> Option<PathBuf> {
    let exe = std::env::current_exe().ok()?;
    let exe_dir = exe.parent()?;
    let bin_name = if cfg!(windows) { "markov-core.exe" } else { "markov-core" };
    let mut candidates = Vec::new();
    #[cfg(target_os = "macos")]
    if let Some(contents) = exe_dir.parent() {
        candidates.push(contents.join("Resources").join("markov").join(bin_name));
        candidates.push(contents.join("Resources").join(bin_name));
    }
    candidates.push(exe_dir.join("markov").join(bin_name));
    candidates.push(exe_dir.join("markov-core").join(bin_name));
    candidates.push(exe_dir.join(bin_name));
    #[cfg(target_os = "linux")]
    if let Some(prefix) = exe_dir.parent() {
        if let Some(stem) = exe.file_stem().and_then(|s| s.to_str()) {
            candidates.push(prefix.join("share").join(stem).join("markov").join(bin_name));
            candidates.push(prefix.join("share").join(stem).join(bin_name));
        }
        candidates.push(prefix.join("share").join("markovstudio").join("markov").join(bin_name));
        candidates.push(prefix.join("share").join("markovstudio").join(bin_name));
    }
    candidates.into_iter().find(|p| p.is_file())
}

fn allowlisted_personal_env() -> Vec<(String, String)> {
    let mut out: Vec<(String, String)> = Vec::new();
    let mut has_path = false;
    for (k, v) in std::env::vars_os() {
        let (Ok(key), Ok(val)) = (k.into_string(), v.into_string()) else {
            continue;
        };
        if PERSONAL_ENV_ALLOWLIST.iter().any(|allowed| key.eq_ignore_ascii_case(allowed)) {
            if key.eq_ignore_ascii_case("PATH") && !val.is_empty() {
                has_path = true;
            }
            out.push((key, val));
        }
    }
    #[cfg(unix)]
    if !has_path
        && let Some(login) = crate::servers::sidecar::login_env()
        && let Some(path) = login.get("PATH").filter(|p| !p.is_empty())
    {
        out.push(("PATH".to_owned(), path.clone()));
    }
    let _ = has_path;
    out
}

/// Caller-restricted resolver for bare `"markov-core"` (`desktop/src/native/personal.ts`).
///
/// Security invariants:
/// - Only the genuinely bundled `"markovstudio"` plugin's **app half** (`Tier::Bundled`,
///   `Kind::App`) may spawn `"markov-core"`.
/// - `MARKOV_DESKTOP_BACKEND_COMMAND` override is honored strictly in `cfg!(debug_assertions)`.
/// - The host owns the exact argv (`desktop-service --data-dir <MARKOV_HOME>/personal`),
///   12-key allowlisted `base_env`, cwd, and attached lifecycle (`strict_host_spec = true`),
///   ignoring any JS-supplied args/env/cwd/detached flags.
pub fn resolve_markov_core_for(
    program: &str,
    caller_plugin_id: &str,
    caller_bundled: bool,
    caller_app_half: bool,
) -> Option<opencode_plugin_runtime::process::Resolved> {
    if !is_bare_markov_core(program) {
        return None;
    }
    if !caller_bundled || caller_plugin_id != "markovstudio" || !caller_app_half {
        return Some(opencode_plugin_runtime::process::Resolved {
            program: "\0markov-core-restricted".to_owned(),
            prefix_args: Vec::new(),
            base_env: Some(Vec::new()),
            strict_host_spec: true,
        });
    }
    let Some(layout) = layout() else {
        return Some(opencode_plugin_runtime::process::Resolved {
            program: "\0markov-home-unavailable".to_owned(),
            prefix_args: Vec::new(),
            base_env: Some(Vec::new()),
            strict_host_spec: true,
        });
    };
    #[cfg(debug_assertions)]
    let dev_override = std::env::var("MARKOV_DESKTOP_BACKEND_COMMAND")
        .ok()
        .and_then(|raw| parse_backend_command(&raw));
    #[cfg(not(debug_assertions))]
    let dev_override: Option<Vec<String>> = None;

    let mut argv = dev_override
        .or_else(|| find_bundled_markov_core().map(|p| vec![p.to_string_lossy().into_owned()]))
        .unwrap_or_else(|| {
            if cfg!(debug_assertions) {
                vec!["markov".to_owned()]
            } else {
                vec!["\0markov-core-not-bundled".to_owned()]
            }
        });
    let resolved_program = argv.remove(0);
    argv.push("desktop-service".to_owned());
    argv.push("--data-dir".to_owned());
    argv.push(layout.personal.to_string_lossy().into_owned());
    Some(opencode_plugin_runtime::process::Resolved {
        program: resolved_program,
        prefix_args: argv,
        base_env: Some(allowlisted_personal_env()),
        strict_host_spec: true,
    })
}
