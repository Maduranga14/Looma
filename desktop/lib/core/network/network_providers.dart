import 'dart:async';

import 'package:dio/dio.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../config/backend_config.dart';
import 'api_client.dart';
import 'ws_client.dart';

final dioProvider = Provider<Dio>((ref) {
  final config = ref.watch(backendConfigProvider);
  final dio = createBackendDio(config);
  ref.onDispose(() => dio.close(force: true));
  return dio;
});

final apiClientProvider = Provider<LoomaApiClient>((ref) {
  final config = ref.watch(backendConfigProvider);
  final dio = ref.watch(dioProvider);
  return LoomaApiClient(dio: dio, config: config);
});

final wsClientProvider = Provider<LoomaWsClient>((ref) {
  final config = ref.watch(backendConfigProvider);
  final client = LoomaWsClient(config: config);
  ref.onDispose(() => unawaited(client.dispose()));
  return client;
});
