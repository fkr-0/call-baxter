use std::env;
use std::path::PathBuf;
use std::time::Duration;

use rust_baxter_runtime::{HttpEventBusAdapter, Result, RuntimeError, SchedulerRuntime};
use tokio::sync::watch;

const DATABASE_ENV: &str = "RUST_BAXTER_DATABASE";
const EVENTBUS_URL_ENV: &str = "RUST_BAXTER_EVENTBUS_URL";
const TICK_ENV: &str = "RUST_BAXTER_SCHEDULER_TICK_SECONDS";
const HTTP_TIMEOUT_ENV: &str = "RUST_BAXTER_EVENTBUS_TIMEOUT_SECONDS";

#[tokio::main]
async fn main() {
    if let Err(error) = run().await {
        eprintln!("rust-baxter scheduler daemon failed: {error}");
        std::process::exit(1);
    }
}

async fn run() -> Result<()> {
    let database = env::var_os(DATABASE_ENV)
        .map(PathBuf::from)
        .ok_or_else(|| RuntimeError::Environment(format!("{DATABASE_ENV} is required")))?;
    let eventbus_url =
        env::var(EVENTBUS_URL_ENV).unwrap_or_else(|_| "http://127.0.0.1:8943".to_owned());
    let tick = parse_seconds(TICK_ENV, 1.0)?;
    let timeout = parse_seconds(HTTP_TIMEOUT_ENV, 120.0)?;
    let token = env::var("CALL_BAXTER_API_KEY")
        .ok()
        .filter(|value| !value.is_empty());

    let eventbus = HttpEventBusAdapter::new(&eventbus_url, token, timeout)?;
    let runtime = SchedulerRuntime::new(database, eventbus, tick)?;
    let (shutdown_tx, shutdown_rx) = watch::channel(false);
    tokio::spawn(async move {
        if tokio::signal::ctrl_c().await.is_ok() {
            let _ = shutdown_tx.send(true);
        }
    });

    runtime.run(shutdown_rx).await
}

fn parse_seconds(name: &str, default: f64) -> Result<Duration> {
    let raw = env::var(name).unwrap_or_else(|_| default.to_string());
    let value = raw
        .parse::<f64>()
        .map_err(|error| RuntimeError::Environment(format!("{name} must be a number: {error}")))?;
    if !value.is_finite() || value <= 0.0 {
        return Err(RuntimeError::Environment(format!(
            "{name} must be finite and positive"
        )));
    }
    Ok(Duration::from_secs_f64(value))
}
