use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct EventEnvelope {
    pub source: String,
    pub kind: String,
    #[serde(default)]
    pub subject_ref: Option<String>,
    pub occurred_at: String,
    #[serde(default)]
    pub attrs: Map<String, Value>,
    #[serde(default)]
    pub raw_ref: Option<String>,
    #[serde(default)]
    pub trace_id: Option<String>,
    #[serde(default)]
    pub cancel_propagation: bool,
}

fn valid_variable_name(value: &str) -> bool {
    valid_path_segment(value)
}

fn template_refs(value: &Value) -> Vec<String> {
    let mut refs = Vec::new();
    collect_template_refs(value, &mut refs);
    refs
}

fn collect_template_refs(value: &Value, refs: &mut Vec<String>) {
    match value {
        Value::String(text) => {
            let mut rest = text.as_str();
            while let Some(start) = rest.find("{{") {
                let after = &rest[start + 2..];
                let Some(end) = after.find("}}") else {
                    break;
                };
                let expression = after[..end].trim();
                if !expression.is_empty() && !expression.contains('}') {
                    refs.push(expression.to_owned());
                }
                rest = &after[end + 2..];
            }
        }
        Value::Array(items) => {
            for item in items {
                collect_template_refs(item, refs);
            }
        }
        Value::Object(items) => {
            for item in items.values() {
                collect_template_refs(item, refs);
            }
        }
        Value::Null | Value::Bool(_) | Value::Number(_) => {}
    }
}

fn action_template_refs(action: &ActionInvocation) -> Vec<String> {
    let mut refs = template_refs(&Value::Object(action.args.clone()));
    for follow_up in action.on_success.iter().chain(&action.on_error) {
        refs.extend(action_template_refs(follow_up));
    }
    refs
}

fn visit_variable(
    name: &str,
    graph: &std::collections::BTreeMap<String, std::collections::BTreeSet<String>>,
    visiting: &mut std::collections::BTreeSet<String>,
    visited: &mut std::collections::BTreeSet<String>,
) -> Result<(), String> {
    if visited.contains(name) {
        return Ok(());
    }
    if visiting.contains(name) {
        return Err(format!("recursive rule variable: {name}"));
    }
    visiting.insert(name.to_owned());
    if let Some(dependencies) = graph.get(name) {
        for dependency in dependencies {
            visit_variable(dependency, graph, visiting, visited)?;
        }
    }
    visiting.remove(name);
    visited.insert(name.to_owned());
    Ok(())
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct MatchSpec {
    #[serde(default)]
    pub source: Option<String>,
    pub kind: String,
    #[serde(default)]
    pub attrs: Map<String, Value>,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RateLimitSpec {
    pub key_attr: String,
    pub max_count: i64,
    pub window_seconds: i64,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct ActionInvocation {
    pub kind: String,
    #[serde(default)]
    pub subject_ref: Option<String>,
    #[serde(default)]
    pub args: Map<String, Value>,
    #[serde(default)]
    pub on_success: Vec<ActionInvocation>,
    #[serde(default)]
    pub on_error: Vec<ActionInvocation>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct ActionResult {
    pub ok: bool,
    #[serde(default = "default_action_code")]
    pub code: String,
    #[serde(default)]
    pub message: Option<String>,
    #[serde(default)]
    pub outputs: Map<String, Value>,
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ExecutionMode {
    #[default]
    Sequential,
    Parallel,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct RuleSpec {
    pub id: String,
    #[serde(default = "default_true")]
    pub enabled: bool,
    #[serde(rename = "match")]
    pub match_spec: MatchSpec,
    #[serde(default)]
    pub actions: Vec<ActionInvocation>,
    #[serde(default)]
    pub execution_mode: ExecutionMode,
    #[serde(default)]
    pub stop_on_error: bool,
    #[serde(default)]
    pub priority: i64,
    #[serde(default)]
    pub conflict_group: Option<String>,
    #[serde(default)]
    pub rate_limit: Option<RateLimitSpec>,
    #[serde(default)]
    pub variables: Map<String, Value>,
}

impl RuleSpec {
    /// Validate the Python `RuleSpec` policy and template constraints owned by the pure core.
    pub fn validate_core_slice(&self) -> Result<(), String> {
        if !(-1_000_000..=1_000_000).contains(&self.priority) {
            return Err("priority must be between -1000000 and 1000000".to_owned());
        }
        if let Some(group) = &self.conflict_group
            && !valid_conflict_group(group)
        {
            return Err(
                "conflict_group must be 1-128 letters, digits, dot, underscore, colon, or hyphen"
                    .to_owned(),
            );
        }
        if let Some(limit) = &self.rate_limit {
            if !valid_dotted_path(&limit.key_attr) {
                return Err("rate_limit.key_attr must be a dotted event attribute path".to_owned());
            }
            if limit.max_count <= 0 {
                return Err("rate_limit.max_count must be greater than 0".to_owned());
            }
            if !(1..=31 * 24 * 60 * 60).contains(&limit.window_seconds) {
                return Err("rate_limit.window_seconds must be between 1 and 2678400".to_owned());
            }
        }

        for name in self.variables.keys() {
            if !valid_variable_name(name) {
                return Err(format!("invalid rule variable name: {name:?}"));
            }
        }

        let mut graph =
            std::collections::BTreeMap::<String, std::collections::BTreeSet<String>>::new();
        for name in self.variables.keys() {
            graph.insert(name.clone(), std::collections::BTreeSet::new());
        }
        for (name, value) in &self.variables {
            for reference in template_refs(value) {
                if let Some(path) = reference.strip_prefix("vars.") {
                    if !valid_dotted_path(path) {
                        return Err(format!("invalid rule variable reference: {reference:?}"));
                    }
                    let dependency = path.split('.').next().unwrap_or_default();
                    if !self.variables.contains_key(dependency) {
                        return Err(format!("undefined rule variable: {dependency}"));
                    }
                    graph
                        .get_mut(name)
                        .expect("variable graph contains definition")
                        .insert(dependency.to_owned());
                    continue;
                }
                if matches!(
                    reference.as_str(),
                    "event.kind" | "event.source" | "event.subject_ref"
                ) {
                    continue;
                }
                if reference
                    .strip_prefix("event.attrs.")
                    .is_some_and(valid_dotted_path)
                {
                    continue;
                }
                return Err(format!(
                    "invalid rule variable template reference: {reference:?}"
                ));
            }
        }

        let mut visiting = std::collections::BTreeSet::new();
        let mut visited = std::collections::BTreeSet::new();
        for name in graph.keys() {
            visit_variable(name, &graph, &mut visiting, &mut visited)?;
        }

        for action in &self.actions {
            for reference in action_template_refs(action) {
                let Some(path) = reference.strip_prefix("vars.") else {
                    continue;
                };
                if !valid_dotted_path(path) {
                    return Err(format!("invalid rule variable reference: {reference:?}"));
                }
                let root = path.split('.').next().unwrap_or_default();
                if !self.variables.contains_key(root) {
                    return Err(format!("undefined rule variable: {root}"));
                }
            }
        }
        Ok(())
    }
}

fn default_true() -> bool {
    true
}

fn default_action_code() -> String {
    "ok".to_owned()
}

fn valid_conflict_group(value: &str) -> bool {
    let bytes = value.as_bytes();
    if bytes.is_empty() || bytes.len() > 128 || !bytes[0].is_ascii_alphanumeric() {
        return false;
    }
    bytes[1..]
        .iter()
        .all(|byte| byte.is_ascii_alphanumeric() || matches!(*byte, b'_' | b'.' | b':' | b'-'))
}

fn valid_dotted_path(value: &str) -> bool {
    !value.is_empty() && value.split('.').all(valid_path_segment)
}

fn valid_path_segment(segment: &str) -> bool {
    let mut bytes = segment.bytes();
    let Some(first) = bytes.next() else {
        return false;
    };
    if !(first.is_ascii_alphabetic() || first == b'_') {
        return false;
    }
    bytes.all(|byte| byte.is_ascii_alphanumeric() || byte == b'_')
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum RulePolicyOutcomeKind {
    Selected,
    ConflictSkipped,
    RateLimited,
    RateLimitKeyMissing,
    RateLimitKeyInvalid,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct RulePolicyOutcome {
    pub rule_id: String,
    pub outcome: RulePolicyOutcomeKind,
    #[serde(default)]
    pub details: Map<String, Value>,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct RateLimitSnapshotEntry {
    pub rule_id: String,
    pub key_value: String,
    pub window_start: String,
    pub count: i64,
}

#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct RateLimitSnapshot {
    #[serde(default)]
    pub entries: Vec<RateLimitSnapshotEntry>,
}

impl RateLimitSnapshot {
    pub fn lookup(&self, rule_id: &str, key_value: &str) -> Option<&RateLimitSnapshotEntry> {
        self.entries
            .iter()
            .find(|entry| entry.rule_id == rule_id && entry.key_value == key_value)
    }
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct RateLimitDecision {
    pub allowed: bool,
    pub count_before: i64,
    pub count: i64,
    pub limit: i64,
    pub window_start: String,
    pub window_seconds: i64,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct PolicyRateLimitDecisionInput {
    pub key_attr: String,
    pub key_value: String,
    pub window_start: String,
    pub count_before: i64,
    pub limit: i64,
    pub window_seconds: i64,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct PolicyDecisionInput {
    pub evaluator_version: String,
    #[serde(default)]
    pub rate_limit: Option<PolicyRateLimitDecisionInput>,
}

/// Intentionally narrow action-plan seam. It identifies selected top-level actions but does not
/// claim template rendering, follow-up-chain execution, parallel execution, or retry semantics.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct ActionPlan {
    pub rule_id: String,
    pub rule_action_index: usize,
    pub kind: String,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct SelectedRulePlan {
    pub rule_id: String,
    #[serde(default)]
    pub actions: Vec<ActionPlan>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct PolicyDecision {
    pub outcome: RulePolicyOutcome,
    #[serde(default)]
    pub decision_input: Option<PolicyDecisionInput>,
    #[serde(default)]
    pub selected_plan: Option<SelectedRulePlan>,
}

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct PolicyEvaluation {
    #[serde(default)]
    pub matched_rule_ids: Vec<String>,
    #[serde(default)]
    pub policy_outcomes: Vec<RulePolicyOutcome>,
    #[serde(default)]
    pub selected_rules: Vec<SelectedRulePlan>,
    #[serde(default)]
    pub decisions: Vec<PolicyDecision>,
}
