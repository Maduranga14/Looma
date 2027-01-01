import 'json_helpers.dart';

enum MediaStatus {
  importing('importing'),
  imported('imported'),
  probing('probing'),
  ready('ready'),
  failed('failed');

  const MediaStatus(this.value);
  final String value;

  static MediaStatus parse(String raw) {
    for (final status in values) {
      if (status.value == raw) return status;
    }
    throw FormatException('Unknown MediaStatus: $raw');
  }
}

class MediaAsset {
  const MediaAsset({
    required this.id,
    required this.projectId,
    required this.originalFilename,
    required this.storedFilename,
    required this.relativePath,
    this.thumbnailRelativePath,
    this.mimeType,
    required this.fileSize,
    this.durationSeconds,
    this.width,
    this.height,
    this.frameRate,
    this.videoCodec,
    this.audioCodec,
    required this.hasVideo,
    required this.hasAudio,
    required this.status,
    this.errorCode,
    this.errorMessage,
    required this.metadataJson,
    required this.importedAt,
    this.lastProbedAt,
    required this.updatedAt,
  });

  final String id;
  final String projectId;
  final String originalFilename;
  final String storedFilename;
  final String relativePath;
  final String? thumbnailRelativePath;
  final String? mimeType;
  final int fileSize;
  final double? durationSeconds;
  final int? width;
  final int? height;
  final double? frameRate;
  final String? videoCodec;
  final String? audioCodec;
  final bool hasVideo;
  final bool hasAudio;
  final MediaStatus status;
  final String? errorCode;
  final String? errorMessage;
  final Map<String, dynamic> metadataJson;
  final DateTime importedAt;
  final DateTime? lastProbedAt;
  final DateTime updatedAt;

  factory MediaAsset.fromJson(Map<String, dynamic> json) {
    return MediaAsset(
      id: JsonHelpers.requireString(json, 'id'),
      projectId: JsonHelpers.requireString(json, 'project_id'),
      originalFilename: JsonHelpers.requireString(json, 'original_filename'),
      storedFilename: JsonHelpers.requireString(json, 'stored_filename'),
      relativePath: JsonHelpers.requireString(json, 'relative_path'),
      thumbnailRelativePath:
          JsonHelpers.optionalString(json, 'thumbnail_relative_path'),
      mimeType: JsonHelpers.optionalString(json, 'mime_type'),
      fileSize: JsonHelpers.requireInt(json, 'file_size'),
      durationSeconds: JsonHelpers.optionalDouble(json, 'duration_seconds'),
      width: JsonHelpers.optionalInt(json, 'width'),
      height: JsonHelpers.optionalInt(json, 'height'),
      frameRate: JsonHelpers.optionalDouble(json, 'frame_rate'),
      videoCodec: JsonHelpers.optionalString(json, 'video_codec'),
      audioCodec: JsonHelpers.optionalString(json, 'audio_codec'),
      hasVideo: JsonHelpers.requireBool(json, 'has_video'),
      hasAudio: JsonHelpers.requireBool(json, 'has_audio'),
      status: MediaStatus.parse(JsonHelpers.requireString(json, 'status')),
      errorCode: JsonHelpers.optionalString(json, 'error_code'),
      errorMessage: JsonHelpers.optionalString(json, 'error_message'),
      metadataJson: JsonHelpers.requireMap(json, 'metadata_json'),
      importedAt: JsonHelpers.requireDateTime(json, 'imported_at'),
      lastProbedAt: JsonHelpers.optionalDateTime(json, 'last_probed_at'),
      updatedAt: JsonHelpers.requireDateTime(json, 'updated_at'),
    );
  }
}

class MediaImportRequest {
  const MediaImportRequest({required this.sourcePath});

  final String sourcePath;

  Map<String, dynamic> toJson() => {'source_path': sourcePath};
}
