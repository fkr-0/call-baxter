use std::io::{Read, Write};
use std::net::TcpListener;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::Duration;

use rusqlite::Connection;
use rust_baxter_runtime::{
    DesiredSchedule, EventBusAdapter, HttpEventBusAdapter, RUST_SCHEDULER_CUTOVER_ACK,
    RetentionProjection, RuntimeError, SCHEDULER_PROJECTION_SCHEMA, SchedulerProjection,
    SchedulerRuntime, SchedulerWriterGuard,
};
use serde_json::{Value, json};
use tempfile::TempDir;
use tokio::sync::watch;

const PYTHON_SCHEMA_V9: &str = include_str!(concat!(
    env!("CARGO_MANIFEST_DIR"),
    "/../../../../packages/call-baxter/src/call_baxter/store/schema.sql"
));

#[derive(Clone)]
struct FakeEventBus {
    projection: Arc<Mutex<SchedulerProjection>>,
    calls: Arc<AtomicUsize>,
    failure: Arc<Mutex<Option<String>>>,
    steal_claim_db: Option<PathBuf>,
}

#[test]
fn rust_preflight_requires_versioned_cutover_ack() {
    let (_temp, database) = database_fixture();
    let mut unsafe_projection = projection("rust", json!({}));
    unsafe_projection.cutover_ack = None;
    let runtime = SchedulerRuntime::new(
        &database,
        FakeEventBus::new(unsafe_projection),
        Duration::from_secs(1),
    )
    .unwrap();

    assert!(matches!(
        runtime.preflight(),
        Err(RuntimeError::Projection(_))
    ));
}

impl FakeEventBus {
    fn new(projection: SchedulerProjection) -> Self {
        Self {
            projection: Arc::new(Mutex::new(projection)),
            calls: Arc::new(AtomicUsize::new(0)),
            failure: Arc::new(Mutex::new(None)),
            steal_claim_db: None,
        }
    }

    fn failing(self, message: &str) -> Self {
        *self.failure.lock().unwrap() = Some(message.to_owned());
        self
    }

    fn stealing_claim(mut self, database: &Path) -> Self {
        self.steal_claim_db = Some(database.to_path_buf());
        self
    }
}

impl EventBusAdapter for FakeEventBus {
    fn fetch_scheduler_projection(&self) -> rust_baxter_runtime::Result<SchedulerProjection> {
        Ok(self.projection.lock().unwrap().clone())
    }

    fn run_poller(&self, _name: &str, _config: &Value) -> rust_baxter_runtime::Result<Vec<String>> {
        self.calls.fetch_add(1, Ordering::SeqCst);
        if let Some(database) = &self.steal_claim_db {
            Connection::open(database)?.execute(
                "UPDATE schedule_claims SET owner_token = 'replacement-owner'",
                [],
            )?;
        }
        if let Some(message) = self.failure.lock().unwrap().clone() {
            return Err(RuntimeError::EventBus(message));
        }
        Ok(vec!["evt:1".to_owned()])
    }
}

fn projection(writer: &str, config: Value) -> SchedulerProjection {
    SchedulerProjection {
        schema: SCHEDULER_PROJECTION_SCHEMA.to_owned(),
        scheduler_writer: writer.to_owned(),
        cutover_ack: Some(RUST_SCHEDULER_CUTOVER_ACK.to_owned()),
        schedules: vec![DesiredSchedule {
            name: "heartbeat".into(),
            poller: "system.heartbeat".into(),
            interval_seconds: 1,
            enabled: true,
            config,
        }],
        retention: RetentionProjection {
            enabled: false,
            events_days: None,
            actions_days: None,
            cleanup_interval_seconds: 3_600,
        },
    }
}

fn database_fixture() -> (TempDir, PathBuf) {
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("state.db");
    let conn = Connection::open(&path).unwrap();
    conn.execute_batch("PRAGMA foreign_keys = ON;").unwrap();
    conn.execute_batch(PYTHON_SCHEMA_V9).unwrap();
    conn.pragma_update(None, "user_version", 9).unwrap();
    (temp, path)
}

#[test]
fn writer_guard_rejects_peer_owner_and_releases_on_drop() {
    let (_temp, database) = database_fixture();
    let first = SchedulerWriterGuard::acquire(&database).unwrap();
    assert!(matches!(
        SchedulerWriterGuard::acquire(&database),
        Err(RuntimeError::SchedulerWriterConflict(_))
    ));
    drop(first);
    SchedulerWriterGuard::acquire(&database).unwrap();
}

#[test]
fn standalone_tick_requires_the_scheduler_writer_fence() {
    let (_temp, database) = database_fixture();
    let eventbus = FakeEventBus::new(projection("rust", json!({})));
    let runtime = SchedulerRuntime::new(&database, eventbus, Duration::from_millis(10)).unwrap();
    let _owner = SchedulerWriterGuard::acquire(&database).unwrap();

    assert!(matches!(
        runtime.run_tick(),
        Err(RuntimeError::SchedulerWriterConflict(_))
    ));
}

#[test]
fn production_tick_syncs_claims_executes_once_and_finalizes() {
    let (_temp, database) = database_fixture();
    let eventbus = FakeEventBus::new(projection(
        "rust",
        json!({
            "message": "scheduled",
            "execution_lease_seconds": 2.0,
            "execution_heartbeat_seconds": 0.05
        }),
    ));
    let runtime =
        SchedulerRuntime::new(&database, eventbus.clone(), Duration::from_millis(10)).unwrap();

    let report = runtime.run_tick().unwrap();
    assert_eq!(report.runs.len(), 1);
    assert_eq!(report.runs[0].emitted_refs, vec!["evt:1"]);
    assert!(report.runs[0].lease_valid);
    assert_eq!(eventbus.calls.load(Ordering::SeqCst), 1);

    let conn = Connection::open(&database).unwrap();
    let last_run: Option<String> = conn
        .query_row(
            "SELECT last_run_at FROM schedules WHERE name = 'heartbeat'",
            [],
            |row| row.get(0),
        )
        .unwrap();
    let claims: i64 = conn
        .query_row("SELECT COUNT(*) FROM schedule_claims", [], |row| row.get(0))
        .unwrap();
    assert!(last_run.is_some());
    assert_eq!(claims, 0);

    let immediate = runtime.run_tick().unwrap();
    assert!(immediate.runs.is_empty());
    assert_eq!(eventbus.calls.load(Ordering::SeqCst), 1);
}

#[test]
fn poller_failure_is_finalized_and_enters_persisted_backoff() {
    let (_temp, database) = database_fixture();
    let eventbus = FakeEventBus::new(projection("rust", json!({"error_backoff_seconds": 60.0})))
        .failing("poller failed");
    let runtime = SchedulerRuntime::new(&database, eventbus, Duration::from_millis(10)).unwrap();

    let report = runtime.run_tick().unwrap();
    assert_eq!(report.runs.len(), 1);
    assert_eq!(
        report.runs[0].error.as_deref(),
        Some("EventBus request failed: poller failed")
    );
    assert!(report.runs[0].lease_valid);

    let conn = Connection::open(&database).unwrap();
    let raw: String = conn
        .query_row(
            "SELECT value_json FROM plugin_state
             WHERE namespace = 'system.schedule_backoff' AND state_key = 'heartbeat'",
            [],
            |row| row.get(0),
        )
        .unwrap();
    assert!(serde_json::from_str::<Value>(&raw).unwrap().is_string());
}

#[test]
fn stolen_lease_suppresses_apparent_eventbus_success() {
    let (_temp, database) = database_fixture();
    let eventbus = FakeEventBus::new(projection("rust", json!({"execution_lease_seconds": 5.0})))
        .stealing_claim(&database);
    let runtime = SchedulerRuntime::new(&database, eventbus, Duration::from_millis(10)).unwrap();

    let report = runtime.run_tick().unwrap();
    assert_eq!(report.runs.len(), 1);
    assert!(!report.runs[0].lease_valid);
    assert!(report.runs[0].emitted_refs.is_empty());
    assert_eq!(
        report.runs[0].error.as_deref(),
        Some("schedule execution lease lost before completion")
    );
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn async_daemon_holds_writer_fence_and_releases_it_on_shutdown() {
    let (_temp, database) = database_fixture();
    let eventbus = FakeEventBus::new(projection("rust", json!({})));
    let runtime =
        SchedulerRuntime::new(&database, eventbus.clone(), Duration::from_millis(20)).unwrap();
    let (shutdown_tx, shutdown_rx) = watch::channel(false);

    let daemon = tokio::spawn(runtime.run(shutdown_rx));
    tokio::time::sleep(Duration::from_millis(80)).await;
    assert!(eventbus.calls.load(Ordering::SeqCst) >= 1);
    assert!(matches!(
        SchedulerWriterGuard::acquire(&database),
        Err(RuntimeError::SchedulerWriterConflict(_))
    ));
    shutdown_tx.send(true).unwrap();
    daemon.await.unwrap().unwrap();
    SchedulerWriterGuard::acquire(&database).unwrap();
}

#[test]
fn rust_preflight_rejects_retention_until_event_action_ownership_moves() {
    let (_temp, database) = database_fixture();
    let mut projected = projection("rust", json!({}));
    projected.retention.enabled = true;
    projected.retention.events_days = Some(7);
    projected.retention.actions_days = Some(14);
    let runtime = SchedulerRuntime::new(
        &database,
        FakeEventBus::new(projected),
        Duration::from_secs(1),
    )
    .unwrap();

    assert!(matches!(
        runtime.preflight(),
        Err(RuntimeError::SchedulerConfig(message)) if message.contains("does not include event/action retention")
    ));
}

#[test]
fn rust_preflight_refuses_python_writer_projection() {
    let (_temp, database) = database_fixture();
    let runtime = SchedulerRuntime::new(
        &database,
        FakeEventBus::new(projection("python", json!({}))),
        Duration::from_secs(1),
    )
    .unwrap();

    assert!(matches!(
        runtime.preflight(),
        Err(RuntimeError::SchedulerWriterMismatch { actual }) if actual == "python"
    ));
    SchedulerWriterGuard::acquire(&database).unwrap();
}

#[test]
fn http_eventbus_adapter_posts_poller_once_with_auth_and_no_retry() {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let address = listener.local_addr().unwrap();
    let requests = Arc::new(AtomicUsize::new(0));
    let worker_requests = Arc::clone(&requests);
    let server = thread::spawn(move || {
        let (mut stream, _) = listener.accept().unwrap();
        let request = read_http_request(&mut stream);
        worker_requests.fetch_add(1, Ordering::SeqCst);
        assert!(request.starts_with("POST /v1/pollers/system.heartbeat/run HTTP/1.1\r\n"));
        assert!(
            request
                .to_ascii_lowercase()
                .contains("authorization: bearer secret-token")
        );
        assert!(request.contains("\"message\":\"scheduled\""));
        write_json_response(
            &mut stream,
            r#"{"poller_name":"system.heartbeat","emitted_refs":["evt:http"]}"#,
        );
    });

    let adapter = HttpEventBusAdapter::new(
        &format!("http://{address}"),
        Some("secret-token".into()),
        Duration::from_secs(2),
    )
    .unwrap();
    let refs = adapter
        .run_poller("system.heartbeat", &json!({"message": "scheduled"}))
        .unwrap();
    server.join().unwrap();
    assert_eq!(refs, vec!["evt:http"]);
    assert_eq!(requests.load(Ordering::SeqCst), 1);
}

#[test]
fn http_eventbus_adapter_does_not_follow_redirects_or_replay_post() {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let address = listener.local_addr().unwrap();
    let server = thread::spawn(move || {
        let (mut stream, _) = listener.accept().unwrap();
        let request = read_http_request(&mut stream);
        assert!(request.starts_with("POST /v1/pollers/system.heartbeat/run HTTP/1.1\r\n"));
        write!(
            stream,
            "HTTP/1.1 307 Temporary Redirect\r\nLocation: http://{address}/v1/pollers/system.heartbeat/run\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
        )
        .unwrap();
        stream.flush().unwrap();
        listener.set_nonblocking(true).unwrap();
        thread::sleep(Duration::from_millis(100));
        assert!(matches!(
            listener.accept(),
            Err(error) if error.kind() == std::io::ErrorKind::WouldBlock
        ));
    });

    let adapter =
        HttpEventBusAdapter::new(&format!("http://{address}"), None, Duration::from_secs(2))
            .unwrap();
    let error = adapter
        .run_poller("system.heartbeat", &json!({"message": "scheduled"}))
        .unwrap_err();
    server.join().unwrap();
    assert!(matches!(
        error,
        RuntimeError::EventBus(message) if message.contains("HTTP 307")
    ));
}

fn read_http_request(stream: &mut std::net::TcpStream) -> String {
    stream
        .set_read_timeout(Some(Duration::from_secs(2)))
        .unwrap();
    let mut data = Vec::new();
    let mut buffer = [0u8; 4096];
    let mut required = None;
    loop {
        let count = stream.read(&mut buffer).unwrap();
        if count == 0 {
            break;
        }
        data.extend_from_slice(&buffer[..count]);
        if required.is_none()
            && let Some(header_end) = data.windows(4).position(|window| window == b"\r\n\r\n")
        {
            let header_end = header_end + 4;
            let headers = String::from_utf8_lossy(&data[..header_end]);
            let content_length = headers
                .lines()
                .find_map(|line| {
                    let (name, value) = line.split_once(':')?;
                    name.eq_ignore_ascii_case("content-length")
                        .then(|| value.trim().parse::<usize>().unwrap())
                })
                .unwrap_or(0);
            required = Some(header_end + content_length);
        }
        if required.is_some_and(|required| data.len() >= required) {
            break;
        }
    }
    String::from_utf8(data).unwrap()
}

fn write_json_response(stream: &mut std::net::TcpStream, body: &str) {
    write!(
        stream,
        "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
        body.len(),
        body
    )
    .unwrap();
    stream.flush().unwrap();
}
