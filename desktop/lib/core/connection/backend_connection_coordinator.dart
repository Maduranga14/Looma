import 'dart:async';

import '../errors/api_exception.dart';
import '../models/health_status.dart';
import '../network/api_client.dart';
import '../network/ws_client.dart';
import 'backend_connection_state.dart';

/// Coordinates REST readiness checks (/health, /api/v1/capabilities) and
/// authenticated WebSocket (/ws/events) lifecycle without duplicating clients.
class BackendConnectionCoordinator {
  BackendConnectionCoordinator({
    required LoomaApiClient apiClient,
    required LoomaWsClient wsClient,
    required void Function(BackendConnectionState state) onStateChanged,
  }) : this._internal(apiClient, wsClient, onStateChanged);

  BackendConnectionCoordinator._internal(
    this._apiClient,
    this._wsClient,
    this._onStateChanged,
  );

  final LoomaApiClient _apiClient;
  final LoomaWsClient _wsClient;
  final void Function(BackendConnectionState state) _onStateChanged;

  BackendConnectionState _state = const BackendConnectionState();
  StreamSubscription<WsConnectionState>? _wsStateSub;
  bool _isConnecting = false;
  bool _manualDisconnect = false;
  bool _disposed = false;
  HealthStatus? _lastHealth;
  Capabilities? _lastCapabilities;

  BackendConnectionState get state => _state;

  void _emit(BackendConnectionState next) {
    if (_disposed) return;
    if (_state == next) return;
    _state = next;
    _onStateChanged(next);
  }

  void _ensureWsSubscription() {
    _wsStateSub ??= _wsClient.stateStream.listen(_handleWsState);
  }

  void _handleWsState(WsConnectionState wsState) {
    if (_disposed || _isConnecting) return;

    switch (wsState) {
      case WsConnectionState.connected:
        _emit(
          BackendConnectionState(
            status: BackendConnectionStatus.connected,
            health: _lastHealth,
            capabilities: _lastCapabilities,
            lastConnectedAt: DateTime.now().toUtc(),
          ),
        );
      case WsConnectionState.reconnecting:
        _emit(
          _state.copyWith(
            status: BackendConnectionStatus.reconnecting,
            message: 'Reconnecting to event stream...',
          ),
        );
      case WsConnectionState.connecting:
        break;
      case WsConnectionState.disconnected:
        if (_manualDisconnect) {
          _emit(const BackendConnectionState());
        } else if (_state.status == BackendConnectionStatus.connected ||
            _state.status == BackendConnectionStatus.reconnecting) {
          _emit(
            _state.copyWith(
              status: BackendConnectionStatus.backendUnavailable,
              message: 'Event stream disconnected.',
            ),
          );
        }
      case WsConnectionState.disposed:
        _emit(const BackendConnectionState());
    }
  }

  /// Connects to the local backend:
  /// 1. Checks `GET /health`
  /// 2. Verifies authenticated readiness via `GET /api/v1/capabilities`
  /// 3. Establishes authenticated WebSocket `/ws/events`
  Future<void> connect() async {
    if (_disposed || _isConnecting) return;
    if (_state.status == BackendConnectionStatus.connected) return;

    _isConnecting = true;
    _manualDisconnect = false;
    _emit(
      const BackendConnectionState(
        status: BackendConnectionStatus.connecting,
        message: 'Checking backend health...',
      ),
    );

    try {
      final health = await _apiClient.getHealth();
      if (_disposed || _manualDisconnect) return;

      if (!health.isOk) {
        _emit(
          BackendConnectionState(
            status: BackendConnectionStatus.backendUnavailable,
            health: health,
            message: 'Backend schema is not ready (${health.schemaStatus}).',
          ),
        );
        return;
      }

      _lastHealth = health;
      final capabilities = await _apiClient.getCapabilities();
      if (_disposed || _manualDisconnect) return;
      _lastCapabilities = capabilities;

      _ensureWsSubscription();
      await _wsClient.connect();
      if (_disposed || _manualDisconnect) return;

      switch (_wsClient.state) {
        case WsConnectionState.connected:
          _emit(
            BackendConnectionState(
              status: BackendConnectionStatus.connected,
              health: health,
              capabilities: capabilities,
              lastConnectedAt: DateTime.now().toUtc(),
            ),
          );
        case WsConnectionState.reconnecting:
          _emit(
            BackendConnectionState(
              status: BackendConnectionStatus.reconnecting,
              health: health,
              capabilities: capabilities,
              message: 'WebSocket connection lost; reconnecting...',
            ),
          );
        case WsConnectionState.connecting:
        case WsConnectionState.disconnected:
        case WsConnectionState.disposed:
          _emit(
            BackendConnectionState(
              status: BackendConnectionStatus.error,
              health: health,
              capabilities: capabilities,
              message: 'Unable to establish WebSocket event stream.',
            ),
          );
      }
    } on ApiException catch (exc) {
      if (_disposed || _manualDisconnect) return;
      if (exc.isUnauthorized) {
        _emit(
          BackendConnectionState(
            status: BackendConnectionStatus.authenticationFailed,
            health: _lastHealth,
            message: exc.message,
          ),
        );
      } else if (exc.isNetworkError ||
          exc.kind == ApiErrorKind.serviceUnavailable) {
        _emit(
          BackendConnectionState(
            status: BackendConnectionStatus.backendUnavailable,
            message: exc.message,
          ),
        );
      } else {
        _emit(
          BackendConnectionState(
            status: BackendConnectionStatus.error,
            message: exc.message,
          ),
        );
      }
    } catch (_) {
      if (_disposed || _manualDisconnect) return;
      _emit(
        const BackendConnectionState(
          status: BackendConnectionStatus.error,
          message: 'Unexpected error connecting to backend.',
        ),
      );
    } finally {
      _isConnecting = false;
    }
  }

  Future<void> disconnect() async {
    if (_disposed) return;
    _manualDisconnect = true;
    _lastHealth = null;
    _lastCapabilities = null;
    await _wsClient.disconnect();
    _emit(const BackendConnectionState());
  }

  Future<void> dispose() async {
    if (_disposed) return;
    _disposed = true;
    _manualDisconnect = true;
    final sub = _wsStateSub;
    _wsStateSub = null;
    await sub?.cancel();
  }
}
