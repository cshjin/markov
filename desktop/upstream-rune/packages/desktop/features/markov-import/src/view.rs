//! Native Rune `DialogSize::Large` modal dialog for third-party project and config import.

#![forbid(unsafe_code)]

use std::collections::BTreeSet;

use opencode_ui::focus::FocusExt;
use opencode_ui::palette::{Pal, kit};
use opencode_ui::widgets::{self, DialogSize, Fit, button, dialog_window, sized_modal};
use rune::{Cx, El, TextStyle, Tx, col, el, row, spacer, text};
use rune_kit::ButtonVariant;

use crate::scan::{ImportScan, ImportSource};
use crate::{MarkovImportHost, Phase};

const DIALOG_TITLE: TextStyle = TextStyle::new(15.0, 540.0).lh(20.0).tracking(-0.13);
const SECTION_TITLE: TextStyle = TextStyle::new(13.0, 540.0).lh(18.0).tracking(-0.04);
const BODY: TextStyle = TextStyle::new(13.0, 440.0).lh(19.0).tracking(-0.04);
const SMALL: TextStyle = TextStyle::new(12.0, 440.0).lh(17.0).tracking(-0.02);

fn checkbox_row<H: MarkovImportHost + 'static>(
    p: &Pal,
    key: String,
    checked: bool,
    title: String,
    subtitle: Option<String>,
    on_toggle: impl Fn(&mut H, &mut Tx) + 'static,
) -> El {
    let box_el = el()
        .size(16.0, 16.0)
        .radius(4.0)
        .border(1.0, if checked { p.accent } else { p.q.border_strong })
        .fill(if checked { p.accent } else { p.bg_base })
        .center()
        .child(text(if checked { "✓" } else { "" }).font(SMALL).color(p.v2.text_inverse));

    let mut labels = col()
        .grow(1.0)
        .shrink()
        .min_w(0.0)
        .gap(2.0)
        .child(text(title.clone()).font(BODY).color(p.text).truncate());
    if let Some(sub) = subtitle {
        labels = labels.child(text(sub).font(SMALL).color(p.muted).wrap());
    }

    row()
        .key(key)
        .role("checkbox")
        .label(title)
        .w_full()
        .px(10.0)
        .py(8.0)
        .gap(10.0)
        .radius(6.0)
        .center_y()
        .hover(p.hover)
        .focus_inset(p)
        .on_press(on_toggle)
        .child(box_el)
        .child(labels)
}

fn ready_body<H: MarkovImportHost + 'static>(
    p: &Pal,
    scan: &ImportScan,
    import_config: bool,
    selected: &BTreeSet<String>,
    error: Option<&str>,
) -> El {
    let mut content = col().w_full().gap(14.0);
    content = content.child(
        text(format!(
            "Reads project folders only; conversations and separate credential stores stay untouched. Target home: {}",
            scan.home
        ))
        .font(SMALL)
        .color(p.muted)
        .wrap(),
    );

    if let Some(opencode) = scan.sources.iter().find(|s| s.source == ImportSource::Opencode)
        && let Some(cfg) = &opencode.config
    {
        let disclosure = if scan.target_config_exists {
            format!(
                "Copies {} verbatim into MarkovStudio's engine config (backing up your existing file first). Security notice: any inline API keys or tokens stored inside this file are copied as-is.",
                cfg.path
            )
        } else {
            format!(
                "Copies {} verbatim into MarkovStudio's engine config. Security notice: any inline API keys or tokens stored inside this file are copied as-is.",
                cfg.path
            )
        };
        content = content.child(
            col()
                .w_full()
                .gap(6.0)
                .child(text("OpenCode configuration").font(SECTION_TITLE).color(p.text))
                .child(checkbox_row::<H>(
                    p,
                    "markov-import-config".to_owned(),
                    import_config,
                    format!("Import OpenCode config (.{})", cfg.format),
                    Some(disclosure),
                    |s: &mut H, tx: &mut Tx| crate::toggle_config(s, tx),
                )),
        );
    }

    let total_projects: usize = scan.sources.iter().map(|s| s.projects.len()).sum();
    if total_projects > 0 {
        let all_selected = selected.len() >= total_projects;
        let toggle_label = if all_selected { "Clear all" } else { "Select all" };
        let header = row()
            .w_full()
            .center_y()
            .child(text("Detected projects").font(SECTION_TITLE).color(p.text))
            .child(spacer())
            .child(
                button(toggle_label, ButtonVariant::Ghost)
                    .on_press(move |s: &mut H, tx: &mut Tx| {
                        crate::select_all_projects(s, !all_selected, tx);
                    })
                    .build(&kit(p))
                    .key("markov-import-select-all"),
            );
        content = content.child(header);
    }

    for src in &scan.sources {
        let mut group = col()
            .w_full()
            .gap(4.0)
            .child(text(src.label).font(SECTION_TITLE).color(p.muted));
        if src.projects.is_empty() {
            let note = src
                .note
                .as_deref()
                .unwrap_or("No existing project directories were found.");
            group = group.child(text(note).font(SMALL).color(p.faint).wrap());
        } else {
            for (idx, proj) in src.projects.iter().enumerate() {
                let checked = selected.contains(&proj.key);
                let sub = match proj.sessions {
                    Some(n) if n > 0 => format!("{} ({n} sessions)", proj.directory),
                    _ => proj.directory.clone(),
                };
                let click_key = proj.key.clone();
                group = group.child(checkbox_row::<H>(
                    p,
                    format!("markov-import-proj-{}-{idx}", src.source.as_str()),
                    checked,
                    proj.name.clone(),
                    Some(sub),
                    move |s: &mut H, tx: &mut Tx| crate::toggle_project(s, &click_key, tx),
                ));
            }
        }
        content = content.child(group);
    }

    if let Some(err) = error {
        content = content.child(text(err.to_owned()).font(SMALL).color(p.danger).wrap());
    }

    content
}

pub(crate) fn dialog<H: MarkovImportHost + 'static>(s: &H, p: &Pal, cx: &Cx<H>) -> Vec<El> {
    let st = s.markov_import();
    if !st.dialog_open {
        return Vec::new();
    }

    let (body, primary_btn, cancel_label) = match &st.phase {
        Phase::Idle | Phase::Scanning => (
            text("Scanning OpenCode, Claude Code, and Antigravity project folders…")
                .font(BODY)
                .color(p.muted)
                .wrap(),
            None,
            "Cancel",
        ),
        Phase::Ready { scan, import_config, selected, error } => {
            let count = selected.len() + usize::from(*import_config);
            let label = if count > 0 {
                format!("Import ({count})")
            } else {
                "Import".to_owned()
            };
            let submit_btn = button(label, ButtonVariant::Contrast)
                .on_press(|s: &mut H, tx: &mut Tx| crate::submit(s, tx))
                .build(&kit(p))
                .key("markov-import-submit");
            (
                ready_body::<H>(p, scan, *import_config, selected, error.as_deref()),
                Some(submit_btn),
                "Cancel",
            )
        }
        Phase::Applying { .. } => (
            text("Registering selected projects with local engine and applying configuration…")
                .font(BODY)
                .color(p.muted)
                .wrap(),
            None,
            "Close",
        ),
        Phase::Done { result } => {
            let mut summary = col().w_full().gap(8.0).child(
                text(format!("Imported {} project(s).", result.projects.len()))
                    .font(BODY)
                    .color(p.text),
            );
            if !result.failed_projects.is_empty() {
                summary = summary.child(
                    text(format!(
                        "{} project(s) failed to register with the local engine:",
                        result.failed_projects.len()
                    ))
                    .font(SMALL)
                    .color(p.danger)
                    .wrap(),
                );
                for fail in result.failed_projects.iter().take(6) {
                    summary = summary.child(
                        text(format!("• {}: {}", fail.directory, fail.error))
                            .font(SMALL)
                            .color(p.danger)
                            .wrap(),
                    );
                }
            }
            if let Some(cfg) = &result.config {
                let msg = match &cfg.backup {
                    Some(bak) => format!(
                        "Copied OpenCode config to {} (previous config backed up to {bak}).",
                        cfg.path
                    ),
                    None => format!("Copied OpenCode config to {}.", cfg.path),
                };
                summary = summary.child(text(msg).font(SMALL).color(p.muted).wrap());
            }
            if let Some(reload_err) = &result.reload_error {
                summary = summary.child(
                    text(format!("Local engine reload note: {reload_err}"))
                        .font(SMALL)
                        .color(p.danger)
                        .wrap(),
                );
            }
            summary = summary.child(
                text(format!("Recorded in {}", result.ledger))
                    .font(SMALL)
                    .color(p.faint)
                    .wrap(),
            );
            (summary, None, "Done")
        }
    };

    let cancel_btn = button(cancel_label, ButtonVariant::Ghost)
        .on_press(|s: &mut H, tx: &mut Tx| crate::close(s, tx))
        .build(&kit(p))
        .key("markov-import-cancel")
        .autofocus();

    let mut footer = row()
        .w_full()
        .padding(16.0)
        .gap(8.0)
        .child(spacer())
        .child(cancel_btn);
    if let Some(btn) = primary_btn {
        footer = footer.child(btn);
    }

    let inner = col()
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .clip_rounded(12.0)
        .child(
            col()
                .w_full()
                .padding(16.0)
                .gap(4.0)
                .child(text("Import from another agent").font(DIALOG_TITLE).color(p.text)),
        )
        .child(
            col()
                .w_full()
                .grow(1.0)
                .shrink()
                .min_h(0.0)
                .px(16.0)
                .pb(8.0)
                .scroll(rune::ScrollSpec { stick_bottom: false })
                .child(body),
        )
        .child(footer);

    let card = widgets::overlay(p, col())
        .key("markov-import-dialog")
        .role("dialog")
        .label("Import from another agent")
        .radius(12.0)
        .fill(p.layer1)
        .child(inner)
        .modal_tx(true, |s: &mut H, tx: &mut Tx| crate::close(s, tx));

    sized_modal(
        "markov-import-modal",
        p,
        DialogSize::Large,
        Fit::Content,
        dialog_window(cx, s.zoom()),
        card,
    )
}
