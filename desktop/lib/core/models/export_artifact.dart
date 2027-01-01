import 'job.dart';
import 'json_helpers.dart';

enum ExportStatus {
  pending('pending'),
  rendering('rendering'),
  ready('ready'),
  failed('failed'),
  cancelled('cancelled');

  const ExportStatus(this.value);
  final String value;

  static ExportStatus parse(String raw) {
    for (final status in values) {
      if (status.value == raw) return status;
    }
    throw FormatException('Unknown ExportStatus: $raw');
  }
}

class ExportArtifact {
  const ExportArtifact({
    required this.id,
    required this.projectId,
    this.sourceAssetId,
    this.jobId,
    this.relativePath,
    required this.format,
    required this.aspectRatio,
    required this.scalingMode,
    required this.width,
    required this.height,
    required this.startSeconds,
    this.endSeconds,
    this.durationSeconds,
    required this.fileSize,
    required this.status,
    this.errorCode,
    this.errorMessage,
    required this.createdAt,
    required this.updatedAt,
  });

  final String id;
  final String projectId;
  final String? sourceAssetId;
  final String? jobId;
  final String? relativePath;
  final String format;
  final String aspectRatio;
  final String scalingMode;
  final int width;
  final int height;
  final double startSeconds;
  final double? endSeconds;
  final double? durationSeconds;
  final int fileSize;
  final ExportStatus status;
  final String? errorCode;
  final String? errorMessage;
  final DateTime createdAt;
  final DateTime updatedAt;

  factory ExportArtifact.fromJson(Map<String, dynamic> json) {
    return ExportArtifact(
      id: JsonHelpers.requireString(json, 'id'),
      projectId: JsonHelpers.requireString(json, 'project_id'),
      sourceAssetId: JsonHelpers.optionalString(json, 'source_asset_id'),
      jobId: JsonHelpers.optionalString(json, 'job_id'),
      relativePath: JsonHelpers.optionalString(json, 'relative_path'),
      format: JsonHelpers.requireString(json, 'format'),
      aspectRatio: JsonHelpers.requireString(json, 'aspect_ratio'),
      scalingMode: JsonHelpers.requireString(json, 'scaling_mode'),
      width: JsonHelpers.requireInt(json, 'width'),
      height: JsonHelpers.requireInt(json, 'height'),
      startSeconds: JsonHelpers.requireDouble(json, 'start_seconds'),
      endSeconds: JsonHelpers.optionalDouble(json, 'end_seconds'),
      durationSeconds: JsonHelpers.optionalDouble(json, 'duration_seconds'),
      fileSize: JsonHelpers.requireInt(json, 'file_size'),
      status: ExportStatus.parse(JsonHelpers.requireString(json, 'status')),
      errorCode: JsonHelpers.optionalString(json, 'error_code'),
      errorMessage: JsonHelpers.optionalString(json, 'error_message'),
      createdAt: JsonHelpers.requireDateTime(json, 'created_at'),
      updatedAt: JsonHelpers.requireDateTime(json, 'updated_at'),
    );
  }
}

class ExportCreateRequest {
  const ExportCreateRequest({
    required this.sourceAssetId,
    this.aspectRatio = '9:16',
    this.scalingMode = 'crop',
    this.width,
    this.height,
    this.startSeconds = 0.0,
    this.endSeconds,
  });

  final String sourceAssetId;
  final String aspectRatio;
  final String scalingMode;
  final int? width;
  final int? height;
  final double startSeconds;
  final double? endSeconds;

  Map<String, dynamic> toJson() => {
        'source_asset_id': sourceAssetId,
        'aspect_ratio': aspectRatio,
        'scaling_mode': scalingMode,
        if (width != null) 'width': width,
        if (height != null) 'height': height,
        'start_seconds': startSeconds,
        if (endSeconds != null) 'end_seconds': endSeconds,
      };
}

class ExportCreateResult {
  const ExportCreateResult({
    required this.export,
    required this.job,
  });

  final ExportArtifact export;
  final Job job;

  factory ExportCreateResult.fromJson(Map<String, dynamic> json) {
    return ExportCreateResult(
      export: ExportArtifact.fromJson(JsonHelpers.requireMap(json, 'export')),
      job: Job.fromJson(JsonHelpers.requireMap(json, 'job')),
    );
  }
}
