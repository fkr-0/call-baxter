use std::collections::HashSet;

use serde::{Deserialize, Serialize};

use crate::{MANIFEST_VERSION, PROTOCOL_VERSION, ProtocolDecodeError, ValidateProtocol};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ReplaySafety {
    PureReadOnly,
    LocallyIdempotent,
    ExternallyIdempotent,
    NonIdempotent,
    Unknown,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum SideEffectScope {
    None,
    Local,
    External,
    Unknown,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AuthorizationScope {
    SelectedRulePolicy,
    RuntimeLocal,
    RuntimeExternal,
    Unknown,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum IdempotencyClass {
    NotRequired,
    LocalDurableKey,
    ExternalDurableKey,
    Unsupported,
    Unknown,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum RetrySafety {
    Safe,
    Unsafe,
    Unknown,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum ActionExecutionContractVersion {
    #[serde(rename = "action-executor-contract/1")]
    V1,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ActionExecutionContract {
    pub version: ActionExecutionContractVersion,
    pub replay_safety: ReplaySafety,
    pub side_effect_scope: SideEffectScope,
    pub authorization_scope: AuthorizationScope,
    #[serde(rename = "idempotency")]
    pub idempotency_class: IdempotencyClass,
    pub retry_safety: RetrySafety,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum ActionExecutorAuthorizationIdentityVersion {
    #[serde(rename = "action-executor-authorization-identity/1")]
    V1,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ActionExecutorAuthorizationIdentity {
    pub version: ActionExecutorAuthorizationIdentityVersion,
    pub provider: String,
    pub subject: String,
}

impl ActionExecutorAuthorizationIdentity {
    fn validate(&self) -> Result<(), ProtocolDecodeError> {
        validate_non_empty("authorization_identity.provider", &self.provider)?;
        validate_non_empty("authorization_identity.subject", &self.subject)
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct IngressCapability {
    pub name: String,
    pub request_schema_version: String,
    pub event_schema_version: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PollerCapability {
    pub name: String,
    pub request_schema_version: String,
    pub event_schema_version: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub cursor_schema_version: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ActionCapability {
    pub name: String,
    pub args_schema_version: String,
    pub result_schema_version: String,
    pub execution_contract: ActionExecutionContract,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub authorization_identity: Option<ActionExecutorAuthorizationIdentity>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ConcurrencyMode {
    Serial,
    Multiplexed,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ConcurrencyModel {
    pub mode: ConcurrencyMode,
    pub max_in_flight: u32,
}

impl ConcurrencyModel {
    fn validate(&self) -> Result<(), ProtocolDecodeError> {
        if self.max_in_flight == 0 {
            return Err(ProtocolDecodeError::InvalidProtocol(
                "concurrency.max_in_flight must be greater than zero".into(),
            ));
        }
        if self.mode == ConcurrencyMode::Serial && self.max_in_flight != 1 {
            return Err(ProtocolDecodeError::InvalidProtocol(
                "serial helpers must declare concurrency.max_in_flight = 1".into(),
            ));
        }
        Ok(())
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct CapabilityManifest {
    pub protocol_version: u16,
    pub manifest_version: u16,
    pub helper_name: String,
    pub helper_version: String,
    pub concurrency: ConcurrencyModel,
    #[serde(default)]
    pub ingress: Vec<IngressCapability>,
    #[serde(default)]
    pub pollers: Vec<PollerCapability>,
    #[serde(default)]
    pub actions: Vec<ActionCapability>,
}

impl ValidateProtocol for CapabilityManifest {
    fn validate_protocol(&self) -> Result<(), ProtocolDecodeError> {
        validate_protocol_version(self.protocol_version)?;
        if self.manifest_version != MANIFEST_VERSION {
            return Err(ProtocolDecodeError::UnsupportedManifestVersion {
                actual: self.manifest_version,
                supported: MANIFEST_VERSION,
            });
        }

        validate_non_empty("helper_name", &self.helper_name)?;
        validate_non_empty("helper_version", &self.helper_version)?;
        self.concurrency.validate()?;

        validate_unique_capability_names(
            "ingress",
            self.ingress
                .iter()
                .map(|capability| capability.name.as_str()),
        )?;
        validate_unique_capability_names(
            "pollers",
            self.pollers
                .iter()
                .map(|capability| capability.name.as_str()),
        )?;
        validate_unique_capability_names(
            "actions",
            self.actions
                .iter()
                .map(|capability| capability.name.as_str()),
        )?;

        for capability in &self.ingress {
            validate_non_empty("ingress.name", &capability.name)?;
            validate_non_empty(
                "ingress.request_schema_version",
                &capability.request_schema_version,
            )?;
            validate_non_empty(
                "ingress.event_schema_version",
                &capability.event_schema_version,
            )?;
        }

        for capability in &self.pollers {
            validate_non_empty("poller.name", &capability.name)?;
            validate_non_empty(
                "poller.request_schema_version",
                &capability.request_schema_version,
            )?;
            validate_non_empty(
                "poller.event_schema_version",
                &capability.event_schema_version,
            )?;
            if let Some(cursor_schema_version) = &capability.cursor_schema_version {
                validate_non_empty("poller.cursor_schema_version", cursor_schema_version)?;
            }
        }

        for capability in &self.actions {
            validate_non_empty("action.name", &capability.name)?;
            validate_non_empty(
                "action.args_schema_version",
                &capability.args_schema_version,
            )?;
            validate_non_empty(
                "action.result_schema_version",
                &capability.result_schema_version,
            )?;
            if let Some(identity) = &capability.authorization_identity {
                identity.validate()?;
            }
        }

        Ok(())
    }
}

pub(crate) fn validate_protocol_version(version: u16) -> Result<(), ProtocolDecodeError> {
    if version != PROTOCOL_VERSION {
        return Err(ProtocolDecodeError::UnsupportedProtocolVersion {
            actual: version,
            supported: PROTOCOL_VERSION,
        });
    }
    Ok(())
}

pub(crate) fn validate_non_empty(field: &str, value: &str) -> Result<(), ProtocolDecodeError> {
    if value.trim().is_empty() {
        return Err(ProtocolDecodeError::InvalidProtocol(format!(
            "{field} must not be empty"
        )));
    }
    Ok(())
}

pub(crate) fn validate_sha256_digest(field: &str, value: &str) -> Result<(), ProtocolDecodeError> {
    if value.len() != 64
        || !value
            .bytes()
            .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
    {
        return Err(ProtocolDecodeError::InvalidProtocol(format!(
            "{field} must be a lowercase 64-character SHA-256 hex digest"
        )));
    }
    Ok(())
}

fn validate_unique_capability_names<'a>(
    kind: &str,
    names: impl Iterator<Item = &'a str>,
) -> Result<(), ProtocolDecodeError> {
    let mut seen = HashSet::new();
    for name in names {
        if !seen.insert(name) {
            return Err(ProtocolDecodeError::InvalidProtocol(format!(
                "duplicate {kind} capability name: {name}"
            )));
        }
    }
    Ok(())
}
