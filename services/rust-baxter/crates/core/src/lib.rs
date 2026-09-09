//! Side-effect-free rule/policy semantics for Rust Baxter.
//!
//! This crate deliberately contains no database, process, network, plugin execution, or retry
//! machinery. The Python runtime remains the semantic authority while Rust parity is established.

mod fnmatch_compat;
mod models;
mod policy;
mod template;

pub use fnmatch_compat::python_fnmatch;
pub use models::*;
pub use policy::{
    PolicyError, canonical_rate_limit_key, evaluate_policy, inspect_rate_limit_snapshot,
    ordered_rules, rule_matches, rule_set_fingerprint,
};
pub use template::{render_action_invocation, render_payload, render_rule_variables};

/// Must remain aligned with `call_baxter.runtime_rules.POLICY_EVALUATOR_VERSION`.
pub const POLICY_EVALUATOR_VERSION: &str = "policy-evaluator/1";

/// The pure core has no implicit action retry behavior.
pub const IMPLICIT_RETRY_SUPPORTED: bool = false;
