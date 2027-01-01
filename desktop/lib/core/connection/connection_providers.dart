import 'dart:async';

import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../network/network_providers.dart';
import 'backend_connection_coordinator.dart';
import 'backend_connection_state.dart';

class BackendConnectionNotifier extends Notifier<BackendConnectionState> {
  BackendConnectionCoordinator? _coordinator;

  @override
  BackendConnectionState build() {
    final apiClient = ref.watch(apiClientProvider);
    final wsClient = ref.watch(wsClientProvider);

    final coordinator = BackendConnectionCoordinator(
      apiClient: apiClient,
      wsClient: wsClient,
      onStateChanged: (next) {
        state = next;
      },
    );
    _coordinator = coordinator;

    ref.onDispose(() {
      if (identical(_coordinator, coordinator)) {
        _coordinator = null;
      }
      unawaited(coordinator.dispose());
    });

    return const BackendConnectionState();
  }

  Future<void> connect() async {
    await _coordinator?.connect();
  }

  Future<void> disconnect() async {
    await _coordinator?.disconnect();
  }
}

final backendConnectionProvider =
    NotifierProvider<BackendConnectionNotifier, BackendConnectionState>(
  BackendConnectionNotifier.new,
);
