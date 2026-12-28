//! Shared origin-bound authorization, off-origin navigation externalization, and document-bound
//! bridge validation policy for MarkovStudio isolated embeds (`browser-pane`, `desktop`, and
//! `opencode-browser-engine`).
//!
//! Host-owned security invariants:
//! - Per-view authorization headers are strictly fixed to `Authorization: Bearer <token>` on
//!   the configured origin's `/v1/` path prefix (never caller-configurable to arbitrary headers
//!   or broader prefixes).
//! - Off-origin top-level navigations and redirects fail closed; user-initiated off-origin clicks
//!   may externalize to the system browser strictly when `externalize_off_origin` is set.
//! - Inbound `Embeds.Message` payloads must match the committed top-level document origin AND
//!   CEF's actual committed `TabSnapshot.document` generation counter.

#![forbid(unsafe_code)]

use std::fmt;

use serde_json::{Map, Value};

use crate::destination_origin;

/// Host-fixed path prefix for MarkovStudio API authorization headers.
pub const MARKOV_AUTH_PATH_PREFIX: &str = "/v1/";
/// Host-fixed HTTP header name for MarkovStudio API authorization headers.
pub const MARKOV_AUTH_HEADER_NAME: &str = "Authorization";

/// Per-view origin-scoped HTTP authorization rule applied strictly inside CEF
/// `CefResourceRequestHandler::on_before_resource_load` when both origin and `/v1/` prefix match.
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

fn normalize_bearer_value(raw: &str) -> Option<String> {
    let trimmed = raw.trim();
    let token = trimmed.strip_prefix("Bearer ").unwrap_or(trimmed).trim();
    if token.is_empty()
        || token.len() > 3800
        || token.bytes().any(|b| b <= 0x20 || b == 0x7f)
    {
        return None;
    }
    Some(format!("Bearer {token}"))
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
    /// Builds a host-owned MarkovStudio `/v1/` Bearer authorization rule for `origin`.
    pub fn markov_v1(origin: &str, bearer_or_token: &str) -> Option<Self> {
        let norm_origin = destination_origin(origin)?;
        let header_value = normalize_bearer_value(bearer_or_token)?;
        Some(Self {
            origin: norm_origin,
            path_prefix: MARKOV_AUTH_PATH_PREFIX.to_owned(),
            header_name: MARKOV_AUTH_HEADER_NAME.to_owned(),
            header_value,
        })
    }

    /// Validates and canonicalizes an authorization rule against `allowed_origin`.
    ///
    /// Enforces the host-fixed `Authorization` + `/v1/` Bearer policy regardless of wire input.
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
        if path_prefix.trim() != MARKOV_AUTH_PATH_PREFIX {
            return None;
        }
        if !header_name.trim().eq_ignore_ascii_case(MARKOV_AUTH_HEADER_NAME) {
            return None;
        }
        let header_value = normalize_bearer_value(header_value)?;
        Some(Self {
            origin: norm_origin,
            path_prefix: MARKOV_AUTH_PATH_PREFIX.to_owned(),
            header_name: MARKOV_AUTH_HEADER_NAME.to_owned(),
            header_value,
        })
    }

    /// Returns true strictly when `url` matches both `self.origin` and `/v1/`.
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
        path.starts_with(MARKOV_AUTH_PATH_PREFIX)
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

    /// Returns `("Authorization", "Bearer ...")` strictly when `url` matches origin + `/v1/`.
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

/// Validates a document-bound `Embeds.Message` payload against the embed's allowed origin,
/// host-recorded committed origin, page-reported origin, and CEF's committed `TabSnapshot.document`
/// generation counter.
pub fn validate_bridge_message(
    allowed_origin: &str,
    committed_origin: Option<&str>,
    reported_origin: Option<&str>,
    expected_document: u64,
    current_document: u64,
) -> bool {
    if expected_document == 0 || expected_document != current_document {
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
