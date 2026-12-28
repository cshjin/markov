//! Safe read-only third-party project and configuration importer for MarkovStudio.
//!
//! Scans OpenCode, Claude Code, and Antigravity project lists without reading conversations or
//! separate credential stores, backs up and copies a user-confirmed `opencode.json(c)` with
//! explicit inline-credential disclosure, logs each import to `<MARKOV_HOME>/imports/imports.jsonl`,
//! and registers confirmed directories via the app-level [`MarkovImportHost`] adapter (keeping
//! zero cross-feature dependencies under `features/*`).

#![forbid(unsafe_code)]

pub mod apply;
pub mod scan;
mod view;

use std::collections::{BTreeMap, BTreeSet};
use std::sync::mpsc::{self, Receiver};

use opencode_kernel::{AppEnv, AppFeedback, AppOverlays, Slot};
use opencode_ui::palette::Pal;
use rune::{Cx, El, Key, KeyEvent, Tx};

pub use apply::{AppliedConfig, AppliedProject, ImportRequest, ImportResult, apply_import};
pub use scan::{ImportScan, ImportSource, ScannedConfig, ScannedProject, SourceScan, project_key, scan_imports};

pub const MARKOV_IMPORT_OVERLAY_ID: &str = "markov.import";

/// Kernel slot holding per-window third-party import dialog state (zero fields on `struct App`).
pub static MARKOV_IMPORT: Slot<MarkovImportState> = Slot::new();

/// Object-safe app-level host boundary wired in `apps/desktop/src/surfaces/markov_import.rs`.
pub trait MarkovImportHost: AppEnv + AppFeedback + AppOverlays {
    fn markov_import(&self) -> &MarkovImportState;
    fn markov_import_mut(&mut self) -> &mut MarkovImportState;
    /// Resolved `MARKOV_HOME` path on this computer.
    fn markov_home(&self) -> String;
    /// User home directory path (`HOME` / `USERPROFILE`).
    fn user_home(&self) -> String;
    /// Captured `MARKOV_IMPORT_*` environment entries from launch / login shell.
    fn imported_env(&self) -> BTreeMap<String, String>;
    /// Registers user-confirmed project directories on Home without opening native pickers.
    fn register_projects(&mut self, directories: &[String], tx: &mut Tx);
    /// Reloads the local bundled OpenCode engine after replacing `opencode.json(c)`.
    fn reload_local_engine(&mut self, tx: &mut Tx);
}

#[derive(Default)]
pub enum Phase {
    #[default]
    Closed,
    Scanning {
        rx: Receiver<ImportScan>,
    },
    Ready {
        scan: ImportScan,
        import_config: bool,
        selected: BTreeSet<String>,
        error: Option<String>,
    },
    Applying {
        scan: ImportScan,
        rx: Receiver<Result<ImportResult, String>>,
    },
    Done {
        result: ImportResult,
    },
}

#[derive(Default)]
pub struct MarkovImportState {
    pub phase: Phase,
}

impl MarkovImportState {
    pub fn is_open(&self) -> bool {
        !matches!(self.phase, Phase::Closed)
    }
}

pub fn is_open(host: &dyn MarkovImportHost) -> bool {
    host.markov_import().is_open()
}

/// Opens the Import dialog and starts a non-blocking read-only scan off the UI thread.
pub fn open(host: &mut dyn MarkovImportHost, tx: &mut Tx) {
    let return_focus = tx.focused().map(str::to_owned);
    host.on_overlay_opened(MARKOV_IMPORT_OVERLAY_ID, return_focus);
    let user_home = host.user_home();
    let markov_home = host.markov_home();
    let extra_env = host.imported_env();
    let waker = host.waker();
    let (sender, rx) = mpsc::channel();
    host.markov_import_mut().phase = Phase::Scanning { rx };
    tx.instant();

    #[cfg(not(target_arch = "wasm32"))]
    {
        let _ = std::thread::Builder::new()
            .name("markov-import-scan".into())
            .spawn(move || {
                let result = scan::scan_imports(&user_home, &markov_home, &extra_env);
                let _ = sender.send(result);
                if let Some(wake) = waker {
                    wake();
                }
            });
    }
    #[cfg(target_arch = "wasm32")]
    {
        let _ = (user_home, extra_env, waker);
        let _ = sender.send(ImportScan {
            home: markov_home,
            target_config_exists: false,
            sources: Vec::new(),
        });
    }
}

pub fn close(host: &mut dyn MarkovImportHost, tx: &mut Tx) {
    if !host.markov_import().is_open() {
        return;
    }
    host.markov_import_mut().phase = Phase::Closed;
    host.on_overlay_closed(MARKOV_IMPORT_OVERLAY_ID);
    tx.instant();
}

pub fn toggle_config(host: &mut dyn MarkovImportHost, tx: &mut Tx) {
    if let Phase::Ready { import_config, error, .. } = &mut host.markov_import_mut().phase {
        *import_config = !*import_config;
        *error = None;
        tx.instant();
    }
}

pub fn toggle_project(host: &mut dyn MarkovImportHost, key: &str, tx: &mut Tx) {
    if let Phase::Ready { selected, error, .. } = &mut host.markov_import_mut().phase {
        if !selected.remove(key) {
            selected.insert(key.to_owned());
        }
        *error = None;
        tx.instant();
    }
}

pub fn select_all_projects(host: &mut dyn MarkovImportHost, select_all: bool, tx: &mut Tx) {
    if let Phase::Ready { scan, selected, error, .. } = &mut host.markov_import_mut().phase {
        selected.clear();
        if select_all {
            for src in &scan.sources {
                for proj in &src.projects {
                    selected.insert(project_key(&proj.directory));
                }
            }
        }
        *error = None;
        tx.instant();
    }
}

pub fn submit(host: &mut dyn MarkovImportHost, tx: &mut Tx) {
    let (scan, req) = match &host.markov_import().phase {
        Phase::Ready { scan, import_config, selected, .. } => {
            let mut projects = Vec::new();
            for src in &scan.sources {
                for proj in &src.projects {
                    if selected.contains(&project_key(&proj.directory)) {
                        projects.push((src.source.as_str().to_owned(), proj.directory.clone()));
                    }
                }
            }
            if !*import_config && projects.is_empty() {
                if let Phase::Ready { error, .. } = &mut host.markov_import_mut().phase {
                    *error = Some("Select at least one project or OpenCode configuration to import.".to_owned());
                }
                tx.instant();
                return;
            }
            (
                scan.clone(),
                ImportRequest {
                    config: *import_config,
                    projects,
                },
            )
        }
        _ => return,
    };

    let markov_home = host.markov_home();
    let waker = host.waker();
    let (sender, rx) = mpsc::channel();
    let scan_bg = scan.clone();
    host.markov_import_mut().phase = Phase::Applying { scan, rx };
    tx.instant();

    #[cfg(not(target_arch = "wasm32"))]
    {
        let _ = std::thread::Builder::new()
            .name("markov-import-apply".into())
            .spawn(move || {
                let outcome = apply::apply_import(&req, &scan_bg, &markov_home);
                let _ = sender.send(outcome);
                if let Some(wake) = waker {
                    wake();
                }
            });
    }
    #[cfg(target_arch = "wasm32")]
    {
        let _ = (req, scan_bg, markov_home, waker);
        let _ = sender.send(Err("Import is only available in the native desktop app.".to_owned()));
    }
}

pub fn key(host: &mut dyn MarkovImportHost, ev: &KeyEvent, tx: &mut Tx) -> bool {
    if !host.markov_import().is_open() {
        return false;
    }
    if ev.key == Key::Escape && !ev.mods.cmd && !ev.mods.ctrl && !ev.mods.alt && !ev.mods.shift {
        close(host, tx);
        return true;
    }
    false
}

pub fn poll(host: &mut dyn MarkovImportHost, tx: &mut Tx) -> bool {
    enum Step {
        None,
        Scanned(ImportScan),
        AppliedOk(ImportResult),
        AppliedErr(ImportScan, String),
    }

    let step = match &host.markov_import().phase {
        Phase::Scanning { rx } => match rx.try_recv() {
            Ok(scan) => Step::Scanned(scan),
            Err(_) => Step::None,
        },
        Phase::Applying { scan, rx } => match rx.try_recv() {
            Ok(Ok(res)) => Step::AppliedOk(res),
            Ok(Err(err)) => Step::AppliedErr(scan.clone(), err),
            Err(_) => Step::None,
        },
        _ => Step::None,
    };

    match step {
        Step::None => false,
        Step::Scanned(scan) => {
            let mut selected = BTreeSet::new();
            for src in &scan.sources {
                for proj in &src.projects {
                    selected.insert(project_key(&proj.directory));
                }
            }
            host.markov_import_mut().phase = Phase::Ready {
                scan,
                import_config: false,
                selected,
                error: None,
            };
            tx.instant();
            true
        }
        Step::AppliedOk(result) => {
            let dirs: Vec<String> = result.projects.iter().map(|p| p.directory.clone()).collect();
            let copied_config = result.config.is_some();
            if !dirs.is_empty() {
                host.register_projects(&dirs, tx);
            }
            if copied_config {
                host.reload_local_engine(tx);
            }
            host.markov_import_mut().phase = Phase::Done { result };
            tx.instant();
            true
        }
        Step::AppliedErr(scan, err) => {
            let mut selected = BTreeSet::new();
            for src in &scan.sources {
                for proj in &src.projects {
                    selected.insert(project_key(&proj.directory));
                }
            }
            host.markov_import_mut().phase = Phase::Ready {
                scan,
                import_config: false,
                selected,
                error: Some(err),
            };
            tx.instant();
            true
        }
    }
}

pub fn dialog<H: MarkovImportHost + 'static>(s: &H, p: &Pal, cx: &Cx<H>) -> Vec<El> {
    view::dialog(s, p, cx)
}
