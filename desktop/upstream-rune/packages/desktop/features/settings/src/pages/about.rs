//! Settings › About for MarkovStudio: version (click to copy), local-first description,
//! resolved `MARKOV_HOME` data folder, documentation & source links, OpenCode engine version,
//! MIT attribution, and Third-Party Notices dialog.

pub mod notices;
#[cfg(target_arch = "wasm32")]
pub mod split_bridge;

use opencode_i18n::t;
use opencode_ui::focus::FocusExt;
use opencode_ui::palette::Pal;
use rune::{Cursor, El, Link, LinkPaint, TextStyle, Tx, col, el, row, text};

pub use self::notices::NoticesState;
#[cfg(not(target_arch = "wasm32"))]
pub use self::notices::{close as close_notices, dialog as notices_dialog};
use crate::host::SettingsHost;

/// Closes the Third-party notices dialog if open (delegates through `split_bridge` on `wasm32`).
#[cfg(target_arch = "wasm32")]
pub fn close_notices(host: &mut dyn SettingsHost) {
    split_bridge::close_notices(host);
}

/// The Third-party notices modal dialog, while open (delegates through `split_bridge` on `wasm32`).
#[cfg(target_arch = "wasm32")]
pub fn notices_dialog<H: SettingsHost + 'static>(s: &H, p: &Pal, cx: &rune::Cx<H>) -> Vec<El> {
    split_bridge::notices_dialog(s, p, cx)
}

const BODY: TextStyle = TextStyle::new(13.0, 440.0).lh(20.0).tracking(-0.04);
const TITLE: TextStyle = TextStyle::new(20.0, 560.0).lh(28.0).tracking(-0.2);

const DOCS_URL: &str = "https://cshjin.github.io/markov/opencode-desktop/";
const SOURCE_URL: &str = "https://github.com/cshjin/markov";
const ENGINE_URL: &str = "https://github.com/anomalyco/opencode";

/// Retained for host DTO compatibility (`features/settings/src/host/dto.rs`).
pub const FALLBACK_OTHERS: u32 = 935;
/// Retained for host contributor-count compatibility.
pub const WRITERS_COUNT: u32 = 16;

/// Minimal wordmark state stub retained for `SettingsPages::wordmark` compatibility.
#[derive(Clone, Default)]
pub struct Wordmark {
    pub letters: [u8; 8],
}

impl Wordmark {
    pub fn activate(&mut self, _active: bool, _now: f64) {}

    pub fn letters_string(&self) -> String {
        "markov".to_owned()
    }
}

struct CopyText {
    description: &'static str,
    local: &'static str,
    data_prefix: &'static str,
    data_suffix: &'static str,
    docs: &'static str,
    source: &'static str,
    engine: &'static str,
    attribution: &'static str,
    copyright: &'static str,
}

const COPY_EN: CopyText = CopyText {
    description: "MarkovStudio is a local-first workbench where people and their agents share versioned research.",
    local: "Local keeps your personal research and private sessions on this computer. A server adds a team.",
    data_prefix: "Settings, history and engine data stay in ",
    data_suffix: ".",
    docs: "Documentation",
    source: "Source and issues",
    engine: "Built on the OpenCode engine",
    attribution: "MarkovStudio includes OpenCode by Anomaly Innovations under the MIT License. OpenCode is a trademark of Anomaly Innovations, Inc. MarkovStudio is an independent distribution and is not affiliated with or endorsed by Anomaly.",
    copyright: "© 2026 Markov contributors",
};

const COPY_ZH: CopyText = CopyText {
    description: "MarkovStudio 是本地优先的研究工作台，人与各自的 Agent 在这里共享有版本的研究成果。",
    local: "Local 把个人研究和私有会话保存在这台电脑上；连接服务器即可与团队协作。",
    data_prefix: "设置、历史和引擎数据保存在 ",
    data_suffix: "。",
    docs: "使用文档",
    source: "源代码与问题反馈",
    engine: "基于 OpenCode 引擎",
    attribution: "MarkovStudio 依据 MIT 许可证包含 Anomaly Innovations 的 OpenCode。OpenCode 是 Anomaly Innovations, Inc. 的商标。MarkovStudio 是独立发行版，与 Anomaly 无隶属或背书关系。",
    copyright: "© 2026 Markov 贡献者",
};

fn resolved_markov_home() -> String {
    #[cfg(not(target_arch = "wasm32"))]
    {
        if let Some(raw) = std::env::var_os("MARKOV_HOME") {
            let s = raw.to_string_lossy();
            let trimmed = s.trim();
            if !trimmed.is_empty() {
                let path = std::path::PathBuf::from(trimmed);
                let resolved = if path.is_absolute() {
                    path
                } else {
                    std::env::current_dir()
                        .ok()
                        .map(|cwd| cwd.join(&path))
                        .unwrap_or(path)
                };
                return resolved.to_string_lossy().into_owned();
            }
        }
        if let Some(home) = rune::dirs::home_from(|k| std::env::var_os(k)) {
            return home.join(".markov").to_string_lossy().into_owned();
        }
    }
    "~/.markov".to_owned()
}

fn copy_version(host: &mut dyn SettingsHost, value: &str, tx: &mut Tx) {
    tx.copy(value.to_owned());
    host.mark_copied("settings-about-version", tx);
}

fn open_notices(host: &mut dyn SettingsHost, tx: &mut Tx) {
    notices::open(host, tx);
}

pub fn view<H: SettingsHost + 'static>(s: &H, p: &Pal) -> El {
    #[cfg(target_arch = "wasm32")]
    {
        split_bridge::view(s, p)
    }
    #[cfg(not(target_arch = "wasm32"))]
    {
        view_impl(s, p)
    }
}

fn view_impl<H: SettingsHost + 'static>(s: &H, p: &Pal) -> El {
    let is_zh = opencode_i18n::locale().id().starts_with("zh");
    let copy = if is_zh { &COPY_ZH } else { &COPY_EN };
    let info = s.about_info();
    let engine_version = option_env!("OPENCODE_ENGINE_VERSION")
        .filter(|v| !v.is_empty())
        .map(str::to_owned)
        .unwrap_or_else(|| {
            if info.version.is_empty() {
                crate::build_version().to_owned()
            } else {
                info.version.clone()
            }
        });
    let studio_version = option_env!("MARKOV_STUDIO_VERSION")
        .filter(|v| !v.is_empty())
        .map(str::to_owned)
        .unwrap_or_else(|| engine_version.clone());
    let version_label = format!("MarkovStudio {studio_version}");
    let copied = s.is_copied("settings-about-version");
    let copy_val = version_label.clone();

    let version_button = row()
        .key("settings-about-version")
        .role("button")
        .label(if copied {
            t!("common.copied").to_owned()
        } else {
            format!("{version_label}, {}", t!("ui.message.copy"))
        })
        .help(if copied { t!("common.copied") } else { t!("ui.message.copy") })
        .help_above()
        .help_open(copied)
        .h(24.0)
        .px(6.0)
        .radius(4.0)
        .center_y()
        .cursor(Cursor::Pointer)
        .hover_group_focus()
        .hover(p.layer2)
        .focus_default(p)
        .on_press(move |s: &mut H, tx: &mut Tx| copy_version(s, &copy_val, tx))
        .child(text(version_label).font(BODY).color(p.muted).group_color(p.text));

    let link_hover = LinkPaint::new().color(p.text).underline(p.text);
    let links_str = format!("{} · {}", copy.docs, copy.source);
    let source_start = copy.docs.len() + " · ".len();
    let links_el = text(links_str.clone())
        .key("settings-about-links")
        .font(BODY)
        .color(p.accent)
        .link(Link::new(0..copy.docs.len(), DOCS_URL).role("link").label(copy.docs).hover(link_hover))
        .link(
            Link::new(source_start..links_str.len(), SOURCE_URL)
                .role("link")
                .label(copy.source)
                .hover(link_hover),
        )
        .on_link(|s: &mut H, url: &str, tx: &mut Tx| crate::open_external(s, url, tx));

    let engine_text = format!("{} {engine_version}", copy.engine);
    let engine_el = text(engine_text.clone())
        .key("settings-about-engine")
        .font(BODY)
        .color(p.muted)
        .link(
            Link::new(0..engine_text.len(), ENGINE_URL)
                .role("link")
                .label(engine_text)
                .hover(link_hover),
        )
        .on_link(|s: &mut H, url: &str, tx: &mut Tx| crate::open_external(s, url, tx));

    let notices_words = t!("settings.about.notices.title");
    let notices_btn = row()
        .key(notices::TRIGGER_KEY)
        .role("button")
        .label_static(notices_words)
        .cursor(Cursor::Pointer)
        .focus_default(p)
        .hover_group_focus()
        .radius(4.0)
        .on_press(|s: &mut H, tx: &mut Tx| open_notices(s, tx))
        .child(text(notices_words).font(BODY).color(p.muted).group_color(p.text));

    let data_home = format!("{}{}{}", copy.data_prefix, resolved_markov_home(), copy.data_suffix);
    let line = |key: &str, words: String, faint: bool| {
        text(words)
            .key(key.to_owned())
            .font(BODY)
            .color(if faint { p.faint } else { p.muted })
            .wrap()
            .align(rune::Align::Center)
    };

    let heading = el()
        .key("settings-about-heading")
        .absolute(0.0, 0.0)
        .w(1.0)
        .h(1.0)
        .clip_soft(0.0)
        .role("heading")
        .level(1)
        .label_static(t!("settings.tab.about"))
        .child(text(t!("settings.tab.about")).color(rune::Color::TRANSPARENT).nowrap());

    let content = col()
        .key("settings-about-content")
        .child(heading)
        .w_full()
        .max_w(560.0)
        .min_h(420.0)
        .pt(72.0)
        .pb(72.0)
        .gap(20.0)
        .items_center()
        .child(text("MarkovStudio").key("settings-about-wordmark").font(TITLE).color(p.text))
        .child(
            col()
                .key("settings-about-intro")
                .w_full()
                .items_center()
                .gap(12.0)
                .child(version_button)
                .child(line("description", copy.description.to_owned(), false))
                .child(line("local", copy.local.to_owned(), false))
                .child(line("data-home", data_home, false)),
        )
        .child(
            col()
                .key("settings-about-details")
                .w_full()
                .items_center()
                .gap(14.0)
                .child(links_el)
                .child(engine_el)
                .child(line("attribution", copy.attribution.to_owned(), true))
                .child(notices_btn),
        )
        .child(line("copyright", copy.copyright.to_owned(), true));

    col().key("settings-about").w_full().px(24.0).items_center().child(content)
}

pub fn poll(s: &mut dyn SettingsHost, now: f64, tx: &mut Tx) -> bool {
    #[cfg(target_arch = "wasm32")]
    {
        split_bridge::poll(s, now, tx)
    }
    #[cfg(not(target_arch = "wasm32"))]
    {
        poll_impl(s, now, tx)
    }
}

fn poll_impl(_s: &mut dyn SettingsHost, _now: f64, _tx: &mut Tx) -> bool {
    #[cfg(target_arch = "wasm32")]
    {
        notices::poll(_s)
    }
    #[cfg(not(target_arch = "wasm32"))]
    {
        false
    }
}

#[cfg(target_arch = "wasm32")]
pub(super) fn request_brush_on_open(waker: Option<rune::Waker>) {
    split_bridge::request_brush_on_open(waker);
}

#[cfg(target_arch = "wasm32")]
fn request_brush_on_open_impl(_waker: Option<rune::Waker>) {}
