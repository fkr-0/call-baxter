use rust_baxter_plugin_protocol::{
    ActionCapability, ActionDeliveryReceipt, ActionExecutionContract,
    ActionExecutionContractVersion, ActionExecutorAuthorizationIdentity,
    ActionExecutorAuthorizationIdentityVersion, ActionRequest, ActionResponse, AuthorizationScope,
    CapabilityManifest, CapabilityRequest, CapabilityResponse, ConcurrencyMode, ConcurrencyModel,
    DEFAULT_PROTOCOL_LIMITS, DeliveryState, FailureResponse, HelperHello, HelperLifecycle,
    HelperLifecycleState, HelperMessage, HostMessage, IdempotencyClass, IngressCapability,
    ProtocolDecodeError, ProtocolError, ProtocolErrorClass, ProtocolLimits, ReplaySafety,
    RequestEnvelope, ResponseEnvelope, RetrySafety, SideEffectScope, SuccessfulDeliveryState,
    ValidateProtocol, decode_json_line, encode_json_line,
};
use serde_json::{Value, json};

fn digest() -> String {
    "a".repeat(64)
}

fn action_contract() -> ActionExecutionContract {
    ActionExecutionContract {
        version: ActionExecutionContractVersion::V1,
        replay_safety: ReplaySafety::ExternallyIdempotent,
        side_effect_scope: SideEffectScope::External,
        authorization_scope: AuthorizationScope::RuntimeExternal,
        idempotency_class: IdempotencyClass::ExternalDurableKey,
        retry_safety: RetrySafety::Safe,
    }
}

fn manifest() -> CapabilityManifest {
    CapabilityManifest {
        protocol_version: 1,
        manifest_version: 1,
        helper_name: "fixture-helper".into(),
        helper_version: "1.2.3".into(),
        concurrency: ConcurrencyModel {
            mode: ConcurrencyMode::Serial,
            max_in_flight: 1,
        },
        ingress: vec![IngressCapability {
            name: "telegram.normalize".into(),
            request_schema_version: "telegram-ingress/1".into(),
            event_schema_version: "call-baxter-event/1".into(),
        }],
        pollers: vec![],
        actions: vec![ActionCapability {
            name: "telegram.send_message".into(),
            args_schema_version: "telegram-send-message/1".into(),
            result_schema_version: "telegram-message-result/1".into(),
            execution_contract: action_contract(),
            authorization_identity: Some(ActionExecutorAuthorizationIdentity {
                version: ActionExecutorAuthorizationIdentityVersion::V1,
                provider: "telegram_bot".into(),
                subject: "bot:stable-non-secret-id".into(),
            }),
        }],
    }
}

fn action_request() -> RequestEnvelope {
    RequestEnvelope {
        protocol_version: 1,
        request_id: "req-001".into(),
        correlation_id: "corr-001".into(),
        manifest_digest: digest(),
        deadline_unix_ms: Some(1_800_000_000_000),
        request: CapabilityRequest::Action(ActionRequest {
            capability: "telegram.send_message".into(),
            mutation_id: "mutation-001".into(),
            idempotency_key: Some("provider-key-001".into()),
            args: json!({"chat_id": 7, "text": "hello"}),
        }),
    }
}

#[test]
fn request_and_response_round_trip() {
    let request = action_request();
    let encoded = encode_json_line(&request, &DEFAULT_PROTOCOL_LIMITS).unwrap();
    let decoded: RequestEnvelope = decode_json_line(&encoded, &DEFAULT_PROTOCOL_LIMITS).unwrap();
    assert_eq!(decoded, request);

    let response = ResponseEnvelope {
        protocol_version: 1,
        request_id: request.request_id,
        correlation_id: request.correlation_id,
        manifest_digest: request.manifest_digest,
        response: FailureResponse::Success(CapabilityResponse::Action(ActionResponse {
            result: json!({"message_id": 42}),
            delivery: ActionDeliveryReceipt {
                state: SuccessfulDeliveryState::Confirmed,
                external_reference: Some("telegram:42".into()),
            },
        })),
    };
    let encoded = encode_json_line(&response, &DEFAULT_PROTOCOL_LIMITS).unwrap();
    let decoded: ResponseEnvelope = decode_json_line(&encoded, &DEFAULT_PROTOCOL_LIMITS).unwrap();
    assert_eq!(decoded, response);
}

#[test]
fn manifest_and_lifecycle_round_trip() {
    let hello = HelperHello {
        protocol_version: 1,
        request_id: "hello-1".into(),
        correlation_id: "startup-1".into(),
        helper_instance_id: "pid-1234".into(),
        manifest_digest: digest(),
        manifest: manifest(),
    };
    let encoded = encode_json_line(&hello, &DEFAULT_PROTOCOL_LIMITS).unwrap();
    let decoded: HelperHello = decode_json_line(&encoded, &DEFAULT_PROTOCOL_LIMITS).unwrap();
    assert_eq!(decoded, hello);

    for state in [
        HelperLifecycleState::Ready,
        HelperLifecycleState::Draining,
        HelperLifecycleState::Unavailable,
    ] {
        let lifecycle = HelperLifecycle {
            protocol_version: 1,
            helper_instance_id: "pid-1234".into(),
            state,
            reason: (state != HelperLifecycleState::Ready).then(|| "operator transition".into()),
        };
        let encoded = encode_json_line(&lifecycle, &DEFAULT_PROTOCOL_LIMITS).unwrap();
        let decoded: HelperLifecycle =
            decode_json_line(&encoded, &DEFAULT_PROTOCOL_LIMITS).unwrap();
        assert_eq!(decoded, lifecycle);
    }
}

#[test]
fn directional_wire_messages_are_unambiguous() {
    let host_message = HostMessage::Request(action_request());
    let encoded = encode_json_line(&host_message, &DEFAULT_PROTOCOL_LIMITS).unwrap();
    let json: Value = serde_json::from_slice(&encoded[..encoded.len() - 1]).unwrap();
    assert_eq!(json["message_type"], "request");
    let decoded: HostMessage = decode_json_line(&encoded, &DEFAULT_PROTOCOL_LIMITS).unwrap();
    assert_eq!(decoded, host_message);

    let helper_message = HelperMessage::Lifecycle(HelperLifecycle {
        protocol_version: 1,
        helper_instance_id: "pid-1234".into(),
        state: HelperLifecycleState::Draining,
        reason: Some("planned shutdown".into()),
    });
    let encoded = encode_json_line(&helper_message, &DEFAULT_PROTOCOL_LIMITS).unwrap();
    let json: Value = serde_json::from_slice(&encoded[..encoded.len() - 1]).unwrap();
    assert_eq!(json["message_type"], "lifecycle");
    let decoded: HelperMessage = decode_json_line(&encoded, &DEFAULT_PROTOCOL_LIMITS).unwrap();
    assert_eq!(decoded, helper_message);
}

#[test]
fn rejects_unknown_fields_and_versions() {
    let mut value = serde_json::to_value(action_request()).unwrap();
    value["unexpected"] = json!(true);
    let mut raw = serde_json::to_vec(&value).unwrap();
    raw.push(b'\n');
    assert!(matches!(
        decode_json_line::<RequestEnvelope>(&raw, &DEFAULT_PROTOCOL_LIMITS),
        Err(ProtocolDecodeError::MalformedJson(_))
    ));

    let mut nested = serde_json::to_value(action_request()).unwrap();
    nested["request"]["payload"]["unexpected"] = json!(true);
    let mut raw = serde_json::to_vec(&nested).unwrap();
    raw.push(b'\n');
    assert!(matches!(
        decode_json_line::<RequestEnvelope>(&raw, &DEFAULT_PROTOCOL_LIMITS),
        Err(ProtocolDecodeError::MalformedJson(_))
    ));

    let mut value = serde_json::to_value(action_request()).unwrap();
    value["protocol_version"] = json!(99);
    let mut raw = serde_json::to_vec(&value).unwrap();
    raw.push(b'\n');
    assert_eq!(
        decode_json_line::<RequestEnvelope>(&raw, &DEFAULT_PROTOCOL_LIMITS),
        Err(ProtocolDecodeError::UnsupportedProtocolVersion {
            actual: 99,
            supported: 1,
        })
    );

    let mut manifest_value = serde_json::to_value(manifest()).unwrap();
    manifest_value["manifest_version"] = json!(2);
    let mut raw = serde_json::to_vec(&manifest_value).unwrap();
    raw.push(b'\n');
    assert_eq!(
        decode_json_line::<CapabilityManifest>(&raw, &DEFAULT_PROTOCOL_LIMITS),
        Err(ProtocolDecodeError::UnsupportedManifestVersion {
            actual: 2,
            supported: 1,
        })
    );
}

#[test]
fn rejects_malformed_and_oversized_frames() {
    assert_eq!(
        decode_json_line::<RequestEnvelope>(b"{}", &DEFAULT_PROTOCOL_LIMITS),
        Err(ProtocolDecodeError::MissingNewline)
    );
    assert!(matches!(
        decode_json_line::<RequestEnvelope>(b"{not-json}\n", &DEFAULT_PROTOCOL_LIMITS),
        Err(ProtocolDecodeError::MalformedJson(_))
    ));
    assert_eq!(
        decode_json_line::<RequestEnvelope>(b"\n", &DEFAULT_PROTOCOL_LIMITS),
        Err(ProtocolDecodeError::EmptyFrame)
    );

    let tiny_limits = ProtocolLimits {
        max_frame_bytes: 8,
        ..DEFAULT_PROTOCOL_LIMITS
    };
    assert!(matches!(
        decode_json_line::<RequestEnvelope>(b"{\"abcdefgh\":1}\n", &tiny_limits),
        Err(ProtocolDecodeError::FrameTooLarge { .. })
    ));
}

#[test]
fn execution_contract_serializes_with_python_compatible_field_values() {
    let value = serde_json::to_value(action_contract()).unwrap();
    assert_eq!(
        value,
        json!({
            "version": "action-executor-contract/1",
            "replay_safety": "externally_idempotent",
            "side_effect_scope": "external",
            "authorization_scope": "runtime_external",
            "idempotency": "external_durable_key",
            "retry_safety": "safe"
        })
    );

    let mut value = value;
    value["version"] = json!("action-executor-contract/2");
    assert!(serde_json::from_value::<ActionExecutionContract>(value).is_err());
}

#[test]
fn ambiguous_delivery_is_recovery_required_and_fail_closed() {
    let error = ProtocolError::recovery_required(
        "executor exited after mutation write; delivery is unknown",
        "recovery-001",
        "mutation-001",
    );
    let response = ResponseEnvelope {
        protocol_version: 1,
        request_id: "req-001".into(),
        correlation_id: "corr-001".into(),
        manifest_digest: digest(),
        response: FailureResponse::Error(error.clone()),
    };

    let encoded = encode_json_line(&response, &DEFAULT_PROTOCOL_LIMITS).unwrap();
    let decoded: ResponseEnvelope = decode_json_line(&encoded, &DEFAULT_PROTOCOL_LIMITS).unwrap();
    assert_eq!(decoded, response);
    assert_eq!(error.class, ProtocolErrorClass::RecoveryRequired);
    assert_eq!(error.delivery, DeliveryState::Ambiguous);
    assert_eq!(error.recovery.as_ref().unwrap().mutation_id, "mutation-001");

    let invalid = ProtocolError {
        class: ProtocolErrorClass::ExecutorFailure,
        message: "unknown delivery".into(),
        delivery: DeliveryState::Ambiguous,
        recovery: None,
    };
    let invalid_response = ResponseEnvelope {
        protocol_version: 1,
        request_id: "req-002".into(),
        correlation_id: "corr-002".into(),
        manifest_digest: digest(),
        response: FailureResponse::Error(invalid),
    };
    assert!(invalid_response.validate_protocol().is_err());
}

#[test]
fn malformed_action_envelope_without_mutation_identity_is_rejected() {
    let value = json!({
        "protocol_version": 1,
        "request_id": "req-1",
        "correlation_id": "corr-1",
        "manifest_digest": digest(),
        "request": {
            "kind": "action",
            "payload": {
                "capability": "telegram.send_message",
                "args": {}
            }
        }
    });
    let mut raw = serde_json::to_vec(&value).unwrap();
    raw.push(b'\n');
    assert!(matches!(
        decode_json_line::<RequestEnvelope>(&raw, &DEFAULT_PROTOCOL_LIMITS),
        Err(ProtocolDecodeError::MalformedJson(_))
    ));
}

#[test]
fn no_mutation_success_cannot_claim_external_reference() {
    let response = ResponseEnvelope {
        protocol_version: 1,
        request_id: "req-1".into(),
        correlation_id: "corr-1".into(),
        manifest_digest: digest(),
        response: FailureResponse::Success(CapabilityResponse::Action(ActionResponse {
            result: Value::Null,
            delivery: ActionDeliveryReceipt {
                state: SuccessfulDeliveryState::NoMutation,
                external_reference: Some("should-not-exist".into()),
            },
        })),
    };
    assert!(response.validate_protocol().is_err());
}
