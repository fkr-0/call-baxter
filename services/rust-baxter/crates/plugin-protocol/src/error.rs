use thiserror::Error;

#[derive(Debug, Clone, PartialEq, Eq, Error)]
pub enum ProtocolDecodeError {
    #[error("protocol frame must end with LF")]
    MissingNewline,
    #[error("protocol frame payload is empty")]
    EmptyFrame,
    #[error("protocol frame contains an embedded LF")]
    EmbeddedNewline,
    #[error("protocol frame is {actual} bytes, limit is {max} bytes")]
    FrameTooLarge { actual: usize, max: usize },
    #[error("protocol frame is not valid UTF-8: {0}")]
    InvalidUtf8(String),
    #[error("malformed protocol JSON: {0}")]
    MalformedJson(String),
    #[error("unsupported protocol version {actual}; supported version is {supported}")]
    UnsupportedProtocolVersion { actual: u16, supported: u16 },
    #[error("unsupported manifest version {actual}; supported version is {supported}")]
    UnsupportedManifestVersion { actual: u16, supported: u16 },
    #[error("invalid protocol object: {0}")]
    InvalidProtocol(String),
}
