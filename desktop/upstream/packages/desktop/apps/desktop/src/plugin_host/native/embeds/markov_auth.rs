//! Bundled `"markovstudio"`-only app-half embed authorization registry & scope resolution.
//!
//! Security boundary (ADR 0006 & ADR 0012):
//! - Bearer tokens are registered strictly from the process-wide **app half** (`app.js`) via
//!   `App.RegisterMarkovEmbedAuth(origin, bearerToken)` -> opaque `originAuthRef` handle.
//! - The window half (`init.js`) NEVER handles or passes raw bearer tokens; `Embeds.CreateAsync`
//!   rejects any direct `originAuth` payload and accepts only `{ allowedOrigin?, originAuthRef? }`.
//! - Clearing a handle (`App.ClearMarkovEmbedAuth(handle)`) or disposing/reloading `"markovstudio"`
//!   immediately invalidates the handle and revokes any open embed tabs bound to it.

#![forbid(unsafe_code)]

use std::collections::HashMap;
use std::hash::{BuildHasher, RandomState};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Mutex, OnceLock};

use browser_policy::{EmbedAuthRule, EmbedScope};
use opencode_plugin_runtime::js::{Data, HostCtx, JsError, JsResult, Key, Val};

use crate::plugin_host::vm::Vmx;

const MARKOV_PLUGIN_ID: &str = "markovstudio";
const MAX_AUTH_HANDLES: usize = 64;

static AUTH_REGISTRY: OnceLock<Mutex<HashMap<String, EmbedAuthRule>>> = OnceLock::new();
static NEXT_HANDLE_SEQ: AtomicU64 = AtomicU64::new(1);
static REVOCATION_EPOCH: AtomicU64 = AtomicU64::new(1);

fn registry() -> &'static Mutex<HashMap<String, EmbedAuthRule>> {
    AUTH_REGISTRY.get_or_init(|| Mutex::new(HashMap::new()))
}

/// Monotonic revocation counter bumped whenever any auth handle is cleared or all handles are wiped.
pub fn revocation_epoch() -> u64 {
    REVOCATION_EPOCH.load(Ordering::Acquire)
}

/// Registers a host-fixed `/v1/` `Authorization: Bearer ...` rule from bundled `"markovstudio"`'s
/// app half and returns an opaque handle (`originAuthRef`) safe to pass to window halves.
pub fn register_auth(origin: &str, bearer_token: &str) -> Result<String, String> {
    let rule = EmbedAuthRule::markov_v1(origin, bearer_token)
        .ok_or_else(|| "invalid Markov embed auth origin or bearer token".to_owned())?;
    let seq = NEXT_HANDLE_SEQ.fetch_add(1, Ordering::Relaxed);
    let nonce = RandomState::new().hash_one((std::process::id(), seq));
    let handle = format!("mka-{nonce:016x}-{seq}");
    let mut map = registry()
        .lock()
        .map_err(|_| "Markov embed auth registry unavailable".to_owned())?;
    if map.len() >= MAX_AUTH_HANDLES {
        return Err("Markov embed auth handle limit reached".to_owned());
    }
    map.insert(handle.clone(), rule);
    Ok(handle)
}

/// Revokes a previously registered opaque handle and bumps the revocation epoch so open tabs
/// bound to that handle close immediately on the next poll.
pub fn clear_auth(handle: &str) -> bool {
    let removed = registry()
        .lock()
        .ok()
        .and_then(|mut map| map.remove(handle))
        .is_some();
    if removed {
        REVOCATION_EPOCH.fetch_add(1, Ordering::AcqRel);
    }
    removed
}

/// Wipes every registered Markov embed auth handle (called when `"markovstudio"` app half
/// disposes or reloads) and triggers immediate teardown of open authenticated embed tabs.
pub fn clear_all_auth() {
    let had_any = registry()
        .lock()
        .ok()
        .is_some_and(|mut map| {
            let any = !map.is_empty();
            map.clear();
            any
        });
    if had_any {
        REVOCATION_EPOCH.fetch_add(1, Ordering::AcqRel);
    }
}

/// Whether opaque handle `handle` is still registered and valid.
pub fn is_handle_live(handle: &str) -> bool {
    registry()
        .lock()
        .ok()
        .is_some_and(|map| map.contains_key(handle))
}

fn lookup_auth(handle: &str) -> Option<EmbedAuthRule> {
    registry().lock().ok().and_then(|map| map.get(handle).cloned())
}

/// Extracts and validates an optional [`EmbedScope`] + opaque `auth_handle` from
/// `Embeds.CreateAsync` options.
///
/// Strictly restricted to the genuinely bundled `"markovstudio"` plugin (`Tier::Bundled`):
/// - Rejects any direct `originAuth` field unconditionally (tokens must stay in app half).
/// - Rejects `originAuthRef` / `allowedOrigin` from any plugin other than bundled `"markovstudio"`.
/// - For bundled `"markovstudio"`, any HTTP(S) embed automatically receives an `EmbedScope`
///   bound to its initial origin with `externalize_off_origin = true`, plus optional `/v1/`
///   authorization resolved strictly from `originAuthRef`.
pub(super) fn extract_embed_scope(
    ctx: &mut HostCtx<'_>,
    vmx: &Vmx,
    raw_opts: Val,
    initial_url: Option<&str>,
) -> JsResult<(Option<EmbedScope>, Option<String>)> {
    const KEY_ORIGIN_AUTH: Key = Key::new("originAuth");
    const KEY_ORIGIN_AUTH_REF: Key = Key::new("originAuthRef");
    const KEY_ALLOWED_ORIGIN: Key = Key::new("allowedOrigin");

    let is_markov_builtin = vmx.half.is_builtin(MARKOV_PLUGIN_ID);
    let (raw_auth, raw_auth_ref, raw_allowed) = if ctx.is_object(raw_opts) {
        (
            ctx.obj_get(raw_opts, KEY_ORIGIN_AUTH).filter(|v| !v.is_nullish()),
            ctx.obj_get(raw_opts, KEY_ORIGIN_AUTH_REF).filter(|v| !v.is_nullish()),
            ctx.obj_get(raw_opts, KEY_ALLOWED_ORIGIN).filter(|v| !v.is_nullish()),
        )
    } else {
        (None, None, None)
    };

    if raw_auth.is_some() {
        return Err(JsError::runtime(
            "Embeds.CreateAsync: direct originAuth is forbidden; register tokens in app half via App.RegisterMarkovEmbedAuth and pass originAuthRef",
        ));
    }

    if !is_markov_builtin {
        if raw_auth_ref.is_some() || raw_allowed.is_some() {
            return Err(JsError::runtime(
                "Embeds.CreateAsync: originAuthRef/allowedOrigin is restricted to bundled markovstudio",
            ));
        }
        return Ok((None, None));
    }

    let allowed_origin = if let Some(val) = raw_allowed {
        match Data::from_val(ctx, val) {
            Data::String(s) => browser_policy::destination_origin(&s).ok_or_else(|| {
                JsError::runtime("Embeds.CreateAsync: invalid allowedOrigin")
            })?,
            _ => {
                return Err(JsError::runtime(
                    "Embeds.CreateAsync: allowedOrigin must be a string",
                ));
            }
        }
    } else if let Some(url) = initial_url
        && let Some(origin) = browser_policy::destination_origin(url)
    {
        origin
    } else {
        if raw_auth_ref.is_some() {
            return Err(JsError::runtime(
                "Embeds.CreateAsync: originAuthRef requires an http(s) url or allowedOrigin",
            ));
        }
        return Ok((None, None));
    };

    let (auth, auth_handle) = if let Some(val) = raw_auth_ref {
        let Data::String(handle) = Data::from_val(ctx, val) else {
            return Err(JsError::runtime(
                "Embeds.CreateAsync: originAuthRef must be a string",
            ));
        };
        let rule = lookup_auth(&handle).ok_or_else(|| {
            JsError::runtime("Embeds.CreateAsync: unknown or revoked originAuthRef handle")
        })?;
        let validated = EmbedAuthRule::normalized(
            &rule.origin,
            &rule.path_prefix,
            &rule.header_name,
            &rule.header_value,
            &allowed_origin,
        )
        .ok_or_else(|| {
            JsError::runtime("Embeds.CreateAsync: originAuthRef does not match embed origin")
        })?;
        (Some(validated), Some(handle))
    } else {
        (None, None)
    };

    let scope = EmbedScope::normalized(&allowed_origin, true, auth).ok_or_else(|| {
        JsError::runtime("Embeds.CreateAsync: failed to normalize Markov embed scope")
    })?;
    Ok((Some(scope), auth_handle))
}

/// Validates an inbound `Embeds.Message` against the embed entry's live CEF committed document,
/// live URL origin, stored committed origin, page-reported origin, and live auth handle.
pub(super) fn validate_entry_message(
    entry: &super::machine::EmbedEntry,
    live_url: &str,
    live_doc: u64,
    msg_doc: u64,
    reported_origin: Option<&str>,
) -> bool {
    if !entry.synced_ready
        || live_doc == 0
        || entry.committed_document != live_doc
        || msg_doc != live_doc
        || !entry.auth_handle.as_deref().is_none_or(is_handle_live)
    {
        return false;
    }
    if let Some(scope) = &entry.embed_scope {
        let live_origin = browser_policy::destination_origin(live_url);
        return browser_policy::validate_bridge_message(
            &scope.allowed_origin,
            entry.committed_origin.as_deref(),
            reported_origin,
            msg_doc,
            live_doc,
        ) && live_origin.as_deref() == Some(scope.allowed_origin.as_str());
    }
    true
}
