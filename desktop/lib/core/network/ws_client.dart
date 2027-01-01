import 'dart:async';
import 'dart:convert';

import 'package:web_socket_channel/io.dart';
import 'package:web_socket_channel/web_socket_channel.dart';

import '../config/backend_config.dart';
import '../models/job.dart';

enum WsConnectionState {
  disconnected,
  connecting,
  connected,
  reconnecting,
  disposed,
}

sealed class WsServerMessage {
  const WsServerMessage();

  factory WsServerMessage.fromJson(Map<String, dynamic> json) {
    final type = json['type'];
    if (type is! String) {
      throw const FormatException('WebSocket message missing string "type".');
    }

    switch (type) {
      case 'connection.established':
        return const WsConnectionEstablished();
      case 'pong':
        return const WsPong();
      case 'error':
        final detail = json['detail'];
        return WsServerError(
          detail is String ? detail : 'Unknown WebSocket server error.',
        );
      default:
        if (type.startsWith('job.')) {
          return WsJobEventMessage(JobEvent.fromJson(json));
        }
        return WsUnknownMessage(type: type, raw: Map.unmodifiable(json));
    }
  }
}

class WsConnectionEstablished extends WsServerMessage {
  const WsConnectionEstablished();
}

class WsPong extends WsServerMessage {
  const WsPong();
}

class WsServerError extends WsServerMessage {
  const WsServerError(this.detail);
  final String detail;
}

class WsJobEventMessage extends WsServerMessage {
  const WsJobEventMessage(this.event);
  final JobEvent event;
}

class WsUnknownMessage extends WsServerMessage {
  const WsUnknownMessage({required this.type, required this.raw});
  final String type;
  final Map<String, dynamic> raw;
}

typedef WsChannelFactory = WebSocketChannel Function(
  Uri uri,
  Map<String, String> headers,
);

WebSocketChannel defaultWsChannelFactory(
  Uri uri,
  Map<String, String> headers,
) {
  return IOWebSocketChannel.connect(uri, headers: headers);
}

/// Lifecycle-managed WebSocket client for `/ws/events`.
///
/// Uses `Authorization: Bearer <token>` headers via `dart:io` and never logs
/// authentication headers.
class LoomaWsClient {
  LoomaWsClient({
    required BackendConfig config,
    WsChannelFactory channelFactory = defaultWsChannelFactory,
    int maxReconnectAttempts = 5,
    Duration baseReconnectDelay = const Duration(milliseconds: 500),
    Duration maxReconnectDelay = const Duration(seconds: 16),
    Duration pingInterval = const Duration(seconds: 25),
  }) : this._internal(
          config,
          channelFactory,
          maxReconnectAttempts: maxReconnectAttempts,
          baseReconnectDelay: baseReconnectDelay,
          maxReconnectDelay: maxReconnectDelay,
          pingInterval: pingInterval,
        );

  LoomaWsClient._internal(
    this._config,
    this._channelFactory, {
    required this.maxReconnectAttempts,
    required this.baseReconnectDelay,
    required this.maxReconnectDelay,
    required this.pingInterval,
  }) {
    _config.validate();
  }

  final BackendConfig _config;
  final WsChannelFactory _channelFactory;
  final int maxReconnectAttempts;
  final Duration baseReconnectDelay;
  final Duration maxReconnectDelay;
  final Duration pingInterval;

  final StreamController<WsConnectionState> _stateController =
      StreamController<WsConnectionState>.broadcast();
  final StreamController<WsServerMessage> _messageController =
      StreamController<WsServerMessage>.broadcast();
  final StreamController<Object> _errorController =
      StreamController<Object>.broadcast();

  WsConnectionState _state = WsConnectionState.disconnected;
  WebSocketChannel? _channel;
  StreamSubscription<dynamic>? _subscription;
  Timer? _reconnectTimer;
  Timer? _pingTimer;
  int _reconnectAttempts = 0;
  bool _manualDisconnect = false;
  bool _disposed = false;

  WsConnectionState get state => _state;
  Stream<WsConnectionState> get stateStream => _stateController.stream;
  Stream<WsServerMessage> get messages => _messageController.stream;
  Stream<Object> get errors => _errorController.stream;

  void _setState(WsConnectionState next) {
    if (_state == next || _disposed && next != WsConnectionState.disposed) {
      return;
    }
    _state = next;
    if (!_stateController.isClosed) {
      _stateController.add(next);
    }
  }

  Future<void> connect() async {
    if (_disposed) return;
    if (_state == WsConnectionState.connecting ||
        _state == WsConnectionState.connected) {
      return;
    }

    _manualDisconnect = false;
    _cancelReconnectTimer();
    _setState(WsConnectionState.connecting);

    final headers = <String, String>{};
    final token = _config.apiToken.trim();
    if (token.isNotEmpty) {
      headers['Authorization'] = 'Bearer $token';
    }

    try {
      final channel = _channelFactory(_config.wsEventsUri, headers);
      _channel = channel;
      await channel.ready;

      if (_disposed || _manualDisconnect || _channel != channel) {
        await channel.sink.close();
        return;
      }

      _reconnectAttempts = 0;
      _setState(WsConnectionState.connected);
      _startPingTimer();

      _subscription = channel.stream.listen(
        _handleIncoming,
        onError: (Object error, StackTrace stackTrace) {
          if (!_errorController.isClosed) {
            _errorController.add(error);
          }
          _handleDisconnect();
        },
        onDone: _handleDisconnect,
        cancelOnError: true,
      );
    } catch (error) {
      if (!_disposed && !_manualDisconnect && !_errorController.isClosed) {
        _errorController.add(error);
      }
      _handleDisconnect();
    }
  }

  void _handleIncoming(dynamic raw) {
    if (_disposed || raw is! String) return;
    try {
      final decoded = jsonDecode(raw);
      if (decoded is! Map<String, dynamic>) {
        if (!_errorController.isClosed) {
          _errorController.add(
            const FormatException('WebSocket payload must be a JSON object.'),
          );
        }
        return;
      }
      final message = WsServerMessage.fromJson(decoded);
      if (!_messageController.isClosed) {
        _messageController.add(message);
      }
    } catch (error) {
      if (!_errorController.isClosed) {
        _errorController.add(error);
      }
    }
  }

  void sendPing() {
    if (_disposed || _state != WsConnectionState.connected) {
      return;
    }
    _channel?.sink.add(jsonEncode(const {'type': 'ping'}));
  }

  void _startPingTimer() {
    _pingTimer?.cancel();
    if (pingInterval <= Duration.zero) return;
    _pingTimer = Timer.periodic(pingInterval, (_) => sendPing());
  }

  void _cancelReconnectTimer() {
    _reconnectTimer?.cancel();
    _reconnectTimer = null;
  }

  Future<void> _cleanupActiveConnection() async {
    _pingTimer?.cancel();
    _pingTimer = null;
    final sub = _subscription;
    _subscription = null;
    await sub?.cancel();
    final channel = _channel;
    _channel = null;
    try {
      await channel?.sink.close();
    } catch (_) {
      // Best-effort sink close.
    }
  }

  void _handleDisconnect() {
    final closeCode = _channel?.closeCode;
    unawaited(_cleanupActiveConnection());
    if (_disposed) {
      _setState(WsConnectionState.disposed);
      return;
    }
    if (_manualDisconnect) {
      _setState(WsConnectionState.disconnected);
      return;
    }
    if (closeCode == 1008) {
      _setState(WsConnectionState.disconnected);
      return;
    }
    if (_reconnectAttempts >= maxReconnectAttempts) {
      _setState(WsConnectionState.disconnected);
      return;
    }

    _cancelReconnectTimer();
    final delay = _computeBackoff(_reconnectAttempts);
    _reconnectAttempts += 1;
    _setState(WsConnectionState.reconnecting);
    _reconnectTimer = Timer(delay, () {
      if (_disposed || _manualDisconnect) return;
      unawaited(connect());
    });
  }

  Duration _computeBackoff(int attempt) {
    final multiplier = 1 << attempt.clamp(0, 10);
    final rawMs = baseReconnectDelay.inMilliseconds * multiplier;
    final cappedMs = rawMs.clamp(0, maxReconnectDelay.inMilliseconds);
    return Duration(milliseconds: cappedMs);
  }

  Future<void> disconnect() async {
    _manualDisconnect = true;
    _cancelReconnectTimer();
    await _cleanupActiveConnection();
    if (!_disposed) {
      _setState(WsConnectionState.disconnected);
    }
  }

  Future<void> dispose() async {
    if (_disposed) return;
    _disposed = true;
    _manualDisconnect = true;
    _cancelReconnectTimer();
    _setState(WsConnectionState.disposed);
    await _cleanupActiveConnection();
    await _stateController.close();
    await _messageController.close();
    await _errorController.close();
  }
}
