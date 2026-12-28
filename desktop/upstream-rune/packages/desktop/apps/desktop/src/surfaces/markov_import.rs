//! Desktop host adapter wiring `opencode-feature-markov-import` onto [`App`] without introducing
//! any cross-feature dependency between `features/markov-import` and `features/projects`.
//!
//! Security & correctness invariants (B10):
//! - Project registration and config reload target STRICTLY MarkovStudio's verified owned local
//!   sidecar (`servers::runtime::own_server()` where `Server::is_local()`), never the active
//!   remote server.
//! - Config reload uses `POST /api/location/reload` (matching `Write::Reload`) instead of
//!   restarting the sidecar process.

#![forbid(unsafe_code)]

use std::collections::BTreeMap;

use opencode_feature_markov_import::{
    LocalApplyOutcome, LocalEngineRunner, MARKOV_IMPORT, MarkovImportHost, MarkovImportState,
};
use opencode_ui::palette::Pal;
use rune::{Cx, El, KeyEvent, Tx};

pub use opencode_feature_markov_import::MARKOV_IMPORT_OVERLAY_ID;

use crate::App;

impl MarkovImportHost for App {
    fn markov_import(&self) -> &MarkovImportState {
        self.kernel.slots.get(&MARKOV_IMPORT)
    }

    fn markov_import_mut(&mut self) -> &mut MarkovImportState {
        self.kernel.slots.get_mut(&MARKOV_IMPORT)
    }

    fn markov_home(&self) -> String {
        #[cfg(not(target_arch = "wasm32"))]
        if let Some(layout) = crate::workspace::system::markov_home::layout() {
            return layout.home.to_string_lossy().into_owned();
        }
        "~/.markov".to_owned()
    }

    fn user_home(&self) -> String {
        crate::dirs::home()
    }

    fn imported_env(&self) -> BTreeMap<String, String> {
        #[cfg(not(target_arch = "wasm32"))]
        {
            crate::workspace::system::markov_home::imported_opencode_env()
        }
        #[cfg(target_arch = "wasm32")]
        {
            BTreeMap::new()
        }
    }

    fn local_engine_runner(&self) -> Option<LocalEngineRunner> {
        #[cfg(not(target_arch = "wasm32"))]
        {
            let own = crate::servers::runtime::own_server().filter(opencode_kit::client::Server::is_local)?;
            Some(Box::new(move |directories: &[String], reload_config: bool| {
                opencode_kit::async_task::block_on_fast(async {
                    let mut outcome = LocalApplyOutcome::default();
                    for dir in directories {
                        match own.open_project(dir).await {
                            Ok(_) => outcome.registered.push(dir.clone()),
                            Err(err) => outcome.failed.push((dir.clone(), err.to_string())),
                        }
                    }
                    if reload_config
                        && let Err(err) = own.write("POST", "/api/location/reload", None).await
                    {
                        outcome.reload_error = Some(err.to_string());
                    }
                    outcome
                })
            }))
        }
        #[cfg(target_arch = "wasm32")]
        {
            None
        }
    }

    fn on_local_projects_imported(&mut self, tx: &mut Tx) {
        if crate::servers::runtime::active(self).is_sidecar()
            && let crate::Source::Live { requests: Some(r), .. } = &*self.source
        {
            r.send(opencode_kit::client::Request::Projects).ok();
            tx.instant();
        }
    }
}

pub fn open(s: &mut App, tx: &mut Tx) {
    opencode_feature_markov_import::open(s, tx);
}

pub fn is_open(s: &App) -> bool {
    opencode_feature_markov_import::is_open(s)
}

pub fn key(s: &mut App, ev: &KeyEvent, tx: &mut Tx) -> bool {
    opencode_feature_markov_import::key(s, ev, tx)
}

pub fn poll(s: &mut App, tx: &mut Tx) -> bool {
    opencode_feature_markov_import::poll(s, tx)
}

pub fn dialog(s: &App, p: &Pal, cx: &Cx<App>) -> Vec<El> {
    opencode_feature_markov_import::dialog(s, p, cx)
}

pub fn register(b: &mut opencode_kernel::KernelBuilder<App>) {
    use opencode_kernel::OverlayRegistration;
    b.register_slot(&MARKOV_IMPORT);
    b.schedule(crate::tick::stage::INGEST_LOCAL, "markov_import.poll", |s, _, tx| poll(s, tx));
    b.register_overlay(
        OverlayRegistration::<App>::new(MARKOV_IMPORT_OVERLAY_ID)
            .with_is_open(is_open)
            .with_render(crate::overlays::layer::ACTION_DIALOG, |s, cx| {
                dialog(s, &crate::palette::pal(s.dark(cx)), cx)
            })
            .with_key(key),
    );
}
