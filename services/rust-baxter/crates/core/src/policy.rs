use std::collections::BTreeMap;

use serde_json::{Map, Value, json};
use sha2::{Digest, Sha256};
use thiserror::Error;

use crate::POLICY_EVALUATOR_VERSION;
use crate::fnmatch_compat::python_fnmatch;
use crate::models::{
    ActionPlan, EventEnvelope, PolicyDecision, PolicyDecisionInput, PolicyEvaluation,
    PolicyRateLimitDecisionInput, RateLimitDecision, RateLimitSnapshot, RulePolicyOutcome,
    RulePolicyOutcomeKind, RuleSpec, SelectedRulePlan,
};
use crate::template::render_rule_variables;

#[derive(Debug, Error, PartialEq, Eq)]
pub enum PolicyError {
    #[error("invalid rule {rule_id:?}: {message}")]
    InvalidRule { rule_id: String, message: String },
    #[error("invalid policy evaluation time: {0}")]
    InvalidNow(String),
    #[error("rule variable rendering failed for {rule_id:?}: {message}")]
    VariableRendering { rule_id: String, message: String },
    #[error("invalid rate-limit snapshot for rule {rule_id:?}: count must be non-negative")]
    InvalidRateLimitSnapshot { rule_id: String },
}

fn write_sorted_json(value: &Value, output: &mut String) {
    match value {
        Value::Null => output.push_str("null"),
        Value::Bool(value) => output.push_str(if *value { "true" } else { "false" }),
        Value::Number(value) => output.push_str(&value.to_string()),
        Value::String(value) => {
            output.push_str(&serde_json::to_string(value).expect("string JSON"))
        }
        Value::Array(values) => {
            output.push('[');
            for (index, value) in values.iter().enumerate() {
                if index > 0 {
                    output.push(',');
                }
                write_sorted_json(value, output);
            }
            output.push(']');
        }
        Value::Object(values) => {
            output.push('{');
            let mut keys = values.keys().collect::<Vec<_>>();
            keys.sort_unstable();
            for (index, key) in keys.into_iter().enumerate() {
                if index > 0 {
                    output.push(',');
                }
                output.push_str(&serde_json::to_string(key).expect("object key JSON"));
                output.push(':');
                write_sorted_json(&values[key], output);
            }
            output.push('}');
        }
    }
}

pub fn rule_set_fingerprint(rules: &[RuleSpec]) -> Result<String, serde_json::Error> {
    let normalized = ordered_rules(rules)
        .into_iter()
        .map(serde_json::to_value)
        .collect::<Result<Vec<_>, _>>()?;
    let mut canonical = String::new();
    write_sorted_json(&Value::Array(normalized), &mut canonical);
    let digest = Sha256::digest(canonical.as_bytes());
    Ok(format!("sha256:{digest:x}"))
}

pub fn ordered_rules(rules: &[RuleSpec]) -> Vec<&RuleSpec> {
    let mut ordered: Vec<&RuleSpec> = rules.iter().collect();
    ordered.sort_by(|left, right| {
        right
            .priority
            .cmp(&left.priority)
            .then_with(|| left.id.cmp(&right.id))
    });
    ordered
}

pub fn rule_matches(rule: &RuleSpec, event: &EventEnvelope) -> bool {
    if !rule.enabled || !python_fnmatch(&event.kind, &rule.match_spec.kind) {
        return false;
    }
    if rule
        .match_spec
        .source
        .as_ref()
        .is_some_and(|source| source != &event.source)
    {
        return false;
    }
    rule.match_spec.attrs.iter().all(|(key, expected)| {
        // Python uses event.attrs.get(key), so a missing key compares equal to an expected None.
        event
            .attrs
            .get(key)
            .map_or_else(|| expected.is_null(), |actual| actual == expected)
    })
}

pub fn canonical_rate_limit_key(value: &Value) -> Option<String> {
    match value {
        Value::Number(number) => number
            .as_i64()
            .map(|value| format!("int:{value}"))
            .or_else(|| number.as_u64().map(|value| format!("int:{value}"))),
        Value::String(value) if !value.is_empty() => Some(format!("str:{value}")),
        Value::Null | Value::Bool(_) | Value::String(_) | Value::Array(_) | Value::Object(_) => {
            None
        }
    }
}

pub fn inspect_rate_limit_snapshot(
    snapshot: &RateLimitSnapshot,
    rule_id: &str,
    key_value: &str,
    max_count: i64,
    window_seconds: i64,
    now_iso: &str,
) -> Result<RateLimitDecision, PolicyError> {
    let epoch = parse_normalized_iso_epoch(now_iso)?;
    let window_epoch = epoch.div_euclid(window_seconds) * window_seconds;
    let window_start = format_utc_epoch(window_epoch)?;

    let stored = snapshot.lookup(rule_id, key_value);
    let (allowed, count_before, count) = match stored {
        None => (true, 0, 1),
        Some(entry) if entry.window_start != window_start => (true, 0, 1),
        Some(entry) => {
            if entry.count < 0 {
                return Err(PolicyError::InvalidRateLimitSnapshot {
                    rule_id: rule_id.to_owned(),
                });
            }
            if entry.count < max_count {
                (true, entry.count, entry.count + 1)
            } else {
                (false, entry.count, entry.count)
            }
        }
    };

    Ok(RateLimitDecision {
        allowed,
        count_before,
        count,
        limit: max_count,
        window_start,
        window_seconds,
    })
}

pub fn evaluate_policy(
    event: &EventEnvelope,
    rules: &[RuleSpec],
    rate_limit_snapshot: &RateLimitSnapshot,
    now_iso: &str,
) -> Result<PolicyEvaluation, PolicyError> {
    for rule in rules {
        rule.validate_core_slice()
            .map_err(|message| PolicyError::InvalidRule {
                rule_id: rule.id.clone(),
                message,
            })?;
    }

    let mut result = PolicyEvaluation::default();
    let mut conflict_winners: BTreeMap<String, String> = BTreeMap::new();

    for rule in ordered_rules(rules) {
        if !rule_matches(rule, event) {
            continue;
        }

        if let Some(group) = &rule.conflict_group {
            if let Some(winner) = conflict_winners.get(group) {
                let outcome = outcome(
                    rule,
                    RulePolicyOutcomeKind::ConflictSkipped,
                    json!({
                        "conflict_group": group,
                        "winner_rule_id": winner,
                    }),
                );
                push_decision(&mut result, outcome, None, None);
                if event.cancel_propagation {
                    break;
                }
                continue;
            }
            // Python claims the group before variables/rate-limit evaluation. A winner that later
            // rate-limits or has an invalid limiter key still excludes lower-priority peers.
            conflict_winners.insert(group.clone(), rule.id.clone());
        }

        let _variables = render_rule_variables(&rule.variables, event).map_err(|message| {
            PolicyError::VariableRendering {
                rule_id: rule.id.clone(),
                message,
            }
        })?;

        let mut rate_details: Option<Map<String, Value>> = None;
        let mut rate_input: Option<PolicyRateLimitDecisionInput> = None;
        if let Some(spec) = &rule.rate_limit {
            let raw_key = event_attr(&event.attrs, &spec.key_attr);
            let Some(raw_key) = raw_key else {
                let outcome = outcome(
                    rule,
                    RulePolicyOutcomeKind::RateLimitKeyMissing,
                    json!({"key_attr": spec.key_attr}),
                );
                push_decision(&mut result, outcome, None, None);
                if event.cancel_propagation {
                    break;
                }
                continue;
            };

            let Some(canonical_key) = canonical_rate_limit_key(raw_key) else {
                let outcome = outcome(
                    rule,
                    RulePolicyOutcomeKind::RateLimitKeyInvalid,
                    json!({
                        "key_attr": spec.key_attr,
                        "value_type": python_value_type(raw_key),
                    }),
                );
                push_decision(&mut result, outcome, None, None);
                if event.cancel_propagation {
                    break;
                }
                continue;
            };

            let decision = inspect_rate_limit_snapshot(
                rate_limit_snapshot,
                &rule.id,
                &canonical_key,
                spec.max_count,
                spec.window_seconds,
                now_iso,
            )?;
            let details = object(json!({
                "key_attr": spec.key_attr,
                "key_value": canonical_key,
                "count_before": decision.count_before,
                "count": decision.count,
                "limit": decision.limit,
                "window_start": decision.window_start,
                "window_seconds": decision.window_seconds,
            }));
            let input = PolicyRateLimitDecisionInput {
                key_attr: spec.key_attr.clone(),
                key_value: canonical_key,
                window_start: decision.window_start.clone(),
                count_before: decision.count_before,
                limit: decision.limit,
                window_seconds: decision.window_seconds,
            };

            if !decision.allowed {
                let policy_input = PolicyDecisionInput {
                    evaluator_version: POLICY_EVALUATOR_VERSION.to_owned(),
                    rate_limit: Some(input),
                };
                let outcome = RulePolicyOutcome {
                    rule_id: rule.id.clone(),
                    outcome: RulePolicyOutcomeKind::RateLimited,
                    details,
                };
                push_decision(&mut result, outcome, Some(policy_input), None);
                if event.cancel_propagation {
                    break;
                }
                continue;
            }
            rate_details = Some(details);
            rate_input = Some(input);
        }

        let mut selected_details = Map::new();
        selected_details.insert("priority".to_owned(), json!(rule.priority));
        if let Some(group) = &rule.conflict_group {
            selected_details.insert("conflict_group".to_owned(), json!(group));
        }
        if let Some(details) = rate_details {
            selected_details.insert("rate_limit".to_owned(), Value::Object(details));
        }

        let plan = SelectedRulePlan {
            rule_id: rule.id.clone(),
            actions: rule
                .actions
                .iter()
                .enumerate()
                .map(|(index, action)| ActionPlan {
                    rule_id: rule.id.clone(),
                    rule_action_index: index,
                    kind: action.kind.clone(),
                })
                .collect(),
        };
        let selected = RulePolicyOutcome {
            rule_id: rule.id.clone(),
            outcome: RulePolicyOutcomeKind::Selected,
            details: selected_details,
        };
        let input = PolicyDecisionInput {
            evaluator_version: POLICY_EVALUATOR_VERSION.to_owned(),
            rate_limit: rate_input,
        };
        push_decision(&mut result, selected, Some(input), Some(plan));
        if event.cancel_propagation {
            break;
        }
    }

    Ok(result)
}

fn push_decision(
    result: &mut PolicyEvaluation,
    outcome: RulePolicyOutcome,
    decision_input: Option<PolicyDecisionInput>,
    selected_plan: Option<SelectedRulePlan>,
) {
    result.matched_rule_ids.push(outcome.rule_id.clone());
    result.policy_outcomes.push(outcome.clone());
    if let Some(plan) = &selected_plan {
        result.selected_rules.push(plan.clone());
    }
    result.decisions.push(PolicyDecision {
        outcome,
        decision_input,
        selected_plan,
    });
}

fn outcome(rule: &RuleSpec, kind: RulePolicyOutcomeKind, details: Value) -> RulePolicyOutcome {
    RulePolicyOutcome {
        rule_id: rule.id.clone(),
        outcome: kind,
        details: object(details),
    }
}

fn object(value: Value) -> Map<String, Value> {
    value.as_object().cloned().unwrap_or_default()
}

fn event_attr<'a>(attrs: &'a Map<String, Value>, path: &str) -> Option<&'a Value> {
    let mut parts = path.split('.');
    let first = parts.next()?;
    let mut current = attrs.get(first)?;
    for part in parts {
        current = current.as_object()?.get(part)?;
    }
    Some(current)
}

fn python_value_type(value: &Value) -> &'static str {
    match value {
        Value::Null => "NoneType",
        Value::Bool(_) => "bool",
        Value::Number(number) if number.is_i64() || number.is_u64() => "int",
        Value::Number(_) => "float",
        Value::String(_) => "str",
        Value::Array(_) => "list",
        Value::Object(_) => "dict",
    }
}

fn parse_normalized_iso_epoch(value: &str) -> Result<i64, PolicyError> {
    if value.len() < 19 || !value.is_ascii() {
        return Err(PolicyError::InvalidNow(value.to_owned()));
    }
    let bytes = value.as_bytes();
    if bytes.get(4) != Some(&b'-')
        || bytes.get(7) != Some(&b'-')
        || !matches!(bytes.get(10), Some(b'T' | b' '))
        || bytes.get(13) != Some(&b':')
        || bytes.get(16) != Some(&b':')
    {
        return Err(PolicyError::InvalidNow(value.to_owned()));
    }

    let year = parse_i64(&value[0..4], value)?;
    let month = parse_i64(&value[5..7], value)?;
    let day = parse_i64(&value[8..10], value)?;
    let hour = parse_i64(&value[11..13], value)?;
    let minute = parse_i64(&value[14..16], value)?;
    let second = parse_i64(&value[17..19], value)?;
    if !(1..=12).contains(&month)
        || day < 1
        || day > days_in_month(year, month)
        || !(0..=23).contains(&hour)
        || !(0..=59).contains(&minute)
        || !(0..=59).contains(&second)
    {
        return Err(PolicyError::InvalidNow(value.to_owned()));
    }

    let mut suffix_index = 19;
    if bytes
        .get(suffix_index)
        .is_some_and(|byte| matches!(*byte, b'.' | b','))
    {
        suffix_index += 1;
        let start = suffix_index;
        while bytes.get(suffix_index).is_some_and(u8::is_ascii_digit) {
            suffix_index += 1;
        }
        if suffix_index == start {
            return Err(PolicyError::InvalidNow(value.to_owned()));
        }
    }

    let offset_seconds = if suffix_index == value.len() || &value[suffix_index..] == "Z" {
        0
    } else {
        parse_offset(&value[suffix_index..], value)?
    };

    let days = days_from_civil(year, month, day);
    let local = days * 86_400 + hour * 3_600 + minute * 60 + second;
    Ok(local - offset_seconds)
}

fn parse_offset(suffix: &str, original: &str) -> Result<i64, PolicyError> {
    let bytes = suffix.as_bytes();
    if bytes.len() != 6 || !matches!(bytes[0], b'+' | b'-') || bytes[3] != b':' {
        return Err(PolicyError::InvalidNow(original.to_owned()));
    }
    let hours = parse_i64(&suffix[1..3], original)?;
    let minutes = parse_i64(&suffix[4..6], original)?;
    if hours > 23 || minutes > 59 {
        return Err(PolicyError::InvalidNow(original.to_owned()));
    }
    let seconds = hours * 3_600 + minutes * 60;
    Ok(if bytes[0] == b'-' { -seconds } else { seconds })
}

fn parse_i64(fragment: &str, original: &str) -> Result<i64, PolicyError> {
    fragment
        .parse::<i64>()
        .map_err(|_| PolicyError::InvalidNow(original.to_owned()))
}

fn days_in_month(year: i64, month: i64) -> i64 {
    match month {
        1 | 3 | 5 | 7 | 8 | 10 | 12 => 31,
        4 | 6 | 9 | 11 => 30,
        2 if is_leap_year(year) => 29,
        2 => 28,
        _ => 0,
    }
}

fn is_leap_year(year: i64) -> bool {
    year % 4 == 0 && (year % 100 != 0 || year % 400 == 0)
}

fn days_from_civil(mut year: i64, month: i64, day: i64) -> i64 {
    year -= i64::from(month <= 2);
    let era = year.div_euclid(400);
    let year_of_era = year - era * 400;
    let shifted_month = month + if month > 2 { -3 } else { 9 };
    let day_of_year = (153 * shifted_month + 2) / 5 + day - 1;
    let day_of_era = year_of_era * 365 + year_of_era / 4 - year_of_era / 100 + day_of_year;
    era * 146_097 + day_of_era - 719_468
}

fn format_utc_epoch(epoch: i64) -> Result<String, PolicyError> {
    let days = epoch.div_euclid(86_400);
    let second_of_day = epoch.rem_euclid(86_400);
    let (year, month, day) = civil_from_days(days);
    if !(1..=9999).contains(&year) {
        return Err(PolicyError::InvalidNow(epoch.to_string()));
    }
    let hour = second_of_day / 3_600;
    let minute = second_of_day % 3_600 / 60;
    let second = second_of_day % 60;
    Ok(format!(
        "{year:04}-{month:02}-{day:02}T{hour:02}:{minute:02}:{second:02}+00:00"
    ))
}

fn civil_from_days(days_since_epoch: i64) -> (i64, i64, i64) {
    let days = days_since_epoch + 719_468;
    let era = days.div_euclid(146_097);
    let day_of_era = days - era * 146_097;
    let year_of_era =
        (day_of_era - day_of_era / 1_460 + day_of_era / 36_524 - day_of_era / 146_096) / 365;
    let mut year = year_of_era + era * 400;
    let day_of_year = day_of_era - (365 * year_of_era + year_of_era / 4 - year_of_era / 100);
    let month_prime = (5 * day_of_year + 2) / 153;
    let day = day_of_year - (153 * month_prime + 2) / 5 + 1;
    let month = month_prime + if month_prime < 10 { 3 } else { -9 };
    year += i64::from(month <= 2);
    (year, month, day)
}

#[cfg(test)]
mod tests {
    use super::{format_utc_epoch, parse_normalized_iso_epoch};

    #[test]
    fn normalized_iso_parser_handles_offsets() {
        let utc = parse_normalized_iso_epoch("2026-09-05T12:37:30+02:00").unwrap();
        assert_eq!(format_utc_epoch(utc).unwrap(), "2026-09-05T10:37:30+00:00");
        assert_eq!(
            parse_normalized_iso_epoch("2026-09-05T10:37:30Z").unwrap(),
            utc
        );
        assert_eq!(
            parse_normalized_iso_epoch("2026-09-05 10:37:30").unwrap(),
            utc
        );
    }
}
