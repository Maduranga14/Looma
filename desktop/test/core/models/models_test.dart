import 'package:flutter_test/flutter_test.dart';

import 'package:looma_desktop/core/models/export_artifact.dart';
import 'package:looma_desktop/core/models/health_status.dart';
import 'package:looma_desktop/core/models/job.dart';
import 'package:looma_desktop/core/models/media_asset.dart';
import 'package:looma_desktop/core/models/paginated_response.dart';
import 'package:looma_desktop/core/models/project.dart';

void main() {
  test('HealthStatus and Capabilities parse valid and nullable fields', () {
    final health = HealthStatus.fromJson({
      'status': 'ok',
      'app_name': 'Looma Backend',
      'version': '0.1.0',
      'database': 'ok',
      'schema_status': 'ready',
      'extra_ignored': true,
    });
    expect(health.isOk, isTrue);

    final caps = Capabilities.fromJson({
      'platform': 'win32',
      'python_version': '3.14.5',
      'ffmpeg_available': true,
      'ffprobe_available': false,
      'ffmpeg_path': 'C:\\ffmpeg\\ffmpeg.exe',
      'ffprobe_path': null,
    });
    expect(caps.ffmpegAvailable, isTrue);
    expect(caps.ffprobeAvailable, isFalse);
    expect(caps.ffprobePath, isNull);
  });

  test('Project parses ISO-8601 timestamps and nullable description', () {
    final project = Project.fromJson({
      'id': 'proj-1',
      'name': 'Demo',
      'description': null,
      'target_platform': 'youtube_shorts',
      'aspect_ratio': '9:16',
      'created_at': '2027-01-01T10:00:00Z',
      'updated_at': '2027-01-01T10:05:00Z',
    });

    expect(project.description, isNull);
    expect(project.createdAt.isUtc, isTrue);
    expect(project.updatedAt.minute, 5);
  });

  test('Job, JobEvent, MediaAsset, ExportArtifact, and PaginatedResponse parse cleanly', () {
    final job = Job.fromJson({
      'id': 'job-1',
      'project_id': 'proj-1',
      'job_type': 'export',
      'status': 'running',
      'current_stage': 'rendering',
      'progress': 42,
      'input_data': {'export_id': 'exp-1'},
      'result_data': null,
      'error_code': null,
      'error_message': null,
      'created_at': '2027-01-01T10:00:00Z',
      'started_at': '2027-01-01T10:00:01Z',
      'completed_at': null,
      'updated_at': '2027-01-01T10:00:05Z',
    });
    expect(job.status, JobStatus.running);
    expect(job.startedAt, isNotNull);
    expect(job.completedAt, isNull);

    final event = JobEvent.fromJson({
      'type': 'job.progress',
      'job_id': 'job-1',
      'project_id': 'proj-1',
      'status': 'running',
      'stage': 'rendering',
      'progress': 55,
      'timestamp': '2027-01-01T10:00:06Z',
    });
    expect(event.type, JobEventType.jobProgress);
    expect(event.progress, 55);

    final media = MediaAsset.fromJson({
      'id': 'asset-1',
      'project_id': 'proj-1',
      'original_filename': 'clip.mp4',
      'stored_filename': 'uuid_clip.mp4',
      'relative_path': 'originals/proj-1/uuid_clip.mp4',
      'thumbnail_relative_path': null,
      'mime_type': 'video/mp4',
      'file_size': 1024,
      'duration_seconds': 5.5,
      'width': 1920,
      'height': 1080,
      'frame_rate': 30,
      'video_codec': 'h264',
      'audio_codec': null,
      'has_video': true,
      'has_audio': false,
      'status': 'ready',
      'error_code': null,
      'error_message': null,
      'metadata_json': <String, dynamic>{},
      'imported_at': '2027-01-01T10:00:00Z',
      'last_probed_at': '2027-01-01T10:00:02Z',
      'updated_at': '2027-01-01T10:00:02Z',
    });
    expect(media.status, MediaStatus.ready);
    expect(media.frameRate, 30.0);

    final exportArt = ExportArtifact.fromJson({
      'id': 'exp-1',
      'project_id': 'proj-1',
      'source_asset_id': 'asset-1',
      'job_id': 'job-1',
      'relative_path': 'exports/proj-1/exp-1.mp4',
      'format': 'mp4',
      'aspect_ratio': '9:16',
      'scaling_mode': 'crop',
      'width': 1080,
      'height': 1920,
      'start_seconds': 0,
      'end_seconds': null,
      'duration_seconds': 5.5,
      'file_size': 2048,
      'status': 'ready',
      'error_code': null,
      'error_message': null,
      'created_at': '2027-01-01T10:00:00Z',
      'updated_at': '2027-01-01T10:00:10Z',
    });
    expect(exportArt.status, ExportStatus.ready);

    final page = PaginatedResponse.fromJson(
      {
        'items': [
          {
            'id': 'exp-1',
            'project_id': 'proj-1',
            'source_asset_id': 'asset-1',
            'job_id': 'job-1',
            'relative_path': null,
            'format': 'mp4',
            'aspect_ratio': '9:16',
            'scaling_mode': 'crop',
            'width': 1080,
            'height': 1920,
            'start_seconds': 0.0,
            'end_seconds': null,
            'duration_seconds': null,
            'file_size': 0,
            'status': 'pending',
            'error_code': null,
            'error_message': null,
            'created_at': '2027-01-01T10:00:00Z',
            'updated_at': '2027-01-01T10:00:00Z',
          }
        ],
        'total': 1,
        'limit': 50,
        'offset': 0,
      },
      ExportArtifact.fromJson,
    );
    expect(page.total, 1);
    expect(page.items.single.status, ExportStatus.pending);
  });

  test('Invalid enum or date throws FormatException', () {
    expect(
      () => JobStatus.parse('nonexistent'),
      throwsFormatException,
    );
    expect(
      () => Project.fromJson({
        'id': 'proj-1',
        'name': 'Demo',
        'target_platform': 'youtube_shorts',
        'aspect_ratio': '9:16',
        'created_at': 'not-a-date',
        'updated_at': '2027-01-01T10:00:00Z',
      }),
      throwsFormatException,
    );
  });
}
