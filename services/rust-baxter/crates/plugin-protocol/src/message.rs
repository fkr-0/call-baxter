use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::{
    CapabilityManifest, ProtocolDecodeError, ProtocolLimits, ValidateProtocol,
    manifest::{validate_non_empty, validate_protocol_version, validate_sha256_digest},
};

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct IngressRequest {
    pub capability: String,
    pub input: Value,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PollerRequest {
    pub capability: String,
    pub input: Value,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub cursor: Option<Value>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ActionRequest {
    pub capability: String,
    pub mutation_id: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub idempotency_key: Option<String>,
    pub args: Value,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(
    tag = "kind",
    content = "payload",
    rename_all = "snake_case",
    deny_unknown_fields
)]
pub enum CapabilityRequest {
    Ingress(IngressRequest),
    Poller(PollerRequest),
    Action(ActionRequest),
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RequestEnvelope {
    pub protocol_version: u16,
    pub request_id: String,
    pub correlation_id: String,
    pub manifest_digest: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub deadline_unix_ms: Option<u64>,
    pub request: CapabilityRequest,
}

impl ValidateProtocol for RequestEnvelope {
    fn validate_protocol(&self) -> Result<(), ProtocolDecodeError> {
        validate_protocol_version(self.protocol_version)?;
        validate_request_identity(
            &self.request_id,
            &self.correlation_id,
            &self.manifest_digest,
        )?;

        match &self.request {
            CapabilityRequest::Ingress(request) => {
                validate_non_empty("request.ingress.capability", &request.capability)?;
            }
            CapabilityRequest::Poller(request) => {
                validate_non_empty("request.poller.capability", &request.capability)?;
            }
            CapabilityRequest::Action(request) => {
                validate_non_empty("request.action.capability", &request.capability)?;
                validate_non_empty("request.action.mutation_id", &request.mutation_id)?;
                if let Some(idempotency_key) = &request.idempotency_key {
                    validate_non_empty("request.action.idempotency_key", idempotency_key)?;
                }
            }
        }
        Ok(())
    }
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct IngressResponse {
    #[serde(default)]
    pub events: Vec<Value>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PollerResponse {
    #[serde(default)]
    pub events: Vec<Value>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub cursor: Option<Value>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum SuccessfulDeliveryState {
    NoMutation,
    Confirmed,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ActionDeliveryReceipt {
    pub state: SuccessfulDeliveryState,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub external_reference: Option<String>,
}

impl ActionDeliveryReceipt {
    fn validate(&self) -> Result<(), ProtocolDecodeError> {
        if self.state == SuccessfulDeliveryState::NoMutation && self.external_reference.is_some() {
            return Err(ProtocolDecodeError::InvalidProtocol(
                "no_mutation action response cannot carry external_reference".into(),
            ));
        }
        if let Some(external_reference) = &self.external_reference {
            validate_non_empty(
                "action_response.delivery.external_reference",
                external_reference,
            )?;
        }
        Ok(())
    }
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ActionResponse {
    pub result: Value,
    pub delivery: ActionDeliveryReceipt,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(
    tag = "kind",
    content = "payload",
    rename_all = "snake_case",
    deny_unknown_fields
)]
pub enum CapabilityResponse {
    Ingress(IngressResponse),
    Poller(PollerResponse),
    Action(ActionResponse),
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ProtocolErrorClass {
    InvalidRequest,
    UnsupportedProtocol,
    UnsupportedCapability,
    ExecutorFailure,
    DeadlineExceeded,
    Cancelled,
    RecoveryRequired,
    HelperUnavailable,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum DeliveryState {
    NotApplicable,
    NotAttempted,
    KnownNotDelivered,
    Confirmed,
    Ambiguous,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RecoveryRequired {
    pub recovery_id: String,
    pub mutation_id: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ProtocolError {
    pub class: ProtocolErrorClass,
    pub message: String,
    pub delivery: DeliveryState,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub recovery: Option<RecoveryRequired>,
}

impl ProtocolError {
    pub fn recovery_required(
        message: impl Into<String>,
        recovery_id: impl Into<String>,
        mutation_id: impl Into<String>,
    ) -> Self {
        Self {
            class: ProtocolErrorClass::RecoveryRequired,
            message: message.into(),
            delivery: DeliveryState::Ambiguous,
            recovery: Some(RecoveryRequired {
                recovery_id: recovery_id.into(),
                mutation_id: mutation_id.into(),
            }),
        }
    }

    fn validate(&self) -> Result<(), ProtocolDecodeError> {
        validate_non_empty("error.message", &self.message)?;

        match self.class {
            ProtocolErrorClass::RecoveryRequired => {
                if self.delivery != DeliveryState::Ambiguous {
                    return Err(ProtocolDecodeError::InvalidProtocol(
                        "recovery_required error must declare ambiguous delivery".into(),
                    ));
                }
                let recovery = self.recovery.as_ref().ok_or_else(|| {
                    ProtocolDecodeError::InvalidProtocol(
                        "recovery_required error must carry recovery identity".into(),
                    )
                })?;
                validate_non_empty("error.recovery.recovery_id", &recovery.recovery_id)?;
                validate_non_empty("error.recovery.mutation_id", &recovery.mutation_id)?;
            }
            _ => {
                if self.delivery == DeliveryState::Ambiguous {
                    return Err(ProtocolDecodeError::InvalidProtocol(
                        "ambiguous delivery must use recovery_required error class".into(),
                    ));
                }
                if self.recovery.is_some() {
                    return Err(ProtocolDecodeError::InvalidProtocol(
                        "recovery identity is only valid for recovery_required errors".into(),
                    ));
                }
            }
        }
        Ok(())
    }
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(
    tag = "status",
    content = "payload",
    rename_all = "snake_case",
    deny_unknown_fields
)]
pub enum FailureResponse {
    Success(CapabilityResponse),
    Error(ProtocolError),
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ResponseEnvelope {
    pub protocol_version: u16,
    pub request_id: String,
    pub correlation_id: String,
    pub manifest_digest: String,
    pub response: FailureResponse,
}

impl ValidateProtocol for ResponseEnvelope {
    fn validate_protocol(&self) -> Result<(), ProtocolDecodeError> {
        validate_protocol_version(self.protocol_version)?;
        validate_request_identity(
            &self.request_id,
            &self.correlation_id,
            &self.manifest_digest,
        )?;

        match &self.response {
            FailureResponse::Success(CapabilityResponse::Action(response)) => {
                response.delivery.validate()?;
            }
            FailureResponse::Error(error) => error.validate()?,
            FailureResponse::Success(_) => {}
        }
        Ok(())
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct HelperHello {
    pub protocol_version: u16,
    pub request_id: String,
    pub correlation_id: String,
    pub helper_instance_id: String,
    pub manifest_digest: String,
    pub manifest: CapabilityManifest,
}

impl ValidateProtocol for HelperHello {
    fn validate_protocol(&self) -> Result<(), ProtocolDecodeError> {
        validate_protocol_version(self.protocol_version)?;
        validate_non_empty("hello.request_id", &self.request_id)?;
        validate_non_empty("hello.correlation_id", &self.correlation_id)?;
        validate_non_empty("hello.helper_instance_id", &self.helper_instance_id)?;
        validate_sha256_digest("hello.manifest_digest", &self.manifest_digest)?;
        self.manifest.validate_protocol()
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct HostHello {
    pub protocol_version: u16,
    pub request_id: String,
    pub correlation_id: String,
    pub helper_instance_id: String,
    pub accepted_manifest_digest: String,
    pub limits: ProtocolLimits,
}

impl ValidateProtocol for HostHello {
    fn validate_protocol(&self) -> Result<(), ProtocolDecodeError> {
        validate_protocol_version(self.protocol_version)?;
        validate_non_empty("host_hello.request_id", &self.request_id)?;
        validate_non_empty("host_hello.correlation_id", &self.correlation_id)?;
        validate_non_empty("host_hello.helper_instance_id", &self.helper_instance_id)?;
        validate_sha256_digest(
            "host_hello.accepted_manifest_digest",
            &self.accepted_manifest_digest,
        )?;
        self.limits.validate()
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum HelperLifecycleState {
    Ready,
    Draining,
    Unavailable,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct HelperLifecycle {
    pub protocol_version: u16,
    pub helper_instance_id: String,
    pub state: HelperLifecycleState,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub reason: Option<String>,
}

impl ValidateProtocol for HelperLifecycle {
    fn validate_protocol(&self) -> Result<(), ProtocolDecodeError> {
        validate_protocol_version(self.protocol_version)?;
        validate_non_empty("lifecycle.helper_instance_id", &self.helper_instance_id)?;
        if let Some(reason) = &self.reason {
            validate_non_empty("lifecycle.reason", reason)?;
        }
        Ok(())
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct CancelEnvelope {
    pub protocol_version: u16,
    pub request_id: String,
    pub correlation_id: String,
    pub target_request_id: String,
    pub reason: String,
}

impl ValidateProtocol for CancelEnvelope {
    fn validate_protocol(&self) -> Result<(), ProtocolDecodeError> {
        validate_protocol_version(self.protocol_version)?;
        validate_non_empty("cancel.request_id", &self.request_id)?;
        validate_non_empty("cancel.correlation_id", &self.correlation_id)?;
        validate_non_empty("cancel.target_request_id", &self.target_request_id)?;
        validate_non_empty("cancel.reason", &self.reason)
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ShutdownEnvelope {
    pub protocol_version: u16,
    pub request_id: String,
    pub correlation_id: String,
    pub deadline_unix_ms: u64,
}

impl ValidateProtocol for ShutdownEnvelope {
    fn validate_protocol(&self) -> Result<(), ProtocolDecodeError> {
        validate_protocol_version(self.protocol_version)?;
        validate_non_empty("shutdown.request_id", &self.request_id)?;
        validate_non_empty("shutdown.correlation_id", &self.correlation_id)
    }
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(
    tag = "message_type",
    content = "message",
    rename_all = "snake_case",
    deny_unknown_fields
)]
pub enum HostMessage {
    Hello(HostHello),
    Request(RequestEnvelope),
    Cancel(CancelEnvelope),
    Shutdown(ShutdownEnvelope),
}

impl ValidateProtocol for HostMessage {
    fn validate_protocol(&self) -> Result<(), ProtocolDecodeError> {
        match self {
            Self::Hello(message) => message.validate_protocol(),
            Self::Request(message) => message.validate_protocol(),
            Self::Cancel(message) => message.validate_protocol(),
            Self::Shutdown(message) => message.validate_protocol(),
        }
    }
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(
    tag = "message_type",
    content = "message",
    rename_all = "snake_case",
    deny_unknown_fields
)]
pub enum HelperMessage {
    Hello(HelperHello),
    Lifecycle(HelperLifecycle),
    Response(ResponseEnvelope),
}

impl ValidateProtocol for HelperMessage {
    fn validate_protocol(&self) -> Result<(), ProtocolDecodeError> {
        match self {
            Self::Hello(message) => message.validate_protocol(),
            Self::Lifecycle(message) => message.validate_protocol(),
            Self::Response(message) => message.validate_protocol(),
        }
    }
}

fn validate_request_identity(
    request_id: &str,
    correlation_id: &str,
    manifest_digest: &str,
) -> Result<(), ProtocolDecodeError> {
    validate_non_empty("request_id", request_id)?;
    validate_non_empty("correlation_id", correlation_id)?;
    validate_sha256_digest("manifest_digest", manifest_digest)
}
