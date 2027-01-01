import 'package:flutter_riverpod/flutter_riverpod.dart';

/// Immutable application-level metadata for Looma Desktop.
class AppConfig {
  const AppConfig({
    this.appName = 'Looma',
    this.appTagline = 'Short-Form Video Production',
  });

  final String appName;
  final String appTagline;
}

final appConfigProvider = Provider<AppConfig>((ref) {
  return const AppConfig();
});
