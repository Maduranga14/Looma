import 'json_helpers.dart';

class HealthStatus {
  const HealthStatus({
    required this.status,
    required this.appName,
    required this.version,
    required this.database,
    required this.schemaStatus,
  });

  final String status;
  final String appName;
  final String version;
  final String database;
  final String schemaStatus;

  bool get isOk => status == 'ok' && schemaStatus == 'ready';

  factory HealthStatus.fromJson(Map<String, dynamic> json) {
    return HealthStatus(
      status: JsonHelpers.requireString(json, 'status'),
      appName: JsonHelpers.requireString(json, 'app_name'),
      version: JsonHelpers.requireString(json, 'version'),
      database: JsonHelpers.requireString(json, 'database'),
      schemaStatus: JsonHelpers.requireString(json, 'schema_status'),
    );
  }
}

class Capabilities {
  const Capabilities({
    required this.platform,
    required this.pythonVersion,
    required this.ffmpegAvailable,
    required this.ffprobeAvailable,
    this.ffmpegPath,
    this.ffprobePath,
  });

  final String platform;
  final String pythonVersion;
  final bool ffmpegAvailable;
  final bool ffprobeAvailable;
  final String? ffmpegPath;
  final String? ffprobePath;

  factory Capabilities.fromJson(Map<String, dynamic> json) {
    return Capabilities(
      platform: JsonHelpers.requireString(json, 'platform'),
      pythonVersion: JsonHelpers.requireString(json, 'python_version'),
      ffmpegAvailable: JsonHelpers.requireBool(json, 'ffmpeg_available'),
      ffprobeAvailable: JsonHelpers.requireBool(json, 'ffprobe_available'),
      ffmpegPath: JsonHelpers.optionalString(json, 'ffmpeg_path'),
      ffprobePath: JsonHelpers.optionalString(json, 'ffprobe_path'),
    );
  }
}
