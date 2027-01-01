import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:looma_desktop/core/config/backend_config.dart';

void main() {
  test('BackendConfig accepts valid loopback hosts and builds URIs', () {
    final v4 = BackendConfig(host: '127.0.0.1', port: 8000, apiToken: 'secret');
    expect(v4.httpBaseUri.toString(), 'http://127.0.0.1:8000');
    expect(v4.wsEventsUri.toString(), 'ws://127.0.0.1:8000/ws/events');
    expect(v4.hasToken, isTrue);

    final localhost = BackendConfig(host: ' LOCALHOST ', port: 9100);
    expect(localhost.host, 'localhost');
    expect(localhost.httpBaseUri.toString(), 'http://localhost:9100');
    expect(localhost.wsEventsUri.toString(), 'ws://localhost:9100/ws/events');
    expect(localhost.hasToken, isFalse);

    final v6 = BackendConfig(host: '::1', port: 8080);
    expect(v6.httpBaseUri.toString(), 'http://[::1]:8080');
    expect(v6.wsEventsUri.toString(), 'ws://[::1]:8080/ws/events');
  });

  test('BackendConfig rejects non-loopback hosts and invalid ports', () {
    for (final badHost in ['0.0.0.0', '192.168.1.50', 'example.com', '']) {
      expect(
        () => BackendConfig(host: badHost),
        throwsArgumentError,
        reason: 'Expected $badHost to be rejected',
      );
    }

    expect(() => BackendConfig(port: 0), throwsRangeError);
    expect(() => BackendConfig(port: 65536), throwsRangeError);
  });

  test('BackendConfig toString never exposes apiToken', () {
    final cfg = BackendConfig(apiToken: 'super-secret-token-value');
    expect(cfg.toString(), isNot(contains('super-secret-token-value')));
  });

  test('backendConfigProvider supports Riverpod overrides and updates', () {
    final container = ProviderContainer(
      overrides: [
        backendConfigProvider.overrideWith(
          () => _TestBackendConfigNotifier(
            BackendConfig(host: 'localhost', port: 8123, apiToken: 'tok-1'),
          ),
        ),
      ],
    );
    addTearDown(container.dispose);

    expect(container.read(backendConfigProvider).port, 8123);
    container.read(backendConfigProvider.notifier).setApiToken('tok-2');
    expect(container.read(backendConfigProvider).apiToken, 'tok-2');
  });
}

class _TestBackendConfigNotifier extends BackendConfigNotifier {
  _TestBackendConfigNotifier(this._initial);
  final BackendConfig _initial;

  @override
  BackendConfig build() => _initial;
}
