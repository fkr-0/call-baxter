from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import threading
from pathlib import Path
import sqlite3

import cb_wordpress_plugin.state as state_module
import pytest
from cb_wordpress_plugin.state import PublicationStateStore


class TrackingConnection(sqlite3.Connection):
    close_count = 0

    def close(self) -> None:
        type(self).close_count += 1
        super().close()


def test_stage_payload_is_atomic_under_concurrent_group_arrivals(tmp_path) -> None:
    store = PublicationStateStore(tmp_path / 'wp-state.db')
    publication_key = 'tg-media-group:-1001:mg-race'
    worker_count = 12
    barrier = threading.Barrier(worker_count)

    def worker(index: int) -> None:
        payload = {
            'update_id': 1000 + index,
            'message': {
                'message_id': 200 + index,
                'media_group_id': 'mg-race',
                'date': 1710000000 + index,
                'caption': f'part-{index}',
                'chat': {'id': -1001, 'type': 'channel'},
            },
        }
        barrier.wait()
        store.stage_payload(publication_key, payload, due_at=300.0)

    with ThreadPoolExecutor(max_workers=worker_count) as pool:
        list(pool.map(worker, range(worker_count)))

    state = store.get(publication_key)
    assert state is not None
    assert len(state['parts']) == worker_count
    message_ids = [part['message']['message_id'] for part in state['parts']]
    assert message_ids == sorted(message_ids)


def test_concurrent_store_initialization_does_not_race_wal_setup(tmp_path) -> None:
    path = tmp_path / 'wp-state.db'

    with ThreadPoolExecutor(max_workers=8) as pool:
        stores = list(pool.map(lambda _: PublicationStateStore(path), range(16)))

    assert len(stores) == 16
    assert stores[0].get('missing') is None
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute('PRAGMA journal_mode').fetchone()[0].lower() == 'wal'


def test_stage_payload_keeps_newer_edit_when_stale_part_arrives_later(tmp_path) -> None:
    store = PublicationStateStore(tmp_path / 'wp-state.db')
    key = 'tg-media-group:-1001:mg-versioned'
    newer = {
        'update_id': 22,
        'edited_message': {
            'message_id': 201,
            'media_group_id': 'mg-versioned',
            'date': 1710000000,
            'edit_date': 1710000200,
            'caption': 'new caption',
            'chat': {'id': -1001, 'type': 'channel'},
        },
    }
    stale = {
        'update_id': 21,
        'message': {
            'message_id': 201,
            'media_group_id': 'mg-versioned',
            'date': 1710000000,
            'caption': 'old caption',
            'chat': {'id': -1001, 'type': 'channel'},
        },
    }

    store.stage_payload(key, newer, due_at=200.0)
    state = store.stage_payload(key, stale, due_at=300.0)

    assert state['due_at'] == 200.0
    assert len(state['parts']) == 1
    assert state['parts'][0]['edited_message']['caption'] == 'new caption'


def test_wait_for_mapping_returns_value_when_written(tmp_path) -> None:
    store = PublicationStateStore(tmp_path / 'wp-state.db')
    key = 'tg-media-group:-1002:mg-wait'

    def writer() -> None:
        store.put_mapping(key, 777, now_epoch=123.0)

    timer = threading.Timer(0.05, writer)
    timer.start()
    try:
        value = store.wait_for_mapping(key, timeout_seconds=0.5, poll_interval_seconds=0.01)
    finally:
        timer.join()

    assert value == 777


def test_state_store_closes_sqlite_connections_after_each_operation(
    tmp_path: Path, monkeypatch
) -> None:
    TrackingConnection.close_count = 0
    real_connect = state_module.sqlite3.connect

    def tracking_connect(path: str | Path, *args: object, **kwargs: object) -> sqlite3.Connection:
        return real_connect(path, *args, factory=TrackingConnection, **kwargs)

    monkeypatch.setattr(state_module.sqlite3, "connect", tracking_connect)

    store = PublicationStateStore(tmp_path / "wp-state.db")
    store.stage_payload(
        "tg-media-group:-1001:mg-1",
        {"message": {"message_id": 101, "date": 1710000000}},
        due_at=300.0,
    )
    assert store.get("tg-media-group:-1001:mg-1") is not None
    store.put_mapping("msg:-1001/101", 701, now_epoch=300.0)
    assert store.get_mapping("msg:-1001/101") == 701
    assert store.wait_for_mapping("msg:-1001/101", timeout_seconds=0) == 701
    store.delete("tg-media-group:-1001:mg-1")

    assert TrackingConnection.close_count == 7


def test_publication_claim_uses_lease_and_completes_all_mappings(tmp_path: Path) -> None:
    store = PublicationStateStore(tmp_path / 'wp-state.db')
    publication_key = 'tg-message:-1001:101'

    first = store.claim_publication(
        publication_key,
        'tg-message-1001-101-cb-hash',
        now_epoch=100.0,
        lease_seconds=30.0,
    )
    blocked = store.claim_publication(
        publication_key,
        'ignored-new-slug',
        now_epoch=110.0,
        lease_seconds=30.0,
    )
    recovered = store.claim_publication(
        publication_key,
        'ignored-new-slug',
        now_epoch=131.0,
        lease_seconds=30.0,
    )

    assert first.owner is True
    assert blocked.owner is False
    assert blocked.stable_slug == first.stable_slug
    assert recovered.owner is True
    assert recovered.recovery_required is True
    assert recovered.owner_token != first.owner_token

    assert recovered.owner_token is not None
    store.mark_remote_created(
        publication_key,
        recovered.owner_token,
        701,
        now_epoch=132.0,
    )
    store.complete_publication(
        publication_key,
        recovered.stable_slug,
        701,
        [publication_key, 'tg-message:-1001:101'],
        now_epoch=133.0,
    )

    assert store.get_mapping(publication_key) == 701
    attempt = store.get_publication_attempt(publication_key)
    assert attempt is not None
    assert attempt['status'] == 'mapped'
    assert attempt['wp_post_id'] == 701


def test_complete_publication_rejects_worker_that_lost_lease(tmp_path: Path) -> None:
    store = PublicationStateStore(tmp_path / 'wp-state.db')
    publication_key = 'tg-message:-1001:lease-loss'
    first = store.claim_publication(
        publication_key,
        'lease-loss-slug',
        now_epoch=100,
        lease_seconds=10,
    )
    recovered = store.claim_publication(
        publication_key,
        'ignored-slug',
        now_epoch=111,
        lease_seconds=10,
    )
    assert first.owner_token is not None
    assert recovered.owner_token is not None

    with pytest.raises(RuntimeError, match='publication lease lost'):
        store.complete_publication(
            publication_key,
            first.stable_slug,
            701,
            [publication_key],
            now_epoch=112,
            owner_token=first.owner_token,
        )

    assert store.get_mapping(publication_key) is None
    store.complete_publication(
        publication_key,
        recovered.stable_slug,
        702,
        [publication_key],
        now_epoch=113,
        owner_token=recovered.owner_token,
    )
    assert store.get_mapping(publication_key) == 702


def test_remote_created_attempt_cannot_be_stolen_by_mapped_update_claim(tmp_path: Path) -> None:
    store = PublicationStateStore(tmp_path / 'wp-state.db')
    publication_key = 'tg-message:-1001:remote-created'
    claim = store.claim_publication(
        publication_key,
        'remote-created-slug',
        now_epoch=100,
        lease_seconds=10,
    )
    assert claim.owner_token is not None
    store.mark_remote_created(
        publication_key,
        claim.owner_token,
        704,
        now_epoch=101,
    )

    blocked = store.claim_publication(
        publication_key,
        'ignored-update-slug',
        now_epoch=500,
        lease_seconds=10,
        claim_mapped=True,
    )

    assert blocked.owner is False
    assert blocked.status == 'remote_created'
    assert blocked.wp_post_id == 704
    store.complete_publication(
        publication_key,
        blocked.stable_slug,
        704,
        [publication_key],
        now_epoch=501,
    )
    assert store.get_mapping(publication_key) == 704


def test_expired_publication_owner_cannot_record_or_complete_remote_effect(tmp_path: Path) -> None:
    store = PublicationStateStore(tmp_path / 'wp-state.db')
    publication_key = 'tg-message:-1001:expired-owner'
    claim = store.claim_publication(
        publication_key,
        'expired-owner-slug',
        now_epoch=100,
        lease_seconds=10,
    )
    assert claim.owner_token is not None

    with pytest.raises(RuntimeError, match='publication lease lost'):
        store.mark_remote_created(
            publication_key,
            claim.owner_token,
            703,
            now_epoch=111,
        )
    with pytest.raises(RuntimeError, match='publication lease lost'):
        store.complete_publication(
            publication_key,
            claim.stable_slug,
            703,
            [publication_key],
            now_epoch=111,
            owner_token=claim.owner_token,
        )

    assert store.get_mapping(publication_key) is None
