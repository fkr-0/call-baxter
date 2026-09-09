use std::time::Duration;

use reqwest::Url;
use reqwest::blocking::{Client, RequestBuilder, Response};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

use crate::{Result, RuntimeError};

pub const SCHEDULER_PROJECTION_SCHEMA: &str = "call-baxter-scheduler-projection/1";
pub const RUST_SCHEDULER_CUTOVER_ACK: &str = "rust-baxter-scheduler-cutover/1";

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct DesiredSchedule {
    pub name: String,
    pub poller: String,
    pub interval_seconds: u64,
    pub enabled: bool,
    #[serde(default)]
    pub config: Value,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RetentionProjection {
    pub enabled: bool,
    pub events_days: Option<u32>,
    pub actions_days: Option<u32>,
    pub cleanup_interval_seconds: u64,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SchedulerProjection {
    pub schema: String,
    pub scheduler_writer: String,
    #[serde(default)]
    pub cutover_ack: Option<String>,
    #[serde(default)]
    pub schedules: Vec<DesiredSchedule>,
    pub retention: RetentionProjection,
}

impl SchedulerProjection {
    pub fn validate_for_rust(&self) -> Result<()> {
        if self.schema != SCHEDULER_PROJECTION_SCHEMA {
            return Err(RuntimeError::Projection(format!(
                "unsupported schema {:?}; expected {:?}",
                self.schema, SCHEDULER_PROJECTION_SCHEMA
            )));
        }
        if self.cutover_ack.as_deref() != Some(RUST_SCHEDULER_CUTOVER_ACK) {
            return Err(RuntimeError::Projection(format!(
                "Rust scheduler writer projection requires cutover_ack {:?}",
                RUST_SCHEDULER_CUTOVER_ACK
            )));
        }
        if self.scheduler_writer != "rust" {
            return Err(RuntimeError::SchedulerWriterMismatch {
                actual: self.scheduler_writer.clone(),
            });
        }
        if self.retention.cleanup_interval_seconds == 0 {
            return Err(RuntimeError::SchedulerConfig(
                "retention.cleanup_interval_seconds must be positive".into(),
            ));
        }
        if self.retention.enabled {
            return Err(RuntimeError::SchedulerConfig(
                "transitional Rust scheduler ownership does not include event/action retention; disable retention until that durability domain is cut over".into(),
            ));
        }
        for schedule in &self.schedules {
            if schedule.name.trim().is_empty() || schedule.poller.trim().is_empty() {
                return Err(RuntimeError::SchedulerConfig(
                    "schedule name and poller must not be empty".into(),
                ));
            }
            if schedule.interval_seconds == 0 {
                return Err(RuntimeError::SchedulerConfig(format!(
                    "schedule {:?} interval_seconds must be positive",
                    schedule.name
                )));
            }
            if !schedule.config.is_object() {
                return Err(RuntimeError::SchedulerConfig(format!(
                    "schedule {:?} config must be a JSON object",
                    schedule.name
                )));
            }
        }
        Ok(())
    }
}

/// Transitional EventBus boundary used by the production Rust scheduler.
///
/// A call is one attempt. Implementations must not retry a poller internally because the poller may
/// publish events and execute actions before transport failure becomes visible to the scheduler.
pub trait EventBusAdapter: Clone + Send + Sync + 'static {
    fn fetch_scheduler_projection(&self) -> Result<SchedulerProjection>;
    fn run_poller(&self, name: &str, config: &Value) -> Result<Vec<String>>;
}

#[derive(Clone)]
pub struct HttpEventBusAdapter {
    base_url: Url,
    bearer_token: Option<String>,
    timeout: Duration,
}

impl HttpEventBusAdapter {
    pub fn new(base_url: &str, bearer_token: Option<String>, timeout: Duration) -> Result<Self> {
        if timeout.is_zero() {
            return Err(RuntimeError::SchedulerConfig(
                "EventBus HTTP timeout must be positive".into(),
            ));
        }
        let base_url = Url::parse(base_url)
            .map_err(|error| RuntimeError::EventBus(format!("invalid EventBus URL: {error}")))?;
        if !matches!(base_url.scheme(), "http" | "https") {
            return Err(RuntimeError::EventBus(
                "EventBus URL must use http or https".into(),
            ));
        }
        Ok(Self {
            base_url,
            bearer_token,
            timeout,
        })
    }

    fn endpoint<'a>(&self, segments: impl IntoIterator<Item = &'a str>) -> Result<Url> {
        let mut url = self.base_url.clone();
        {
            let mut path = url
                .path_segments_mut()
                .map_err(|_| RuntimeError::EventBus("EventBus URL cannot be a base URL".into()))?;
            path.pop_if_empty();
            for segment in segments {
                path.push(segment);
            }
        }
        Ok(url)
    }

    fn authorize(request: RequestBuilder, bearer_token: Option<&str>) -> RequestBuilder {
        match bearer_token {
            Some(token) => request.bearer_auth(token),
            None => request,
        }
    }

    fn with_blocking_client<T: Send>(
        &self,
        operation: impl FnOnce(Client) -> Result<T> + Send,
    ) -> Result<T> {
        let timeout = self.timeout;
        std::thread::scope(|scope| {
            scope
                .spawn(move || {
                    let client = Client::builder()
                        .timeout(timeout)
                        .redirect(reqwest::redirect::Policy::none())
                        .build()?;
                    operation(client)
                })
                .join()
                .map_err(|_| RuntimeError::EventBus("HTTP worker thread panicked".into()))?
        })
    }

    fn require_success(response: Response) -> Result<Response> {
        if response.status().is_success() {
            return Ok(response);
        }
        let status = response.status();
        let body = response.text().unwrap_or_default();
        let bounded: String = body.chars().take(1024).collect();
        Err(RuntimeError::EventBus(format!("HTTP {status}: {bounded}")))
    }
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct PollerRunResponse {
    poller_name: String,
    #[serde(default)]
    emitted_refs: Vec<String>,
}

impl EventBusAdapter for HttpEventBusAdapter {
    fn fetch_scheduler_projection(&self) -> Result<SchedulerProjection> {
        let url = self.endpoint(["v1", "runtime", "scheduler-config"])?;
        let bearer_token = self.bearer_token.clone();
        let projection: SchedulerProjection = self.with_blocking_client(move |client| {
            let request = Self::authorize(client.get(url), bearer_token.as_deref());
            let response = Self::require_success(request.send()?)?;
            Ok(response.json()?)
        })?;
        projection.validate_for_rust()?;
        Ok(projection)
    }

    fn run_poller(&self, name: &str, config: &Value) -> Result<Vec<String>> {
        if !config.is_object() {
            return Err(RuntimeError::SchedulerConfig(format!(
                "poller {name:?} config must be a JSON object"
            )));
        }
        let url = self.endpoint(["v1", "pollers", name, "run"])?;
        let bearer_token = self.bearer_token.clone();
        let body = json!({"config": config});
        let result: PollerRunResponse = self.with_blocking_client(move |client| {
            let request = Self::authorize(client.post(url), bearer_token.as_deref()).json(&body);
            let response = Self::require_success(request.send()?)?;
            Ok(response.json()?)
        })?;
        if result.poller_name != name {
            return Err(RuntimeError::EventBus(format!(
                "poller response identity mismatch: requested {name:?}, got {:?}",
                result.poller_name
            )));
        }
        Ok(result.emitted_refs)
    }
}
