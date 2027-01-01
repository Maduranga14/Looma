import 'dart:async';
import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:web_socket_channel/web_socket_channel.dart';

import 'package:looma_desktop/core/config/backend_config.dart';
import 'package:looma_desktop/core/models/job.dart';
import 'package:looma_desktop/core/network/ws_client.dart';

class _FakeWebSocketSink implements WebSocketSink {
  _FakeWebSocketSink(this._controller, this._onClose);

  final StreamController<dynamic> _controller;
  final Future<void> Function() _onClose;

  @override
  void add(dynamic data) => _controller.add(data);

  @override
  void addError(Object error, [StackTrace? stackTrace]) =>
      _controller.addError(error, stackTrace);

  @override
  Future<dynamic> addStream(Stream<dynamic> stream) =>
      _controller.addStream(stream);

  @override
  Future<dynamic> close([int? closeCode, String? closeReason]) async {
    await _onClose();
    if (!_controller.isClosed) {
      await _controller.close();
    }
  }

  @override
  Future<dynamic> get done => _controller.done;
}

class _FakeWebSocketChannel implements WebSocketChannel {
  _FakeWebSocketChannel({Future<void>? readyFuture})
      : _ready = readyFuture ?? Future<void>.value() {
    _sink = _FakeWebSocketSink(_outgoingController, () async {
      if (!_incomingController.isClosed) {
        await _incomingController.close();
      }
    });
  }

  final StreamController<dynamic> _incomingController =
      StreamController<dynamic>.broadcast();
  final StreamController<dynamic> _outgoingController =
      StreamController<dynamic>.broadcast();
  final Future<void> _ready;
  late final _FakeWebSocketSink _sink;

  Stream<dynamic> get outgoing => _outgoingController.stream;

  void pushServerMessage(Map<String, dynamic> payload) {
    if (!_incomingController.isClosed) {
      _incomingController.add(jsonEncode(payload));
    }
  }

  void pushRaw(dynamic raw) {
    if (!_incomingController.isClosed) {
      _incomingController.add(raw);
    }
  }

  Future<void> simulateServerClose({int? closeCode}) async {
    _closeCode = closeCode;
    await _incomingController.close();
  }

  int? _closeCode;

  @override
  int? get closeCode => _closeCode;

  @override
  String? get closeReason => null;

  @override
  String? get protocol => null;

  @override
  Future<void> get ready => _ready;

  @override
  WebSocketSink get sink => _sink;

  @override
  Stream<dynamic> get stream => _incomingController.stream;

  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

void main() {
  test('WsClient sends Authorization header, parses messages, and handles malformed JSON', () async {
    final channels = <_FakeWebSocketChannel>[];
    final capturedHeaders = <Map<String, String>>[];

    final client = LoomaWsClient(
      config: BackendConfig(apiToken: 'ws-secret-token'),
      pingInterval: Duration.zero,
      channelFactory: (uri, headers) {
        expect(uri.toString(), 'ws://127.0.0.1:8000/ws/events');
        capturedHeaders.add(headers);
        final ch = _FakeWebSocketChannel();
        channels.add(ch);
        return ch;
      },
    );
    addTearDown(client.dispose);

    final states = <WsConnectionState>[];
    final messages = <WsServerMessage>[];
    final errors = <Object>[];
    client.stateStream.listen(states.add);
    client.messages.listen(messages.add);
    client.errors.listen(errors.add);

    await client.connect();
    // Duplicate connect while already connected is a no-op.
    await client.connect();

    expect(channels, hasLength(1));
    expect(capturedHeaders.single['Authorization'], 'Bearer ws-secret-token');
    expect(client.state, WsConnectionState.connected);

    final outgoingFuture = channels.single.outgoing.first;
    client.sendPing();
    expect(jsonDecode(await outgoingFuture as String), {'type': 'ping'});

    channels.single.pushServerMessage({'type': 'connection.established'});
    channels.single.pushServerMessage({'type': 'pong'});
    channels.single.pushServerMessage({'type': 'error', 'detail': 'Unsupported'});
    channels.single.pushServerMessage({
      'type': 'job.progress',
      'job_id': 'j1',
      'project_id': 'p1',
      'status': 'running',
      'stage': 'rendering',
      'progress': 60,
      'timestamp': '2027-01-01T10:00:00Z',
    });
    channels.single.pushRaw('{not-valid-json');
    channels.single.pushRaw('[1, 2, 3]');

    await Future<void>.delayed(Duration.zero);

    expect(messages, hasLength(4));
    expect(messages[0], isA<WsConnectionEstablished>());
    expect(messages[1], isA<WsPong>());
    expect(messages[2], isA<WsServerError>());
    expect(
      (messages[3] as WsJobEventMessage).event.type,
      JobEventType.jobProgress,
    );
    expect(errors, hasLength(2));
  });

  test('WsClient reconnects with bounded backoff and stops on dispose', () async {
    var failConnect = false;
    final channels = <_FakeWebSocketChannel>[];
    final client = LoomaWsClient(
      config: BackendConfig(apiToken: ''),
      maxReconnectAttempts: 2,
      baseReconnectDelay: const Duration(milliseconds: 10),
      maxReconnectDelay: const Duration(milliseconds: 20),
      pingInterval: Duration.zero,
      channelFactory: (uri, headers) {
        expect(headers.containsKey('Authorization'), isFalse);
        final ch = _FakeWebSocketChannel(
          readyFuture: failConnect
              ? Future<void>.error(Exception('connection refused'))
              : Future<void>.value(),
        );
        channels.add(ch);
        return ch;
      },
    );

    await client.connect();
    expect(channels, hasLength(1));
    expect(client.state, WsConnectionState.connected);

    // Unexpected server close triggers a reconnect.
    await channels[0].simulateServerClose();
    await Future<void>.delayed(const Duration(milliseconds: 40));
    expect(channels, hasLength(2));
    expect(client.state, WsConnectionState.connected);

    // Subsequent failing reconnects stop after maxReconnectAttempts (2).
    failConnect = true;
    await channels[1].simulateServerClose();
    await Future<void>.delayed(const Duration(milliseconds: 80));
    expect(channels, hasLength(4)); // 2 failed retries after channels[1]
    expect(client.state, WsConnectionState.disconnected);

    // Explicit dispose prevents any future connect or reconnect.
    await client.dispose();
    expect(client.state, WsConnectionState.disposed);
    await client.connect();
    expect(channels, hasLength(4));
  });

  test('WsClient suppresses spurious errors on disconnect/dispose during pending ready', () async {
    final ready1 = Completer<void>();
    final client1 = LoomaWsClient(
      config: BackendConfig(apiToken: 'tok'),
      pingInterval: Duration.zero,
      channelFactory: (uri, headers) =>
          _FakeWebSocketChannel(readyFuture: ready1.future),
    );
    final errors1 = <Object>[];
    client1.errors.listen(errors1.add);

    final connectFuture1 = client1.connect();
    await client1.disconnect();
    ready1.completeError(Exception('socket closed during handshake'));
    await connectFuture1;

    expect(errors1, isEmpty);
    expect(client1.state, WsConnectionState.disconnected);
    await client1.dispose();

    final ready2 = Completer<void>();
    final client2 = LoomaWsClient(
      config: BackendConfig(apiToken: 'tok'),
      pingInterval: Duration.zero,
      channelFactory: (uri, headers) =>
          _FakeWebSocketChannel(readyFuture: ready2.future),
    );
    final errors2 = <Object>[];
    client2.errors.listen(errors2.add);

    final connectFuture2 = client2.connect();
    await client2.dispose();
    ready2.completeError(Exception('disposed during handshake'));
    await connectFuture2;

    expect(errors2, isEmpty);
    expect(client2.state, WsConnectionState.disposed);
  });

  test('WsClient does not reconnect after close code 1008 and sends periodic pings', () async {
    final channels = <_FakeWebSocketChannel>[];
    final client = LoomaWsClient(
      config: BackendConfig(apiToken: 'bad-token'),
      maxReconnectAttempts: 3,
      baseReconnectDelay: const Duration(milliseconds: 10),
      pingInterval: const Duration(milliseconds: 15),
      channelFactory: (uri, headers) {
        final ch = _FakeWebSocketChannel();
        channels.add(ch);
        return ch;
      },
    );

    await client.connect();
    expect(channels, hasLength(1));

    // Periodic pingInterval sends a ping message.
    final pingPayload = await channels[0].outgoing.first;
    expect(jsonDecode(pingPayload as String), {'type': 'ping'});

    // Close code 1008 (policy/auth violation) must not trigger reconnect.
    await channels[0].simulateServerClose(closeCode: 1008);
    await Future<void>.delayed(const Duration(milliseconds: 40));
    expect(channels, hasLength(1));
    expect(client.state, WsConnectionState.disconnected);

    await client.dispose();
    expect(client.state, WsConnectionState.disposed);
  });
}
