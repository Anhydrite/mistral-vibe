//! `should_share`: sharing a workspace's endpoint is the default, an explicit
//! `VIBE_SHARED_APP_SERVER=0` opts out, and a backend that measures something
//! never shares (ADR 0023).

use vibe_rs::server::shared::should_share;

/// A normal install: a package whose launcher exports the installed
/// `VIBE_APP_SERVER_BIN`, no flag and no measurement backend.
#[test]
fn a_normal_install_shares_by_default() {
    assert!(should_share(None, false));
}

#[test]
fn an_empty_or_unrecognised_flag_keeps_the_default() {
    assert!(should_share(Some(""), false));
    assert!(should_share(Some("whatever"), false));
}

#[test]
fn an_explicit_opt_in_still_shares() {
    for flag in ["1", "true", "yes"] {
        assert!(should_share(Some(flag), false), "flag {flag:?}");
    }
}

/// The refusal the user has: it must hold for every spelling.
#[test]
fn an_explicit_opt_out_never_shares() {
    for flag in ["0", "false", "no"] {
        assert!(!should_share(Some(flag), false), "flag {flag:?}");
    }
}

/// A replay or diagnostic backend must not attach to an endpoint serving
/// another measurement's sessions, whatever the flag asks for.
#[test]
fn a_measurement_backend_never_shares() {
    assert!(!should_share(None, true));
    assert!(!should_share(Some("1"), true));
    assert!(!should_share(Some("0"), true));
}
