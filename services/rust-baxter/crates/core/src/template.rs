use serde_json::{Map, Value};

use crate::models::{ActionInvocation, ActionResult, EventEnvelope};

const UNRESOLVED: &str = "__rust_baxter_unresolved__";

pub fn render_rule_variables(
    definitions: &Map<String, Value>,
    event: &EventEnvelope,
) -> Result<Map<String, Value>, String> {
    let mut resolved = Map::new();
    let mut resolving = Vec::<String>::new();
    let mut names = definitions.keys().cloned().collect::<Vec<_>>();
    names.sort_unstable();
    for name in names {
        resolve_variable(&name, definitions, event, &mut resolved, &mut resolving)?;
    }
    Ok(resolved)
}

pub fn render_payload(
    value: &Value,
    event: &EventEnvelope,
    result: Option<&ActionResult>,
    variables: Option<&Map<String, Value>>,
) -> Result<Value, String> {
    render_value(value, event, result, variables, false, &mut |_| None)
}

pub fn render_action_invocation(
    action: &ActionInvocation,
    event: &EventEnvelope,
    result: Option<&ActionResult>,
    variables: Option<&Map<String, Value>>,
) -> Result<ActionInvocation, String> {
    let rendered = render_payload(&Value::Object(action.args.clone()), event, result, variables)?;
    let mut clone = action.clone();
    clone.args = rendered.as_object().cloned().unwrap_or_default();
    Ok(clone)
}

fn resolve_variable(
    name: &str,
    definitions: &Map<String, Value>,
    event: &EventEnvelope,
    resolved: &mut Map<String, Value>,
    resolving: &mut Vec<String>,
) -> Result<Value, String> {
    if let Some(value) = resolved.get(name) {
        return Ok(value.clone());
    }
    let Some(definition) = definitions.get(name) else {
        return Err(UNRESOLVED.to_owned());
    };
    if resolving.iter().any(|item| item == name) {
        let mut cycle = resolving.clone();
        cycle.push(name.to_owned());
        return Err(format!("recursive rule variable: {}", cycle.join(" -> ")));
    }
    resolving.push(name.to_owned());
    let rendered = render_value(
        definition,
        event,
        None,
        None,
        true,
        &mut |root| {
            match resolve_variable(root, definitions, event, resolved, resolving) {
                Ok(value) => Some(Ok(value)),
                Err(message) if message == UNRESOLVED => None,
                Err(message) => Some(Err(message)),
            }
        },
    )
    .map_err(|message| format!("rule variable '{name}': {message}"));
    resolving.pop();
    let rendered = rendered?;
    resolved.insert(name.to_owned(), rendered.clone());
    Ok(rendered)
}

fn render_value<F>(
    value: &Value,
    event: &EventEnvelope,
    result: Option<&ActionResult>,
    variables: Option<&Map<String, Value>>,
    strict: bool,
    variable_resolver: &mut F,
) -> Result<Value, String>
where
    F: FnMut(&str) -> Option<Result<Value, String>>,
{
    match value {
        Value::String(text) => render_string(
            text,
            event,
            result,
            variables,
            strict,
            variable_resolver,
        ),
        Value::Array(items) => items
            .iter()
            .map(|item| render_value(item, event, result, variables, strict, variable_resolver))
            .collect::<Result<Vec<_>, _>>()
            .map(Value::Array),
        Value::Object(items) => {
            let mut rendered = Map::new();
            for (key, item) in items {
                rendered.insert(
                    key.clone(),
                    render_value(item, event, result, variables, strict, variable_resolver)?,
                );
            }
            Ok(Value::Object(rendered))
        }
        Value::Null | Value::Bool(_) | Value::Number(_) => Ok(value.clone()),
    }
}

fn render_string<F>(
    text: &str,
    event: &EventEnvelope,
    result: Option<&ActionResult>,
    variables: Option<&Map<String, Value>>,
    strict: bool,
    variable_resolver: &mut F,
) -> Result<Value, String>
where
    F: FnMut(&str) -> Option<Result<Value, String>>,
{
    if let Some(expression) = exact_expression(text) {
        match resolve_expression(
            expression,
            event,
            result,
            variables,
            variable_resolver,
        )? {
            Some(value) => return Ok(value),
            None if strict || expression.starts_with("vars.") => {
                return Err(format!("unresolved template expression: {expression}"));
            }
            None if expression.starts_with("event.attrs.") => return Ok(Value::Null),
            None if result.is_some() && expression.starts_with("result.outputs.") => {
                return Ok(Value::Null);
            }
            None => {}
        }
    }

    let mut output = String::new();
    let mut rest = text;
    while let Some(start) = rest.find("{{") {
        output.push_str(&rest[..start]);
        let after = &rest[start + 2..];
        let Some(end) = after.find("}}") else {
            output.push_str(&rest[start..]);
            rest = "";
            break;
        };
        let raw = &after[..end];
        let expression = raw.trim();
        match resolve_expression(
            expression,
            event,
            result,
            variables,
            variable_resolver,
        )? {
            Some(value) => output.push_str(&python_string(&value)),
            None if strict || expression.starts_with("vars.") => {
                return Err(format!("unresolved template expression: {expression}"));
            }
            None => {
                output.push_str("{{");
                output.push_str(raw);
                output.push_str("}}");
            }
        }
        rest = &after[end + 2..];
    }
    output.push_str(rest);
    Ok(Value::String(output))
}

fn exact_expression(text: &str) -> Option<&str> {
    if !text.starts_with("{{") || !text.ends_with("}}") {
        return None;
    }
    let inner = text[2..text.len() - 2].trim();
    (!inner.is_empty() && !inner.contains('}')).then_some(inner)
}

fn resolve_expression<F>(
    key: &str,
    event: &EventEnvelope,
    result: Option<&ActionResult>,
    variables: Option<&Map<String, Value>>,
    variable_resolver: &mut F,
) -> Result<Option<Value>, String>
where
    F: FnMut(&str) -> Option<Result<Value, String>>,
{
    match key {
        "event.kind" => return Ok(Some(Value::String(event.kind.clone()))),
        "event.source" => return Ok(Some(Value::String(event.source.clone()))),
        "event.subject_ref" => {
            return Ok(Some(Value::String(
                event.subject_ref.clone().unwrap_or_default(),
            )));
        }
        "result.code" if result.is_some() => {
            return Ok(Some(Value::String(result.expect("checked").code.clone())));
        }
        "result.message" if result.is_some() => {
            return Ok(Some(Value::String(
                result.expect("checked").message.clone().unwrap_or_default(),
            )));
        }
        _ => {}
    }
    if let Some(path) = key.strip_prefix("event.attrs.") {
        return Ok(resolve_path(&Value::Object(event.attrs.clone()), path));
    }
    if let (Some(result), Some(path)) = (result, key.strip_prefix("result.outputs.")) {
        return Ok(resolve_path(&Value::Object(result.outputs.clone()), path));
    }
    if let Some(path) = key.strip_prefix("vars.") {
        let (root, rest) = path.split_once('.').unwrap_or((path, ""));
        let root_value = match variable_resolver(root) {
            Some(value) => Some(value?),
            None => variables.and_then(|values| values.get(root).cloned()),
        };
        let Some(root_value) = root_value else {
            return Ok(None);
        };
        if rest.is_empty() {
            return Ok(Some(root_value));
        }
        return Ok(resolve_path(&root_value, rest));
    }
    Ok(None)
}

fn resolve_path(value: &Value, path: &str) -> Option<Value> {
    let mut current = value;
    for part in path.split('.') {
        current = match current {
            Value::Object(object) => object.get(part)?,
            Value::Array(items) => items.get(part.parse::<usize>().ok()?)?,
            _ => return None,
        };
    }
    Some(current.clone())
}

fn python_string(value: &Value) -> String {
    match value {
        Value::Null => "None".to_owned(),
        Value::Bool(true) => "True".to_owned(),
        Value::Bool(false) => "False".to_owned(),
        Value::Number(value) => value.to_string(),
        Value::String(value) => value.clone(),
        Value::Array(items) => format!(
            "[{}]",
            items
                .iter()
                .map(python_repr)
                .collect::<Vec<_>>()
                .join(", ")
        ),
        Value::Object(items) => format!(
            "{{{}}}",
            items
                .iter()
                .map(|(key, value)| format!("{:?}: {}", key, python_repr(value)))
                .collect::<Vec<_>>()
                .join(", ")
        ),
    }
}

fn python_repr(value: &Value) -> String {
    match value {
        Value::String(value) => format!("{value:?}"),
        _ => python_string(value),
    }
}
