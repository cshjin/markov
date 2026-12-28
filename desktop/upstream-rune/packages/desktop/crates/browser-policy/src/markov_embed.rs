//! Shared origin-bound authorization, off-origin navigation externalization, and document-bound
//! bridge validation policy for MarkovStudio isolated embeds (`browser-pane`, `desktop`, and
//! `opencode-browser-engine`).

#![forbid(unsafe_code)]

use std::fmt;

use serde_json::{Map, Value};

use crate::destination_origin;

/// Per-view origin-scoped HTTP authorization header injected strictly inside CEF
/// `CefResourceRequestHandler::on_before_resource_load` when both origin and path prefix match.
#[derive(Clone, PartialEq, Eq)]
pub struct EmbedAuthRule {
    pub origin: String,
    pub path_prefix: String,
    pub header_name: String,
    pub header_value: String,
}

impl fmt::Debug for EmbedAuthRule {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("EmbedAuthRule")
            .field("origin", &self.origin)
            .field("path_prefix", &self.path_prefix)
            .field("header_name", &self.header_name)
            .field("header_value", &"[REDACTED]")
            .finish()
    }
}

/// Host-enforced origin, external-link, and optional `/v1/` authorization policy for an embed tab.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct EmbedScope {
    pub allowed_origin: String,
    pub externalize_off_origin: bool,
    pub origin_auth: Option<EmbedAuthRule>,
}

fn valid_header_name(name: &str) -> bool {
    !name.is_empty()
        && name.len() <= 128
        && name.bytes().all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_'))
}

fn valid_header_value(value: &str) -> bool {
    !value.is_empty()
        && value.len() <= 4096
        && !value.bytes().any(|b| b == b'\r' || b == b'\n' || b == 0)
}

fn valid_path_prefix(prefix: &str) -> bool {
    prefix.starts_with('/')
        && !prefix.starts_with("//")
        && !prefix.contains("..")
        && !prefix.contains('\\')
        && !prefix.chars().any(char::is_control)
}

fn url_pathname(url: &str) -> Option<&str> {
    let trimmed = url.trim();
    let rest = trimmed
        .strip_prefix("https://")
        .or_else(|| trimmed.strip_prefix("http://"))
        .or_else(|| {
            let (scheme, after) = trimmed.split_once("://")?;
            (scheme.eq_ignore_ascii_case("http") || scheme.eq_ignore_ascii_case("https"))
                .then_some(after)
        })?;
    let after_authority = match rest.find(['/', '?', '#']) {
        Some(idx) => &rest[idx..],
        None => "/",
    };
    let path = after_authority.split(['?', '#']).next().unwrap_or("/");
    Some(if path.is_empty() { "/" } else { path })
}

impl EmbedAuthRule {
    /// Validates and canonicalizes an authorization rule against `allowed_origin`.
    pub fn normalized(
        origin: &str,
        path_prefix: &str,
        header_name: &str,
        header_value: &str,
        allowed_origin: &str,
    ) -> Option<Self> {
        let norm_origin = destination_origin(origin)?;
        if norm_origin != allowed_origin {
            return None;
        }
        let prefix = path_prefix.trim();
        let name = header_name.trim();
        let value = header_value.trim();
        if !valid_path_prefix(prefix) || !valid_header_name(name) || !valid_header_value(value) {
            return None;
        }
        Some(Self {
            origin: norm_origin,
            path_prefix: prefix.to_owned(),
            header_name: name.to_owned(),
            header_value: value.to_owned(),
        })
    }

    /// Returns true strictly when `url` matches both `self.origin` and `self.path_prefix`.
    pub fn matches_url(&self, url: &str) -> bool {
        let Some(origin) = destination_origin(url) else {
            return false;
        };
        if origin != self.origin {
            return false;
        }
        let Some(path) = url_pathname(url) else {
            return false;
        };
        if self.path_prefix.ends_with('/') {
            path.starts_with(&self.path_prefix)
        } else {
            path == self.path_prefix
                || path
                    .strip_prefix(&self.path_prefix)
                    .is_some_and(|rest| rest.starts_with('/'))
        }
    }

    pub fn to_value(&self) -> Value {
        let mut map = Map::with_capacity(4);
        map.insert("origin".into(), Value::String(self.origin.clone()));
        map.insert("path_prefix".into(), Value::String(self.path_prefix.clone()));
        map.insert("header_name".into(), Value::String(self.header_name.clone()));
        map.insert("header_value".into(), Value::String(self.header_value.clone()));
        Value::Object(map)
    }

    pub fn from_value(value: &Value, allowed_origin: &str) -> Option<Self> {
        let obj = value.as_object()?;
        Self::normalized(
            obj.get("origin")?.as_str()?,
            obj.get("path_prefix")?.as_str()?,
            obj.get("header_name")?.as_str()?,
            obj.get("header_value")?.as_str()?,
            allowed_origin,
        )
    }
}

impl EmbedScope {
    /// Builds a validated `EmbedScope` for a credential-free `http(s)` origin.
    pub fn normalized(
        allowed_origin: &str,
        externalize_off_origin: bool,
        origin_auth: Option<EmbedAuthRule>,
    ) -> Option<Self> {
        let norm_origin = destination_origin(allowed_origin)?;
        let auth = match origin_auth {
            Some(rule) => Some(EmbedAuthRule::normalized(
                &rule.origin,
                &rule.path_prefix,
                &rule.header_name,
                &rule.header_value,
                &norm_origin,
            )?),
            None => None,
        };
        Some(Self {
            allowed_origin: norm_origin,
            externalize_off_origin,
            origin_auth: auth,
        })
    }

    /// Whether a main-frame navigation to `url` stays inside this embed (or must be cancelled).
    pub fn allows_navigation(&self, url: &str) -> bool {
        let trimmed = url.trim();
        if trimmed.eq_ignore_ascii_case("about:blank") {
            return true;
        }
        destination_origin(trimmed).is_some_and(|origin| origin == self.allowed_origin)
    }

    /// Returns `(header_name, header_value)` strictly when `url` matches the configured auth rule.
    pub fn auth_header_for_url(&self, url: &str) -> Option<(&str, &str)> {
        let rule = self.origin_auth.as_ref()?;
        rule.matches_url(url)
            .then_some((rule.header_name.as_str(), rule.header_value.as_str()))
    }

    /// Returns a copy stripped of any secret header value (safe for diagnostics or snapshots).
    pub fn redacted(&self) -> Self {
        Self {
            allowed_origin: self.allowed_origin.clone(),
            externalize_off_origin: self.externalize_off_origin,
            origin_auth: None,
        }
    }

    pub fn to_value(&self) -> Value {
        let mut map = Map::with_capacity(3);
        map.insert("allowed_origin".into(), Value::String(self.allowed_origin.clone()));
        map.insert("externalize_off_origin".into(), Value::Bool(self.externalize_off_origin));
        if let Some(auth) = &self.origin_auth {
            map.insert("origin_auth".into(), auth.to_value());
        }
        Value::Object(map)
    }

    pub fn from_value(value: &Value) -> Option<Self> {
        let obj = value.as_object()?;
        let allowed = destination_origin(obj.get("allowed_origin")?.as_str()?)?;
        let externalize = obj
            .get("externalize_off_origin")
            .and_then(Value::as_bool)
            .unwrap_or(true);
        let auth = match obj.get("origin_auth") {
            None | Some(Value::Null) => None,
            Some(v) => Some(EmbedAuthRule::from_value(v, &allowed)?),
        };
        Some(Self {
            allowed_origin: allowed,
            externalize_off_origin: externalize,
            origin_auth: auth,
        })
    }
}

/// Validates a document-bound `Embeds.Message` batch against the expected allowed origin,
/// the host's committed top-level origin, and the navigation generation counter.
pub fn validate_bridge_message(
    allowed_origin: &str,
    committed_origin: Option<&str>,
    reported_origin: Option<&str>,
    expected_nav_gen: u64,
    current_nav_gen: u64,
) -> bool {
    if expected_nav_gen == 0 || expected_nav_gen != current_nav_gen {
        return false;
    }
    let Some(expected) = destination_origin(allowed_origin) else {
        return false;
    };
    let Some(committed) = committed_origin.and_then(destination_origin) else {
        return false;
    };
    let Some(reported) = reported_origin.and_then(destination_origin) else {
        return false;
    };
    committed == expected && reported == expected
}
