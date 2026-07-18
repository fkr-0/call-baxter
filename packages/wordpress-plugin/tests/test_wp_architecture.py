from __future__ import annotations

import sqlite3
from pathlib import Path

from call_baxter.models import ActionInvocation

import cb_wordpress_plugin.models as plugin_models
from cb_wordpress_plugin.state import PublicationStateStore


def test_plugin_models_only_contains_wordpress_response_models() -> None:
    assert not hasattr(plugin_models, 'ContextFieldSpec')
    assert not hasattr(plugin_models, 'ContextSpec')
    assert not hasattr(plugin_models, 'ActionDefinition')
    assert not hasattr(plugin_models, 'ActionInvocation')
    assert not hasattr(plugin_models, 'ActionResult')

    assert hasattr(plugin_models, 'WPMediaResponse')
    assert hasattr(plugin_models, 'WPPostResponse')
    assert hasattr(plugin_models, 'WPTermResponse')


def test_core_action_invocation_remains_the_plugin_action_contract() -> None:
    invocation = ActionInvocation(kind='wordpress.create_post', args={'title': 'T', 'content_html': '<p>x</p>'})

    assert invocation.kind == 'wordpress.create_post'


class CountingPublicationStateStore(PublicationStateStore):
    def __init__(self, path: str | Path):
        self.connection_count = 0
        super().__init__(path)

    def _connect(self) -> sqlite3.Connection:
        self.connection_count += 1
        return super()._connect()


def test_publication_state_store_can_reuse_one_connection_for_batch_work(tmp_path: Path) -> None:
    store = CountingPublicationStateStore(tmp_path / 'state.db')
    store.stage_payload(
        'pub:1',
        {'message': {'message_id': 1, 'date': 100, 'text': 'hello'}},
        due_at=200,
    )
    before_batch = store.connection_count

    with store.connection():
        entries = store.due_entries(200)
        store.put_mapping('pub:1', 701, now_epoch=201)
        assert store.get_mapping('pub:1') == 701
        store.delete('pub:1')

    assert entries[0]['publication_key'] == 'pub:1'
    assert store.connection_count == before_batch + 1
    assert store.get('pub:1') is None
