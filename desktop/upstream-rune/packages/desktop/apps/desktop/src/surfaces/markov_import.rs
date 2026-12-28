//! Desktop host adapter wiring `opencode-feature-markov-import` onto [`App`] without introducing
//! any cross-feature dependency between `features/markov-import` and `features/projects`.

#![forbid(unsafe_code)]

use std::collections::BTreeMap;

use opencode_feature_markov_import::{MARKOV_IMPORT, MarkovImportHost, MarkovImportState};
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

    fn register_projects(&mut self, directories: &[String], tx: &mut Tx) {
        for dir in directories {
            self.open_project_dir(dir, false, tx);
        }
    }

    fn reload_local_engine(&mut self, tx: &mut Tx) {
        #[cfg(not(target_arch = "wasm32"))]
        if crate::servers::sidecar::managed() {
            crate::servers::sidecar::restart_from_toast(self, tx);
        }
        #[cfg(target_arch = "wasm32")]
        let _ = tx;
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
