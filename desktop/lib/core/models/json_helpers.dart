/// Shared strict JSON parsing helpers for backend DTOs.
abstract final class JsonHelpers {
  static String requireString(Map<String, dynamic> json, String key) {
    final value = json[key];
    if (value is String) {
      return value;
    }
    throw FormatException('Expected string for "$key".');
  }

  static String? optionalString(Map<String, dynamic> json, String key) {
    final value = json[key];
    if (value == null) return null;
    if (value is String) return value;
    throw FormatException('Expected nullable string for "$key".');
  }

  static int requireInt(Map<String, dynamic> json, String key) {
    final value = json[key];
    if (value is int) return value;
    throw FormatException('Expected int for "$key".');
  }

  static double requireDouble(Map<String, dynamic> json, String key) {
    final value = json[key];
    if (value is num) return value.toDouble();
    throw FormatException('Expected number for "$key".');
  }

  static double? optionalDouble(Map<String, dynamic> json, String key) {
    final value = json[key];
    if (value == null) return null;
    if (value is num) return value.toDouble();
    throw FormatException('Expected nullable number for "$key".');
  }

  static int? optionalInt(Map<String, dynamic> json, String key) {
    final value = json[key];
    if (value == null) return null;
    if (value is int) return value;
    throw FormatException('Expected nullable int for "$key".');
  }

  static bool requireBool(Map<String, dynamic> json, String key) {
    final value = json[key];
    if (value is bool) return value;
    throw FormatException('Expected bool for "$key".');
  }

  static DateTime requireDateTime(Map<String, dynamic> json, String key) {
    final raw = requireString(json, key);
    try {
      return DateTime.parse(raw);
    } on FormatException {
      throw FormatException('Invalid ISO-8601 timestamp for "$key": $raw');
    }
  }

  static DateTime? optionalDateTime(Map<String, dynamic> json, String key) {
    final raw = optionalString(json, key);
    if (raw == null) return null;
    try {
      return DateTime.parse(raw);
    } on FormatException {
      throw FormatException('Invalid ISO-8601 timestamp for "$key": $raw');
    }
  }

  static Map<String, dynamic> requireMap(
    Map<String, dynamic> json,
    String key,
  ) {
    final value = json[key];
    if (value is Map<String, dynamic>) {
      return Map<String, dynamic>.unmodifiable(value);
    }
    throw FormatException('Expected JSON object for "$key".');
  }

  static Map<String, dynamic>? optionalMap(
    Map<String, dynamic> json,
    String key,
  ) {
    final value = json[key];
    if (value == null) return null;
    if (value is Map<String, dynamic>) {
      return Map<String, dynamic>.unmodifiable(value);
    }
    throw FormatException('Expected nullable JSON object for "$key".');
  }
}
