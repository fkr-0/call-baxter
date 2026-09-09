#![forbid(unsafe_code)]

mod error;
mod framing;
mod manifest;
mod message;

pub use error::ProtocolDecodeError;
pub use framing::{
    BackpressurePolicy, DEFAULT_MAX_FRAME_BYTES, DEFAULT_MAX_IN_FLIGHT_REQUESTS,
    DEFAULT_MAX_PENDING_RESPONSES, DEFAULT_PROTOCOL_LIMITS, ProtocolLimits, ValidateProtocol,
    decode_json_line, encode_json_line,
};
pub use manifest::{
    ActionCapability, ActionExecutionContract, ActionExecutionContractVersion,
    ActionExecutorAuthorizationIdentity, ActionExecutorAuthorizationIdentityVersion,
    AuthorizationScope, CapabilityManifest, ConcurrencyMode, ConcurrencyModel, IdempotencyClass,
    IngressCapability, PollerCapability, ReplaySafety, RetrySafety, SideEffectScope,
};
pub use message::{
    ActionDeliveryReceipt, ActionRequest, ActionResponse, CancelEnvelope, CapabilityRequest,
    CapabilityResponse, DeliveryState, FailureResponse, HelperHello, HelperLifecycle,
    HelperLifecycleState, HelperMessage, HostHello, HostMessage, IngressRequest, IngressResponse,
    PollerRequest, PollerResponse, ProtocolError, ProtocolErrorClass, RecoveryRequired,
    RequestEnvelope, ResponseEnvelope, ShutdownEnvelope, SuccessfulDeliveryState,
};

pub const PROTOCOL_VERSION: u16 = 1;
pub const MANIFEST_VERSION: u16 = 1;
pub const ACTION_EXECUTION_CONTRACT_VERSION: &str = "action-executor-contract/1";
pub const ACTION_EXECUTOR_AUTHORIZATION_IDENTITY_VERSION: &str =
    "action-executor-authorization-identity/1";
