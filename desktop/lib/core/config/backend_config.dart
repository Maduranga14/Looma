import 'package:flutter_riverpod/flutter_riverpod.dart';

const Set<String> kAllowedLoopbackHosts = {'127.0.0.1', '::1', 'localhost'};

/// Validates and stores connection settings for the local Looma backend.
///
/// API tokens are kept in memory only and never persisted or logged.
class BackendConfig {
  BackendConfig({
    String host = '127.0.0.1',
    this.port = 8000,
    this.apiToken = '',
    this.connectTimeout = const Duration(seconds: 5),
    this.receiveTimeout = const Duration(seconds: 30),
  }) : host = normalizeLoopbackHost(host) {
    validate();
  }

  final String host;
  final int port;
  final String apiToken;
  final Duration connectTimeout;
  final Duration receiveTimeout;

  static String normalizeLoopbackHost(String rawHost) {
    return rawHost.trim().toLowerCase();
  }

  static bool isLoopbackHost(String rawHost) {
    return kAllowedLoopbackHosts.contains(normalizeLoopbackHost(rawHost));
  }

  void validate() {
    if (!kAllowedLoopbackHosts.contains(host)) {
      throw ArgumentError.value(
        host,
        'host',
        'Only loopback hosts (${kAllowedLoopbackHosts.join(', ')}) are permitted.',
      );
    }
    if (port < 1 || port > 65535) {
      throw RangeError.range(port, 1, 65535, 'port');
    }
    if (connectTimeout <= Duration.zero) {
      throw ArgumentError.value(
        connectTimeout,
        'connectTimeout',
        'connectTimeout must be positive.',
      );
    }
    if (receiveTimeout <= Duration.zero) {
      throw ArgumentError.value(
        receiveTimeout,
        'receiveTimeout',
        'receiveTimeout must be positive.',
      );
    }
  }

  bool get hasToken => apiToken.trim().isNotEmpty;

  Uri get httpBaseUri => Uri(scheme: 'http', host: host, port: port);

  Uri get wsEventsUri =>
      Uri(scheme: 'ws', host: host, port: port, path: '/ws/events');

  BackendConfig copyWith({
    String? host,
    int? port,
    String? apiToken,
    Duration? connectTimeout,
    Duration? receiveTimeout,
  }) {
    return BackendConfig(
      host: host ?? this.host,
      port: port ?? this.port,
      apiToken: apiToken ?? this.apiToken,
      connectTimeout: connectTimeout ?? this.connectTimeout,
      receiveTimeout: receiveTimeout ?? this.receiveTimeout,
    );
  }

  @override
  bool operator ==(Object other) {
    if (identical(this, other)) return true;
    return other is BackendConfig &&
        other.host == host &&
        other.port == port &&
        other.apiToken == apiToken &&
        other.connectTimeout == connectTimeout &&
        other.receiveTimeout == receiveTimeout;
  }

  @override
  int get hashCode => Object.hash(
        host,
        port,
        apiToken,
        connectTimeout,
        receiveTimeout,
      );

  @override
  String toString() =>
      'BackendConfig(host: $host, port: $port, hasToken: $hasToken)';
}

class BackendConfigNotifier extends Notifier<BackendConfig> {
  @override
  BackendConfig build() => BackendConfig();

  void update(BackendConfig next) {
    next.validate();
    state = next;
  }

  void setApiToken(String token) {
    state = state.copyWith(apiToken: token);
  }
}

final backendConfigProvider =
    NotifierProvider<BackendConfigNotifier, BackendConfig>(
  BackendConfigNotifier.new,
);
