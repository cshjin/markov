//! Safe read-only third-party project and configuration importer for MarkovStudio.
//!
//! Scans OpenCode, Claude Code, and Antigravity project lists without reading conversations or
//! separate credential stores, atomically backs up and copies a user-confirmed `opencode.json(c)`
//! with explicit inline-credential disclosure, registers confirmed directories strictly against
//! MarkovStudio's owned local sidecar before writing `<MARKOV_HOME>/imports/imports.jsonl`, and
//! keeps worker ownership outside dismissible modal state (B10, S4, S5, S6).

#![forbid(unsafe_code)]

pub mod apply;
pub mod scan;
mod view;

use std::collections::{BTreeMap, BTreeSet};
use std::sync::mpsc::{self, Receiver, TryRecvError};

use opencode_kernel::{AppEnv, AppFeedback, AppOverlays, Slot};
use opencode_ui::palette::Pal;
use rune::{Cx, El, Key, KeyEvent, Tx};

pub use apply::{
    AppliedConfig, AppliedProject, FailedProject, ImportRequest, ImportResult, LocalApplyOutcome,
    apply_import,
};
pub use scan::{
    ImportScan, ImportSource, ScannedConfig, ScannedProject, SourceScan, project_key, scan_imports,
};

pub const MARKOV_IMPORT_OVERLAY_ID: &str = "markov.import";

/// Kernel slot holding per-window third-party import dialog & worker state (zero fields on `struct App`).
pub static MARKOV_IMPORT: Slot<MarkovImportState> = Slot::new();

/// Background runner targeting strictly MarkovStudio's owned local sidecar.
pub type LocalEngineRunner = Box<dyn Fn(&[String], bool) -> LocalApplyOutcome + Send>;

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
    /// Returns a `Send` runner bound strictly to MarkovStudio's verified local sidecar (never a
    /// remote server), or `None` when the owned local engine is unavailable.
    fn local_engine_runner(&self) -> Option<LocalEngineRunner>;
    /// Refreshes local project views after local-sidecar project registration completes.
    fn on_local_projects_imported(&mut self, tx: &mut Tx);
}

#[derive(Default)]
pub enum Phase {
    #[default]
    Idle,
    Scanning,
    Ready {
        scan: ImportScan,
        import_config: bool,
        selected: BTreeSet<String>,
        error: Option<String>,
    },
    Applying {
        scan: ImportScan,
    },
    Done {
        result: ImportResult,
    },
}

/// Persistent worker + modal state (S5): worker receivers live independently of `dialog_open` so
/// dismissing the modal never abandons an in-flight apply job or allows duplicate concurrent writes.
#[derive(Default)]
pub struct MarkovImportState {
    pub dialog_open: bool,
    pub phase: Phase,
    scan_job: Option<Receiver<ImportScan>>,
    apply_job: Option<Receiver<Result<ImportResult, String>>>,
}

impl MarkovImportState {
    pub fn is_open(&self) -> bool {
        self.dialog_open
    }

    pub fn is_applying(&self) -> bool {
        self.apply_job.is_some()
    }
}

pub fn is_open(host: &dyn MarkovImportHost) -> bool {
    host.markov_import().is_open()
}

fn select_all_keys(scan: &ImportScan) -> BTreeSet<String> {
    let mut selected = BTreeSet::new();
    for src in &scan.sources {
        for proj in &src.projects {
            selected.insert(proj.key.clone());
        }
    }
    selected
}

/// Opens the Import dialog. If an apply or scan worker is already in flight, re-attaches to it
/// rather than spawning a duplicate worker.
pub fn open(host: &mut dyn MarkovImportHost, tx: &mut Tx) {
    let return_focus = tx.focused().map(str::to_owned);
    host.on_overlay_opened(MARKOV_IMPORT_OVERLAY_ID, return_focus);

    if host.markov_import().apply_job.is_some() || host.markov_import().scan_job.is_some() {
        host.markov_import_mut().dialog_open = true;
        tx.instant();
        return;
    }

    let user_home = host.user_home();
    let markov_home = host.markov_home();
    let extra_env = host.imported_env();
    let waker = host.waker();
    let (sender, rx) = mpsc::channel();
    {
        let st = host.markov_import_mut();
        st.dialog_open = true;
        st.phase = Phase::Scanning;
        st.scan_job = Some(rx);
    }
    tx.instant();

    #[cfg(not(target_arch = "wasm32"))]
    {
        let markov_fallback = markov_home.clone();
        let spawned = std::thread::Builder::new()
            .name("markov-import-scan".into())
            .spawn(move || {
                let result = scan::scan_imports(&user_home, &markov_home, &extra_env);
                let _ = sender.send(result);
                if let Some(wake) = waker {
                    wake();
                }
            });
        if let Err(err) = spawned {
            let st = host.markov_import_mut();
            st.scan_job = None;
            st.phase = Phase::Ready {
                scan: ImportScan {
                    home: markov_fallback,
                    target_config_exists: false,
                    sources: Vec::new(),
                },
                import_config: false,
                selected: BTreeSet::new(),
                error: Some(format!("Could not start import scanner: {err}")),
            };
        }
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
    let st = host.markov_import_mut();
    st.dialog_open = false;
    if st.apply_job.is_none() && st.scan_job.is_none() {
        st.phase = Phase::Idle;
    }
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
            *selected = select_all_keys(scan);
        }
        *error = None;
        tx.instant();
    }
}

pub fn submit(host: &mut dyn MarkovImportHost, tx: &mut Tx) {
    if host.markov_import().apply_job.is_some() {
        return;
    }
    let (scan, req) = match &host.markov_import().phase {
        Phase::Ready { scan, import_config, selected, .. } => {
            let mut projects = Vec::new();
            for src in &scan.sources {
                for proj in &src.projects {
                    if selected.contains(&proj.key) {
                        projects.push((src.source.as_str().to_owned(), proj.directory.clone()));
                    }
                }
            }
            if !*import_config && projects.is_empty() {
                if let Phase::Ready { error, .. } = &mut host.markov_import_mut().phase {
                    *error = Some(
                        "Select at least one project or OpenCode configuration to import."
                            .to_owned(),
                    );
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
    let local_runner = host.local_engine_runner();
    let waker = host.waker();
    let (sender, rx) = mpsc::channel();
    let scan_bg = scan.clone();
    {
        let st = host.markov_import_mut();
        st.phase = Phase::Applying { scan: scan.clone() };
        st.apply_job = Some(rx);
    }
    tx.instant();

    #[cfg(not(target_arch = "wasm32"))]
    {
        let spawned = std::thread::Builder::new()
            .name("markov-import-apply".into())
            .spawn(move || {
                let outcome = apply::apply_import(
                    &req,
                    &scan_bg,
                    &markov_home,
                    local_runner.as_deref(),
                );
                let _ = sender.send(outcome);
                if let Some(wake) = waker {
                    wake();
                }
            });
        if let Err(err) = spawned {
            let st = host.markov_import_mut();
            st.apply_job = None;
            let selected = select_all_keys(&scan);
            st.phase = Phase::Ready {
                scan,
                import_config: false,
                selected,
                error: Some(format!("Could not start import worker: {err}")),
            };
        }
    }
    #[cfg(target_arch = "wasm32")]
    {
        let _ = (req, scan_bg, markov_home, local_runner, waker);
        let _ = sender.send(Err(
            "Import is only available in the native desktop app.".to_owned(),
        ));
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
        ScanDisconnected,
        AppliedOk(ImportResult),
        AppliedErr(String),
    }

    let step = {
        let st = host.markov_import();
        if let Some(rx) = &st.scan_job {
            match rx.try_recv() {
                Ok(scan) => Step::Scanned(scan),
                Err(TryRecvError::Empty) => Step::None,
                Err(TryRecvError::Disconnected) => Step::ScanDisconnected,
            }
        } else if let Some(rx) = &st.apply_job {
            match rx.try_recv() {
                Ok(Ok(res)) => Step::AppliedOk(res),
                Ok(Err(err)) => Step::AppliedErr(err),
                Err(TryRecvError::Empty) => Step::None,
                Err(TryRecvError::Disconnected) => {
                    Step::AppliedErr("Import worker terminated unexpectedly.".to_owned())
                }
            }
        } else {
            Step::None
        }
    };

    match step {
        Step::None => false,
        Step::Scanned(scan) => {
            let selected = select_all_keys(&scan);
            let st = host.markov_import_mut();
            st.scan_job = None;
            st.phase = if st.dialog_open {
                Phase::Ready {
                    scan,
                    import_config: false,
                    selected,
                    error: None,
                }
            } else {
                Phase::Idle
            };
            tx.instant();
            true
        }
        Step::ScanDisconnected => {
            let home = host.markov_home();
            let st = host.markov_import_mut();
            st.scan_job = None;
            st.phase = if st.dialog_open {
                Phase::Ready {
                    scan: ImportScan {
                        home,
                        target_config_exists: false,
                        sources: Vec::new(),
                    },
                    import_config: false,
                    selected: BTreeSet::new(),
                    error: Some("Import scanner terminated unexpectedly.".to_owned()),
                }
            } else {
                Phase::Idle
            };
            tx.instant();
            true
        }
        Step::AppliedOk(result) => {
            let imported_any = !result.projects.is_empty();
            {
                let st = host.markov_import_mut();
                st.apply_job = None;
                st.phase = if st.dialog_open {
                    Phase::Done { result }
                } else {
                    Phase::Idle
                };
            }
            if imported_any {
                host.on_local_projects_imported(tx);
            }
            tx.instant();
            true
        }
        Step::AppliedErr(err) => {
            let prev_scan = match &host.markov_import().phase {
                Phase::Applying { scan } => Some(scan.clone()),
                _ => None,
            };
            let home = host.markov_home();
            let st = host.markov_import_mut();
            st.apply_job = None;
            st.phase = if st.dialog_open {
                let scan = prev_scan.unwrap_or(ImportScan {
                    home,
                    target_config_exists: false,
                    sources: Vec::new(),
                });
                let selected = select_all_keys(&scan);
                Phase::Ready {
                    scan,
                    import_config: false,
                    selected,
                    error: Some(err),
                }
            } else {
                Phase::Idle
            };
            tx.instant();
            true
        }
    }
}

pub fn dialog<H: MarkovImportHost + 'static>(s: &H, p: &Pal, cx: &Cx<H>) -> Vec<El> {
    view::dialog(s, p, cx)
}
