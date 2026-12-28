//! Bundled sibling `opencode-browser-engine` discovery for offline MarkovStudio distributions.

#![forbid(unsafe_code)]

#[cfg(feature = "engine")]
use std::path::{Path, PathBuf};

#[cfg(feature = "engine")]
use net_trust::sidecar::{any_reparse_or_symlink, is_plain_file};

#[cfg(feature = "engine")]
use crate::installer::{ENGINE_BIN_REL, ENGINE_BUNDLE_NAME, Installed};

#[cfg(feature = "engine")]
fn complete_bundle(bundle: &Path) -> Option<PathBuf> {
    let bin = bundle.join(ENGINE_BIN_REL);
    if any_reparse_or_symlink(&[bundle, &bin]) || !is_plain_file(&bin) {
        return None;
    }
    #[cfg(windows)]
    let extras = ["opencode-browser-engine.dll", "chrome_elf.dll", "libcef.dll"];
    #[cfg(target_os = "linux")]
    let extras = ["opencode-browser-engine-helper", "libcef.so"];
    #[cfg(target_os = "macos")]
    let extras = [
        "Contents/Frameworks/Chromium Embedded Framework.framework/Chromium Embedded Framework",
        "Contents/Frameworks/Chromium Embedded Framework.framework/Libraries/libcef_sandbox.dylib",
    ];
    #[cfg(not(any(windows, target_os = "linux", target_os = "macos")))]
    let extras: [&str; 0] = [];
    let ok = extras.iter().all(|name| {
        let file = if cfg!(target_os = "macos") {
            bundle.join(name)
        } else {
            bin.with_file_name(name)
        };
        is_plain_file(&file)
    });
    ok.then_some(bin)
}

/// Finds a complete `opencode-browser-engine` bundle shipped alongside the desktop executable so
/// MarkovStudio runs offline without downloading from `opencode.ai/update`.
#[cfg(feature = "engine")]
pub(crate) fn installed() -> Option<Installed> {
    let exe = std::env::current_exe().ok()?;
    let exe_dir = exe.parent()?;
    let mut bundles = Vec::new();
    #[cfg(target_os = "macos")]
    if let Some(contents) = exe_dir.parent() {
        bundles.push(contents.join("Resources").join(ENGINE_BUNDLE_NAME));
        bundles.push(contents.join("Resources").join("browser-engine").join(ENGINE_BUNDLE_NAME));
        bundles.push(contents.join("Frameworks").join(ENGINE_BUNDLE_NAME));
    }
    bundles.push(exe_dir.join(ENGINE_BUNDLE_NAME));
    bundles.push(exe_dir.join("browser-engine").join(ENGINE_BUNDLE_NAME));
    #[cfg(target_os = "linux")]
    if let Some(prefix) = exe_dir.parent() {
        if let Some(stem) = exe.file_stem().and_then(|s| s.to_str()) {
            bundles.push(prefix.join("share").join(stem).join("browser-engine").join(ENGINE_BUNDLE_NAME));
            bundles.push(prefix.join("share").join(stem).join(ENGINE_BUNDLE_NAME));
        }
        bundles.push(prefix.join("share").join("markovstudio").join("browser-engine").join(ENGINE_BUNDLE_NAME));
    }
    for bundle in bundles {
        if let Some(bin) = complete_bundle(&bundle) {
            return Some(Installed { version: None, bin });
        }
    }
    None
}
