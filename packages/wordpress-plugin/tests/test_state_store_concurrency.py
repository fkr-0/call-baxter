from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import threading
from pathlib import Path
import sqlite3

import cb_wordpress_plugin.state as state_module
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
