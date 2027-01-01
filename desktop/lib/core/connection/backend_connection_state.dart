import '../models/health_status.dart';

enum BackendConnectionStatus {
  disconnected,
  connecting,
  connected,
  reconnecting,
  authenticationFailed,
  backendUnavailable,
  error,
}

/// Immutable application-level backend connection state.
///
/// Never stores or exposes API tokens.
class BackendConnectionState {
  const BackendConnectionState({
    this.status = BackendConnectionStatus.disconnected,
    this.health,
    this.capabilities,
    this.message,
    this.lastConnectedAt,
  });

  final BackendConnectionStatus status;
  final HealthStatus? health;
  final Capabilities? capabilities;
  final String? message;
  final DateTime? lastConnectedAt;

  bool get isConnected => status == BackendConnectionStatus.connected;

  bool get isBusy =>
      status == BackendConnectionStatus.connecting ||
      status == BackendConnectionStatus.reconnecting;

  String get label {
    switch (status) {
      case BackendConnectionStatus.disconnected:
        return 'Disconnected';
      case BackendConnectionStatus.connecting:
        return 'Connecting';
      case BackendConnectionStatus.connected:
        return 'Connected';
      case BackendConnectionStatus.reconnecting:
        return 'Reconnecting';
      case BackendConnectionStatus.authenticationFailed:
        return 'Authentication failed';
      case BackendConnectionStatus.backendUnavailable:
        return 'Backend unavailable';
      case BackendConnectionStatus.error:
        return 'Connection error';
    }
  }

  BackendConnectionState copyWith({
    BackendConnectionStatus? status,
    HealthStatus? health,
    Capabilities? capabilities,
    String? message,
    DateTime? lastConnectedAt,
    bool clearMessage = false,
    bool clearDetails = false,
  }) {
    return BackendConnectionState(
      status: status ?? this.status,
      health: clearDetails ? null : (health ?? this.health),
      capabilities: clearDetails ? null : (capabilities ?? this.capabilities),
      message: clearMessage ? null : (message ?? this.message),
      lastConnectedAt:
          clearDetails ? null : (lastConnectedAt ?? this.lastConnectedAt),
    );
  }

  @override
  bool operator ==(Object other) {
    if (identical(this, other)) return true;
    return other is BackendConnectionState &&
        other.status == status &&
        other.health == health &&
        other.capabilities == capabilities &&
        other.message == message &&
        other.lastConnectedAt == lastConnectedAt;
  }

  @override
  int get hashCode =>
      Object.hash(status, health, capabilities, message, lastConnectedAt);
}
