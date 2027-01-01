import 'dart:async';
import 'dart:convert';
import 'dart:typed_data';

import 'package:dio/dio.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:web_socket_channel/web_socket_channel.dart';

import 'package:looma_desktop/core/config/backend_config.dart';
import 'package:looma_desktop/core/connection/backend_connection_coordinator.dart';
import 'package:looma_desktop/core/connection/backend_connection_state.dart';
import 'package:looma_desktop/core/connection/connection_providers.dart';
import 'package:looma_desktop/core/network/api_client.dart';
import 'package:looma_desktop/core/network/network_providers.dart';
import 'package:looma_desktop/core/network/ws_client.dart';

typedef _HttpHandler = Future<ResponseBody> Function(RequestOptions options);

class _FakeHttpAdapter implements HttpClientAdapter {
  _FakeHttpAdapter(this.handler);

  final _HttpHandler handler;
  final List<String> requestedPaths = [];

  @override
  void close({bool force = false}) {}

  @override
  Future<ResponseBody> fetch(
    RequestOptions options,
    Stream<Uint8List>? requestStream,
    Future<void>? cancelFuture,
  ) {
    requestedPaths.add(options.path);
    return handler(options);
  }
}

class _FakeSink implements WebSocketSink {
  _FakeSink(this._onClose);

  final Future<void> Function() _onClose;

  @override
  void add(dynamic data) {}

  @override
  void addError(Object error, [StackTrace? stackTrace]) {}

  @override
  Future<dynamic> addStream(Stream<dynamic> stream) async {}

  @override
  Future<dynamic> close([int? closeCode, String? closeReason]) => _onClose();

  @override
  Future<dynamic> get done => Future<void>.value();
}

class _FakeChannel implements WebSocketChannel {
  _FakeChannel({Future<void>? readyFuture})
      : _ready = readyFuture ?? Future<void>.value() {
    _sink = _FakeSink(() async {
      if (!_incoming.isClosed) await _incoming.close();
    });
  }

  final StreamController<dynamic> _incoming =
      StreamController<dynamic>.broadcast();
  final Future<void> _ready;
  late final _FakeSink _sink;
  int? _closeCode;

  Future<void> simulateClose({int? closeCode}) async {
    _closeCode = closeCode;
    if (!_incoming.isClosed) await _incoming.close();
  }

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
  Stream<dynamic> get stream => _incoming.stream;

  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

ResponseBody _json(int status, Object body) => ResponseBody.fromString(
      jsonEncode(body),
      status,
      headers: {
        Headers.contentTypeHeader: [Headers.jsonContentType],
      },
    );

Map<String, dynamic> _okHealthJson() => {
      'status': 'ok',
      'app_name': 'Looma Backend',
      'version': '0.1.0',
      'database': 'ok',
      'schema_status': 'ready',
    };

Map<String, dynamic> _okCapsJson() => {
      'platform': 'win32',
      'python_version': '3.14.5',
      'ffmpeg_available': true,
      'ffprobe_available': true,
      'ffmpeg_path': 'C:/ffmpeg/ffmpeg.exe',
      'ffprobe_path': 'C:/ffmpeg/ffprobe.exe',
    };

void main() {
  test('Successful health, capabilities, and WebSocket connection', () async {
    final cfg = BackendConfig(apiToken: 'tok');
    final adapter = _FakeHttpAdapter((opt) async {
      if (opt.path == '/health') return _json(200, _okHealthJson());
      if (opt.path == '/api/v1/capabilities') return _json(200, _okCapsJson());
      return _json(404, {'detail': 'Not found'});
    });
    final dio = createBackendDio(cfg)..httpClientAdapter = adapter;
    final apiClient = LoomaApiClient(dio: dio, config: cfg);
    final wsClient = LoomaWsClient(
      config: cfg,
      pingInterval: Duration.zero,
      channelFactory: (_, _) => _FakeChannel(),
    );

    final states = <BackendConnectionState>[];
    final coordinator = BackendConnectionCoordinator(
      apiClient: apiClient,
      wsClient: wsClient,
      onStateChanged: states.add,
    );
    addTearDown(() async {
      await coordinator.dispose();
      await wsClient.dispose();
      dio.close(force: true);
    });

    await coordinator.connect();

    expect(states.map((s) => s.status).toList(), [
      BackendConnectionStatus.connecting,
      BackendConnectionStatus.connected,
    ]);
    expect(coordinator.state.isConnected, isTrue);
    expect(coordinator.state.health?.isOk, isTrue);
    expect(coordinator.state.capabilities?.ffmpegAvailable, isTrue);
    expect(coordinator.state.lastConnectedAt, isNotNull);
  });

  test('Health endpoint unavailable or degraded stops before capabilities', () async {
    final cfg = BackendConfig(apiToken: 'tok');
    final adapter = _FakeHttpAdapter((opt) async {
      if (opt.path == '/health') {
        return _json(503, {
          'status': 'degraded',
          'app_name': 'Looma Backend',
          'version': '0.1.0',
          'database': 'ok',
          'schema_status': 'uninitialized',
        });
      }
      return _json(200, _okCapsJson());
    });
    final dio = createBackendDio(cfg)..httpClientAdapter = adapter;
    final apiClient = LoomaApiClient(dio: dio, config: cfg);
    final wsClient = LoomaWsClient(
      config: cfg,
      pingInterval: Duration.zero,
      channelFactory: (_, _) => _FakeChannel(),
    );

    final coordinator = BackendConnectionCoordinator(
      apiClient: apiClient,
      wsClient: wsClient,
      onStateChanged: (_) {},
    );
    addTearDown(() async {
      await coordinator.dispose();
      await wsClient.dispose();
      dio.close(force: true);
    });

    await coordinator.connect();

    expect(
      coordinator.state.status,
      BackendConnectionStatus.backendUnavailable,
    );
    expect(adapter.requestedPaths, ['/health']);
    expect(wsClient.state, WsConnectionState.disconnected);
  });

  test('Authenticated capabilities 401 maps to authenticationFailed', () async {
    final cfg = BackendConfig(apiToken: 'bad-tok');
    final adapter = _FakeHttpAdapter((opt) async {
      if (opt.path == '/health') return _json(200, _okHealthJson());
      return _json(401, {'detail': 'Invalid or missing API token.'});
    });
    final dio = createBackendDio(cfg)..httpClientAdapter = adapter;
    final apiClient = LoomaApiClient(dio: dio, config: cfg);
    final wsClient = LoomaWsClient(
      config: cfg,
      pingInterval: Duration.zero,
      channelFactory: (_, _) => _FakeChannel(),
    );

    final coordinator = BackendConnectionCoordinator(
      apiClient: apiClient,
      wsClient: wsClient,
      onStateChanged: (_) {},
    );
    addTearDown(() async {
      await coordinator.dispose();
      await wsClient.dispose();
      dio.close(force: true);
    });

    await coordinator.connect();

    expect(
      coordinator.state.status,
      BackendConnectionStatus.authenticationFailed,
    );
    expect(wsClient.state, WsConnectionState.disconnected);
  });

  test('WS failure after REST readiness, unexpected disconnect, and reconnect', () async {
    final cfg = BackendConfig(apiToken: 'tok');
    final adapter = _FakeHttpAdapter((opt) async {
      if (opt.path == '/health') return _json(200, _okHealthJson());
      return _json(200, _okCapsJson());
    });
    final dio = createBackendDio(cfg)..httpClientAdapter = adapter;
    final apiClient = LoomaApiClient(dio: dio, config: cfg);

    var failWs = true;
    final channels = <_FakeChannel>[];
    final wsClient = LoomaWsClient(
      config: cfg,
      maxReconnectAttempts: 1,
      baseReconnectDelay: const Duration(milliseconds: 10),
      pingInterval: Duration.zero,
      channelFactory: (_, _) {
        final ch = _FakeChannel(
          readyFuture: failWs
              ? Future<void>.error(Exception('ws failed'))
              : Future<void>.value(),
        );
        channels.add(ch);
        return ch;
      },
    );

    final coordinator = BackendConnectionCoordinator(
      apiClient: apiClient,
      wsClient: wsClient,
      onStateChanged: (_) {},
    );
    addTearDown(() async {
      await coordinator.dispose();
      await wsClient.dispose();
      dio.close(force: true);
    });

    // WS fails after REST succeeds -> enters reconnecting.
    await coordinator.connect();
    expect(coordinator.state.status, BackendConnectionStatus.reconnecting);

    // Next reconnect succeeds -> transitions to connected.
    failWs = false;
    await Future<void>.delayed(const Duration(milliseconds: 40));
    expect(coordinator.state.status, BackendConnectionStatus.connected);

    // Unexpected disconnect with failing reconnect -> backendUnavailable.
    failWs = true;
    await channels.last.simulateClose();
    await Future<void>.delayed(const Duration(milliseconds: 50));
    expect(
      coordinator.state.status,
      BackendConnectionStatus.backendUnavailable,
    );
  });

  test('Explicit disconnect, duplicate connect(), and disposal cleanup', () async {
    final cfg = BackendConfig(apiToken: 'tok');
    final healthStarted = Completer<void>();
    final healthCompleter = Completer<ResponseBody>();
    var healthCalls = 0;

    final adapter = _FakeHttpAdapter((opt) async {
      if (opt.path == '/health') {
        healthCalls += 1;
        if (!healthStarted.isCompleted) healthStarted.complete();
        return healthCompleter.future;
      }
      return _json(200, _okCapsJson());
    });
    final dio = createBackendDio(cfg)..httpClientAdapter = adapter;
    final apiClient = LoomaApiClient(dio: dio, config: cfg);
    final channels = <_FakeChannel>[];
    final wsClient = LoomaWsClient(
      config: cfg,
      pingInterval: Duration.zero,
      channelFactory: (_, _) {
        final ch = _FakeChannel();
        channels.add(ch);
        return ch;
      },
    );

    final states = <BackendConnectionState>[];
    final coordinator = BackendConnectionCoordinator(
      apiClient: apiClient,
      wsClient: wsClient,
      onStateChanged: states.add,
    );

    final firstConnect = coordinator.connect();
    final duplicateConnect = coordinator.connect();
    await healthStarted.future;
    expect(healthCalls, 1);

    healthCompleter.complete(_json(200, _okHealthJson()));
    await Future.wait([firstConnect, duplicateConnect]);
    expect(coordinator.state.status, BackendConnectionStatus.connected);

    await coordinator.disconnect();
    expect(coordinator.state.status, BackendConnectionStatus.disconnected);
    expect(wsClient.state, WsConnectionState.disconnected);

    // Dispose cleans up WS subscription; further WS events do not emit.
    final countBeforeDispose = states.length;
    await coordinator.dispose();
    await wsClient.connect();
    expect(states.length, countBeforeDispose);

    await wsClient.dispose();
    dio.close(force: true);
  });

  test('Config change rebuilds provider cleanly without stale clients', () async {
    final containersWs = <LoomaWsClient>[];

    final container = ProviderContainer(
      overrides: [
        wsClientProvider.overrideWith((ref) {
          final cfg = ref.watch(backendConfigProvider);
          final client = LoomaWsClient(
            config: cfg,
            pingInterval: Duration.zero,
            channelFactory: (_, _) => _FakeChannel(),
          );
          containersWs.add(client);
          ref.onDispose(() => unawaited(client.dispose()));
          return client;
        }),
        apiClientProvider.overrideWith((ref) {
          final cfg = ref.watch(backendConfigProvider);
          final adapter = _FakeHttpAdapter((opt) async {
            if (opt.path == '/health') return _json(200, _okHealthJson());
            return _json(200, _okCapsJson());
          });
          final dio = createBackendDio(cfg)..httpClientAdapter = adapter;
          ref.onDispose(() => dio.close(force: true));
          return LoomaApiClient(dio: dio, config: cfg);
        }),
      ],
    );
    addTearDown(container.dispose);

    await container.read(backendConnectionProvider.notifier).connect();
    expect(
      container.read(backendConnectionProvider).status,
      BackendConnectionStatus.connected,
    );
    final oldWs = containersWs.single;

    // Update config -> old WS is disposed, new state starts disconnected.
    container
        .read(backendConfigProvider.notifier)
        .update(BackendConfig(host: 'localhost', port: 8001, apiToken: 'new'));
    expect(
      container.read(backendConnectionProvider).status,
      BackendConnectionStatus.disconnected,
    );
    expect(oldWs.state, WsConnectionState.disposed);
  });
}
