use serde::{Deserialize, Serialize, de::DeserializeOwned};

use crate::ProtocolDecodeError;

pub const DEFAULT_MAX_FRAME_BYTES: u32 = 1024 * 1024;
pub const DEFAULT_MAX_IN_FLIGHT_REQUESTS: u32 = 32;
pub const DEFAULT_MAX_PENDING_RESPONSES: u32 = 64;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum BackpressurePolicy {
    RejectBeforeWrite,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ProtocolLimits {
    pub max_frame_bytes: u32,
    pub max_in_flight_requests: u32,
    pub max_pending_responses: u32,
    pub backpressure_policy: BackpressurePolicy,
}

pub const DEFAULT_PROTOCOL_LIMITS: ProtocolLimits = ProtocolLimits {
    max_frame_bytes: DEFAULT_MAX_FRAME_BYTES,
    max_in_flight_requests: DEFAULT_MAX_IN_FLIGHT_REQUESTS,
    max_pending_responses: DEFAULT_MAX_PENDING_RESPONSES,
    backpressure_policy: BackpressurePolicy::RejectBeforeWrite,
};

impl Default for ProtocolLimits {
    fn default() -> Self {
        DEFAULT_PROTOCOL_LIMITS
    }
}

impl ProtocolLimits {
    pub fn validate(&self) -> Result<(), ProtocolDecodeError> {
        if self.max_frame_bytes == 0 {
            return Err(ProtocolDecodeError::InvalidProtocol(
                "max_frame_bytes must be greater than zero".into(),
            ));
        }
        if self.max_in_flight_requests == 0 {
            return Err(ProtocolDecodeError::InvalidProtocol(
                "max_in_flight_requests must be greater than zero".into(),
            ));
        }
        if self.max_pending_responses < self.max_in_flight_requests {
            return Err(ProtocolDecodeError::InvalidProtocol(
                "max_pending_responses must be at least max_in_flight_requests".into(),
            ));
        }
        Ok(())
    }
}

pub trait ValidateProtocol {
    fn validate_protocol(&self) -> Result<(), ProtocolDecodeError>;
}

pub fn encode_json_line<T>(
    value: &T,
    limits: &ProtocolLimits,
) -> Result<Vec<u8>, ProtocolDecodeError>
where
    T: Serialize + ValidateProtocol,
{
    limits.validate()?;
    value.validate_protocol()?;

    let mut payload = serde_json::to_vec(value)
        .map_err(|error| ProtocolDecodeError::MalformedJson(error.to_string()))?;
    let max = limits.max_frame_bytes as usize;
    if payload.len() > max {
        return Err(ProtocolDecodeError::FrameTooLarge {
            actual: payload.len(),
            max,
        });
    }
    payload.push(b'\n');
    Ok(payload)
}

pub fn decode_json_line<T>(frame: &[u8], limits: &ProtocolLimits) -> Result<T, ProtocolDecodeError>
where
    T: DeserializeOwned + ValidateProtocol,
{
    limits.validate()?;

    if frame.last() != Some(&b'\n') {
        return Err(ProtocolDecodeError::MissingNewline);
    }

    let payload = &frame[..frame.len() - 1];
    if payload.is_empty() {
        return Err(ProtocolDecodeError::EmptyFrame);
    }
    if payload.contains(&b'\n') {
        return Err(ProtocolDecodeError::EmbeddedNewline);
    }

    let max = limits.max_frame_bytes as usize;
    if payload.len() > max {
        return Err(ProtocolDecodeError::FrameTooLarge {
            actual: payload.len(),
            max,
        });
    }

    std::str::from_utf8(payload)
        .map_err(|error| ProtocolDecodeError::InvalidUtf8(error.to_string()))?;

    let value = serde_json::from_slice::<T>(payload)
        .map_err(|error| ProtocolDecodeError::MalformedJson(error.to_string()))?;
    value.validate_protocol()?;
    Ok(value)
}
