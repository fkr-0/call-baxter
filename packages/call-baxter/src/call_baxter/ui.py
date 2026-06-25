from __future__ import annotations

from html import escape
from pathlib import Path
from typing import Any

from .runtime import RuntimeApp


def _item_label(item: Any) -> str:
    if isinstance(item, dict):
        for key in ('kind', 'name', 'module', 'source'):
            value = item.get(key)
            if value is not None:
                return str(value)
        return str(item)
    return str(item)


def _page(title: str, body: str) -> str:
    return (
        '<!doctype html><html lang="en"><head>'
        '<meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f'<title>{escape(title)}</title>'
        '<style>'
        'body{font-family:system-ui,sans-serif;margin:2rem;line-height:1.4}'
        'main{display:grid;gap:1rem;grid-template-columns:repeat(auto-fit,minmax(16rem,1fr))}'
        'section{border:1px solid #ccc;border-radius:.5rem;padding:1rem}'
        'table{border-collapse:collapse;width:100%;margin-block:1rem}'
        'th,td{border:1px solid #ddd;padding:.5rem;text-align:left;vertical-align:top}'
        'th{background:#f6f6f6}'
        'code{background:#f6f6f6;padding:.1rem .25rem;border-radius:.25rem}'
        '.empty{color:#666}'
        '.enabled{font-weight:700}'
        '.disabled{color:#666}'
        '</style></head><body>'
        f'<h1>{escape(title)}</h1>'
        f'{body}'
        '</body></html>'
    )


def _section(title: str, items: list[Any]) -> str:
    rendered = ''.join(f'<li>{escape(_item_label(item))}</li>' for item in items)
    if not rendered:
        rendered = '<li class="empty">No items</li>'
    return f'<section><h2>{escape(title)}</h2><ul>{rendered}</ul></section>'


def _rule_actions(rule: dict[str, Any]) -> str:
    actions = rule.get('actions')
    if not isinstance(actions, list) or not actions:
        return 'No actions'
    kinds: list[str] = []
    for action in actions:
        if isinstance(action, dict):
            kinds.append(str(action.get('kind', 'unknown')))
        else:
            kinds.append(str(action))
    return ', '.join(kinds)


def _rule_row(rule: dict[str, Any]) -> str:
    raw_match = rule.get('match')
    match: dict[str, Any] = raw_match if isinstance(raw_match, dict) else {}
    enabled = bool(rule.get('enabled', True))
    status_label = 'Enabled' if enabled else 'Disabled'
    status_class = 'enabled' if enabled else 'disabled'
    return (
        '<tr>'
        f'<td><code>{escape(str(rule.get("id", "unnamed")))}</code></td>'
        f'<td>{escape(str(match.get("source", "*")))}</td>'
        f'<td><code>{escape(str(match.get("kind", "")))}</code></td>'
        f'<td>{escape(_rule_actions(rule))}</td>'
        f'<td class="{status_class}">{status_label}</td>'
        '</tr>'
    )


def render_dashboard(runtime: RuntimeApp) -> str:
    health = runtime.health().model_dump()
    sections = [
        _section('Health', [f"ok: {health.get('ok', False)}"]),
        _section('Plugins', runtime.list_plugins()),
        _section('Rules', runtime.list_rules()),
        _section('Events', runtime.list_events()),
        _section('Actions', runtime.list_actions()),
        _section('Pollers', runtime.list_pollers()),
        _section('Schedules', runtime.db.list_schedules()),
    ]
    body = '<main>' + ''.join(sections) + '</main>'
    return _page('Baxter Console', body)


def render_rules_page(runtime: RuntimeApp) -> str:
    rows = ''.join(_rule_row(rule) for rule in runtime.list_rules())
    if not rows:
        rows = '<tr><td colspan="5" class="empty">No rules loaded</td></tr>'
    table = (
        '<section><h2>Rules</h2><table>'
        '<thead><tr><th>Name</th><th>Event source</th><th>Event kind</th>'
        '<th>Action kinds</th><th>Status</th></tr></thead>'
        f'<tbody>{rows}</tbody></table></section>'
    )
    editor = (
        '<section><h2>Rule editor design</h2>'
        '<p>This first editor plan stays safe and read-only until validation endpoints exist.</p>'
        '<ol>'
        '<li><strong>Parse YAML</strong> into a raw mapping and preserve the source text.</li>'
        '<li><strong>Validate RuleSpec</strong> with the same Pydantic model used by the runtime.</li>'
        '<li><strong>Compile preview</strong> by resolving event match fields and action kinds.</li>'
        '<li><strong>Dry-run</strong> the rule against a sample event before saving.</li>'
        '<li><strong>Atomic save</strong> to rules.d only after validation succeeds.</li>'
        '</ol></section>'
    )
    return _page('Baxter Rules', table + editor)


def render_rule_detail_page(rule: dict[str, Any]) -> str:
    import json

    rule_id = str(rule.get("id", "unnamed"))
    raw_match = rule.get("match")
    match: dict[str, Any] = raw_match if isinstance(raw_match, dict) else {}
    normalized = json.dumps(rule, indent=2, sort_keys=True)
    body = "<section><h2>Rule: " + escape(rule_id) + "</h2>"
    body += "<p>Status: " + escape("Enabled" if bool(rule.get("enabled", True)) else "Disabled") + "</p>"
    body += "<p>Event source: <code>" + escape(str(match.get("source", "*"))) + "</code></p>"
    body += "<p>Event kind: <code>" + escape(str(match.get("kind", ""))) + "</code></p>"
    body += "<p>Action kinds: " + escape(_rule_actions(rule)) + "</p>"
    body += "</section><section><h2>Normalized rule JSON</h2><pre><code>" + escape(normalized) + "</code></pre></section>"
    return _page("Rule: " + rule_id, body)


def render_rule_editor_page() -> str:
    draft = "id: draft-rule\nenabled: true\nmatch:\n  source: system\n  kind: system.heartbeat\nactions:\n  - kind: system.log\n    args:\n      message: hello from baxter\n"
    body = '<section><h2>New rule draft</h2>'
    body += '<p>Draft and validate YAML before any save endpoint exists.</p>'
    body += '<form id="rule-editor" data-validate-endpoint="/v1/rules/validate" data-dry-run-endpoint="/v1/rules/dry-run" data-save-draft-endpoint="/v1/rules/drafts" method="post">'
    body += '<label for="draft-name">Draft name</label>'
    body += '<input id="draft-name" name="draft-name" value="draft-rule">'
    body += '<label for="rule-source">Rule YAML</label>'
    body += '<textarea id="rule-source" name="source" rows="14" cols="80">' + escape(draft) + '</textarea>'
    body += '<p><button id="validate-rule" type="button">Validate draft</button> '
    body += '<button id="dry-run-rule" type="button">Dry-run draft</button> '
    body += '<button id="save-draft-rule" type="button">Save draft</button></p>'
    body += '<label for="sample-event">Sample event JSON</label>'
    body += '<textarea id="sample-event" name="event" rows="8" cols="80">{&quot;source&quot;:&quot;system&quot;,&quot;kind&quot;:&quot;system.heartbeat&quot;,&quot;attrs&quot;:{}}</textarea>'
    body += '</form></section>'
    body += '<section><h2>Compile preview</h2>'
    body += '<p>Validation calls <code>/v1/rules/validate</code> and shows normalized RuleSpec plus action kinds.</p>'
    body += '<pre id="validation-output" aria-live="polite">Validation output will appear here.</pre>'
    body += '<pre id="dry-run-output" aria-live="polite">Dry-run output will appear here.</pre>'
    body += '<pre id="save-draft-output" aria-live="polite">Save-draft output will appear here.</pre></section>'
    body += '<section><h2>Save status</h2><p>Draft save validates and writes to rule-drafts only; active rules are unchanged.</p></section>'
    body += """
<script>
(() => {
  const form = document.getElementById('rule-editor');
  const source = document.getElementById('rule-source');
  const button = document.getElementById('validate-rule');
  const output = document.getElementById('validation-output');
  if (!form || !source || !button || !output) return;
  const endpoint = form.dataset.validateEndpoint;
  button.addEventListener('click', async () => {
    output.textContent = 'Validating...';
    const response = await fetch(endpoint, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({source: source.value})
    });
    const result = await response.json();
    output.textContent = result.ok
      ? 'Valid normalized RuleSpec:\n' + JSON.stringify(result.rule, null, 2) + '\n\nAction kinds: ' + result.action_kinds.join(', ')
      : 'Invalid rule:\n' + result.errors.join('\n');
  });
})();
</script>
<script>
(() => {
  const form = document.getElementById('rule-editor');
  const source = document.getElementById('rule-source');
  const draftName = document.getElementById('draft-name');
  const button = document.getElementById('save-draft-rule');
  const output = document.getElementById('save-draft-output');
  if (!form || !source || !draftName || !button || !output) return;
  const endpoint = form.dataset.saveDraftEndpoint;
  button.addEventListener('click', async () => {
    output.textContent = 'Saving draft...';
    const response = await fetch(endpoint, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({source: source.value, name: draftName.value})
    });
    const result = await response.json();
    output.textContent = result.ok
      ? 'Draft saved: ' + result.path
      : 'Draft not saved:\n' + result.errors.join('\n');
  });
})();
</script>
"""
    return _page('New rule draft', body)



def render_rule_drafts_page(drafts_dir: Path) -> str:
    drafts = sorted(drafts_dir.glob('*.yml')) if drafts_dir.exists() else []
    body = '<section><h2>Rule Drafts</h2>'
    if not drafts:
        body += '<p class="empty">No saved drafts.</p>'
    else:
        body += '<table><thead><tr><th>Draft</th><th>File</th></tr></thead><tbody>'
        for draft in drafts:
            draft_id = draft.stem
            body += '<tr><td><a href="/ui/rules/drafts/' + escape(draft_id) + '">' + escape(draft_id) + '</a></td>'
            body += '<td><code>' + escape(draft.name) + '</code></td></tr>'
        body += '</tbody></table>'
    body += '<p><a href="/ui/rules/new">Create another draft</a></p></section>'
    return _page('Rule Drafts', body)


def render_rule_draft_detail_page(drafts_dir: Path, draft_id: str) -> str | None:
    draft_path = drafts_dir / (draft_id + '.yml')
    if not draft_path.exists() or draft_path.parent != drafts_dir:
        return None
    source = draft_path.read_text(encoding='utf-8')
    from .rule_validation import validate_rule_source
    import json
    preview = validate_rule_source(source)
    body = '<section><h2>Draft: ' + escape(draft_id) + '</h2>'
    body += '<p>Inactive draft file: <code>' + escape(draft_path.name) + '</code></p></section>'
    body += '<section><h2>Rule YAML</h2><pre><code>' + escape(source) + '</code></pre></section>'
    body += '<section><h2>Compile preview</h2><pre><code>' + escape(json.dumps(preview, indent=2, sort_keys=True)) + '</code></pre></section>'
    return _page('Draft: ' + draft_id, body)
