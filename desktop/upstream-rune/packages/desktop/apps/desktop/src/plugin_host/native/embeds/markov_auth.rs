//! Bundled `"markovstudio"`-only origin-scoped embed authorization & scope resolution.
//!
//! Supports both direct `originAuth` options on `Embeds.CreateAsync` and opaque `originAuthRef`
//! handles registered in Rust from the process-wide app half so bearer tokens never need to cross
//! into window-half JS closures.

#![forbid(unsafe_code)]

use std::collections::HashMap;
use std::sync::{Mutex, OnceLock};

use browser_policy::{EmbedAuthRule, EmbedScope};
use opencode_plugin_runtime::js::{Data, HostCtx, JsError, JsResult, Key, Val};

use crate::plugin_host::vm::Vmx;

const MARKOV_PLUGIN_ID: &str = "markovstudio";

static AUTH_REGISTRY: OnceLock<Mutex<HashMap<String, EmbedAuthRule>>> = OnceLock::new();

fn registry() -> &'static Mutex<HashMap<String, EmbedAuthRule>> {
    AUTH_REGISTRY.get_or_init(|| Mutex::new(HashMap::new()))
}

/// Registers an origin-scoped auth rule under an opaque `handle` for bundled `"markovstudio"`.
#[allow(dead_code)]
pub fn register_auth(handle: String, rule: EmbedAuthRule) {
    if let Ok(mut map) = registry().lock() {
        map.insert(handle, rule);
    }
}

/// Removes a previously registered opaque auth handle.
#[allow(dead_code)]
pub fn clear_auth(handle: &str) {
    if let Ok(mut map) = registry().lock() {
        map.remove(handle);
    }
}

fn lookup_auth(handle: &str) -> Option<EmbedAuthRule> {
    registry().lock().ok().and_then(|map| map.get(handle).cloned())
}

fn str_field(map: &std::collections::BTreeMap<String, Data>, key: &str) -> Option<String> {
    match map.get(key) {
        Some(Data::String(s)) if !s.trim().is_empty() => Some(s.trim().to_owned()),
        _ => None,
    }
}

/// Extracts and validates an optional [`EmbedScope`] from `Embeds.CreateAsync` options.
///
/// Strictly restricted to the genuinely bundled `"markovstudio"` plugin (`Tier::Bundled`):
/// - Rejects `originAuth` / `originAuthRef` / `allowedOrigin` from any other plugin.
/// - For bundled `"markovstudio"`, any HTTP(S) embed automatically receives an `EmbedScope`
///   bound to its initial origin with `externalize_off_origin = true`, plus optional `/v1/`
///   authorization headers validated by [`EmbedScope::normalized`].
pub(super) fn extract_embed_scope(
    ctx: &mut HostCtx<'_>,
    vmx: &Vmx,
    raw_opts: Val,
    initial_url: Option<&str>,
) -> JsResult<Option<EmbedScope>> {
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

    if !is_markov_builtin {
        if raw_auth.is_some() || raw_auth_ref.is_some() || raw_allowed.is_some() {
            return Err(JsError::runtime(
                "Embeds.CreateAsync: originAuth/allowedOrigin is restricted to bundled markovstudio",
            ));
        }
        return Ok(None);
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
        return Ok(None);
    };

    let auth = if let Some(val) = raw_auth {
        let Data::Map(map) = Data::from_val(ctx, val) else {
            return Err(JsError::runtime("Embeds.CreateAsync: originAuth must be an object"));
        };
        let origin = str_field(&map, "origin").unwrap_or_else(|| allowed_origin.clone());
        let path_prefix = str_field(&map, "pathPrefix")
            .or_else(|| str_field(&map, "path_prefix"))
            .unwrap_or_else(|| "/v1/".to_owned());
        let header_name = str_field(&map, "headerName")
            .or_else(|| str_field(&map, "header_name"))
            .unwrap_or_else(|| "Authorization".to_owned());
        let header_value = str_field(&map, "headerValue")
            .or_else(|| str_field(&map, "header_value"))
            .ok_or_else(|| {
                JsError::runtime("Embeds.CreateAsync: originAuth.headerValue is required")
            })?;
        let rule = EmbedAuthRule::normalized(
            &origin,
            &path_prefix,
            &header_name,
            &header_value,
            &allowed_origin,
        )
        .ok_or_else(|| {
            JsError::runtime("Embeds.CreateAsync: originAuth failed origin/path/header validation")
        })?;
        Some(rule)
    } else if let Some(val) = raw_auth_ref {
        let Data::String(handle) = Data::from_val(ctx, val) else {
            return Err(JsError::runtime(
                "Embeds.CreateAsync: originAuthRef must be a string",
            ));
        };
        let rule = lookup_auth(&handle).ok_or_else(|| {
            JsError::runtime("Embeds.CreateAsync: unknown originAuthRef handle")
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
        Some(validated)
    } else {
        None
    };

    let scope = EmbedScope::normalized(&allowed_origin, true, auth).ok_or_else(|| {
        JsError::runtime("Embeds.CreateAsync: failed to normalize Markov embed scope")
    })?;
    Ok(Some(scope))
}
