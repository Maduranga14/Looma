import 'dart:convert';
import 'dart:typed_data';

import 'package:dio/dio.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:looma_desktop/core/config/backend_config.dart';
import 'package:looma_desktop/core/errors/api_exception.dart';
import 'package:looma_desktop/core/models/export_artifact.dart';
import 'package:looma_desktop/core/models/job.dart';
import 'package:looma_desktop/core/models/media_asset.dart';
import 'package:looma_desktop/core/models/project.dart';
import 'package:looma_desktop/core/network/api_client.dart';
import 'package:looma_desktop/core/network/network_providers.dart';

typedef AdapterHandler = ResponseBody Function(RequestOptions options);

class _FakeHttpClientAdapter implements HttpClientAdapter {
  _FakeHttpClientAdapter(this.handler);

  final AdapterHandler handler;
  final List<RequestOptions> requests = [];

  @override
  void close({bool force = false}) {}

  @override
  Future<ResponseBody> fetch(
    RequestOptions options,
    Stream<Uint8List>? requestStream,
    Future<void>? cancelFuture,
  ) async {
    requests.add(options);
    return handler(options);
  }
}

ResponseBody _jsonResponse(int statusCode, Object? body) {
  final encoded = body == null ? '' : jsonEncode(body);
  return ResponseBody.fromString(
    encoded,
    statusCode,
    headers: {
      Headers.contentTypeHeader: [Headers.jsonContentType],
    },
  );
}

void main() {
  test('BearerAuthInterceptor attaches token and omits when empty', () async {
    final adapter = _FakeHttpClientAdapter(
      (_) => _jsonResponse(200, {
        'platform': 'win32',
        'python_version': '3.14.5',
        'ffmpeg_available': true,
        'ffprobe_available': true,
      }),
    );

    final withTokenCfg = BackendConfig(apiToken: 'my-secret-token');
    final dio1 = createBackendDio(withTokenCfg)..httpClientAdapter = adapter;
    final client1 = LoomaApiClient(dio: dio1, config: withTokenCfg);
    await client1.getCapabilities();
    expect(
      adapter.requests.last.headers['Authorization'],
      'Bearer my-secret-token',
    );

    final noTokenCfg = BackendConfig(apiToken: '   ');
    final dio2 = createBackendDio(noTokenCfg)..httpClientAdapter = adapter;
    final client2 = LoomaApiClient(dio: dio2, config: noTokenCfg);
    await client2.getCapabilities();
    expect(adapter.requests.last.headers.containsKey('Authorization'), isFalse);
  });

  test('Health handles 200 and 503, and list/CRUD/204 endpoints work', () async {
    var healthStatusCode = 200;
    final adapter = _FakeHttpClientAdapter((options) {
      if (options.path == '/health') {
        return _jsonResponse(healthStatusCode, {
          'status': healthStatusCode == 200 ? 'ok' : 'degraded',
          'app_name': 'Looma Backend',
          'version': '0.1.0',
          'database': 'ok',
          'schema_status': healthStatusCode == 200 ? 'ready' : 'uninitialized',
        });
      }
      if (options.path == '/api/v1/projects' && options.method == 'GET') {
        return _jsonResponse(200, [
          {
            'id': 'p1',
            'name': 'Proj 1',
            'description': null,
            'target_platform': 'youtube_shorts',
            'aspect_ratio': '9:16',
            'created_at': '2027-01-01T10:00:00Z',
            'updated_at': '2027-01-01T10:00:00Z',
          }
        ]);
      }
      if (options.path == '/api/v1/projects/p1/jobs' && options.method == 'GET') {
        return _jsonResponse(200, {
          'items': [],
          'total': 0,
          'limit': 50,
          'offset': 0,
        });
      }
      if (options.path == '/api/v1/projects/p1/media' && options.method == 'GET') {
        return _jsonResponse(200, {
          'items': [],
          'total': 0,
          'limit': 50,
          'offset': 0,
        });
      }
      if (options.path == '/api/v1/projects/p1/exports' && options.method == 'GET') {
        return _jsonResponse(200, {
          'items': [],
          'total': 0,
          'limit': 50,
          'offset': 0,
        });
      }
      if (options.method == 'DELETE') {
        return ResponseBody.fromString('', 204);
      }
      if (options.path == '/api/v1/projects' && options.method == 'POST') {
        return _jsonResponse(201, {
          'id': 'p2',
          'name': 'Created',
          'description': null,
          'target_platform': 'tiktok',
          'aspect_ratio': '9:16',
          'created_at': '2027-01-01T10:00:00Z',
          'updated_at': '2027-01-01T10:00:00Z',
        });
      }
      if (options.path == '/api/v1/projects/p1/media/import') {
        return _jsonResponse(201, {
          'id': 'm1',
          'project_id': 'p1',
          'original_filename': 'a.mp4',
          'stored_filename': 'uuid_a.mp4',
          'relative_path': 'originals/p1/uuid_a.mp4',
          'thumbnail_relative_path': null,
          'mime_type': 'video/mp4',
          'file_size': 10,
          'duration_seconds': null,
          'width': null,
          'height': null,
          'frame_rate': null,
          'video_codec': null,
          'audio_codec': null,
          'has_video': false,
          'has_audio': false,
          'status': 'imported',
          'error_code': null,
          'error_message': null,
          'metadata_json': <String, dynamic>{},
          'imported_at': '2027-01-01T10:00:00Z',
          'last_probed_at': null,
          'updated_at': '2027-01-01T10:00:00Z',
        });
      }
      if (options.path == '/api/v1/projects/p1/exports' && options.method == 'POST') {
        return _jsonResponse(201, {
          'export': {
            'id': 'e1',
            'project_id': 'p1',
            'source_asset_id': 'm1',
            'job_id': 'j1',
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
          },
          'job': {
            'id': 'j1',
            'project_id': 'p1',
            'job_type': 'export',
            'status': 'queued',
            'current_stage': null,
            'progress': 0,
            'input_data': {'export_id': 'e1'},
            'result_data': null,
            'error_code': null,
            'error_message': null,
            'created_at': '2027-01-01T10:00:00Z',
            'started_at': null,
            'completed_at': null,
            'updated_at': '2027-01-01T10:00:00Z',
          },
        });
      }
      return _jsonResponse(404, {'detail': 'Not found'});
    });

    final cfg = BackendConfig(apiToken: 'tok');
    final dio = createBackendDio(cfg)..httpClientAdapter = adapter;
    final client = LoomaApiClient(dio: dio, config: cfg);

    expect((await client.getHealth()).isOk, isTrue);
    healthStatusCode = 503;
    final degraded = await client.getHealth();
    expect(degraded.isOk, isFalse);
    expect(degraded.schemaStatus, 'uninitialized');

    final projects = await client.listProjects();
    expect(projects.single.id, 'p1');
    expect((await client.createProject(const ProjectCreateRequest(name: 'Created'))).id, 'p2');
    expect((await client.listProjectJobs('p1')).total, 0);
    expect((await client.listProjectMedia('p1')).total, 0);
    expect((await client.listProjectExports('p1')).total, 0);
    expect((await client.importMedia('p1', const MediaImportRequest(sourcePath: 'C:/a.mp4'))).id, 'm1');
    expect((await client.createExport('p1', const ExportCreateRequest(sourceAssetId: 'm1'))).job.id, 'j1');

    await client.deleteProject('p1');
    await client.deleteMediaAsset('m1');
    await client.deleteExport('e1');
  });

  test('Maps 401, 404, 409, 422, timeouts, and network errors without leaking token', () async {
    const secretToken = 'never-leak-this-token';
    var nextStatus = 401;
    Object? nextBody = {'detail': 'Invalid or missing API token.'};

    final adapter = _FakeHttpClientAdapter((options) {
      if (options.path == '/timeout') {
        throw DioException.connectionTimeout(
          timeout: const Duration(seconds: 5),
          requestOptions: options,
        );
      }
      if (options.path == '/network') {
        throw DioException.connectionError(
          reason: 'Connection refused',
          requestOptions: options,
        );
      }
      return _jsonResponse(nextStatus, nextBody);
    });

    final cfg = BackendConfig(apiToken: secretToken);
    final dio = createBackendDio(cfg)..httpClientAdapter = adapter;
    final client = LoomaApiClient(dio: dio, config: cfg);

    await expectLater(
      client.getCapabilities(),
      throwsA(
        isA<ApiException>()
            .having((e) => e.isUnauthorized, 'isUnauthorized', isTrue)
            .having((e) => e.toString(), 'toString', isNot(contains(secretToken))),
      ),
    );

    nextStatus = 404;
    nextBody = {'detail': 'Project not found.'};
    await expectLater(
      client.getProject('missing'),
      throwsA(isA<ApiException>().having((e) => e.isNotFound, 'isNotFound', isTrue)),
    );

    nextStatus = 409;
    nextBody = {'detail': 'Project has active jobs.'};
    await expectLater(
      client.deleteProject('busy'),
      throwsA(isA<ApiException>().having((e) => e.isConflict, 'isConflict', isTrue)),
    );

    nextStatus = 422;
    nextBody = {
      'detail': [
        {
          'loc': ['body', 'name'],
          'msg': 'String should have at least 1 character',
        }
      ],
    };
    await expectLater(
      client.createProject(const ProjectCreateRequest(name: '')),
      throwsA(
        isA<ApiException>()
            .having((e) => e.isValidationError, 'isValidationError', isTrue)
            .having((e) => e.message, 'message', contains('body.name')),
      ),
    );

    await expectLater(
      dio.get<dynamic>('/timeout').catchError((Object e) {
        throw ApiException.fromDioException(e as DioException);
      }),
      throwsA(isA<ApiException>().having((e) => e.isTimeout, 'isTimeout', isTrue)),
    );

    await expectLater(
      dio.get<dynamic>('/network').catchError((Object e) {
        throw ApiException.fromDioException(e as DioException);
      }),
      throwsA(isA<ApiException>().having((e) => e.isNetworkError, 'isNetworkError', isTrue)),
    );
  });

  test('Riverpod network providers resolve and dispose cleanly', () {
    final container = ProviderContainer();
    addTearDown(container.dispose);

    final client = container.read(apiClientProvider);
    expect(client, isA<LoomaApiClient>());
    final jobReq = const JobCreateRequest(jobType: 'export').toJson();
    expect(jobReq['job_type'], 'export');
  });

  test('Encodes path parameters and covers get/create/cancel endpoints', () async {
    final adapter = _FakeHttpClientAdapter((options) {
      final path = options.path;
      if (path.startsWith('/api/v1/projects/') &&
          !path.endsWith('/jobs') &&
          !path.endsWith('/media') &&
          !path.endsWith('/exports') &&
          options.method == 'GET') {
        return _jsonResponse(200, {
          'id': 'p1',
          'name': 'Proj',
          'description': null,
          'target_platform': 'youtube_shorts',
          'aspect_ratio': '9:16',
          'created_at': '2027-01-01T10:00:00Z',
          'updated_at': '2027-01-01T10:00:00Z',
        });
      }
      if (path.endsWith('/jobs') ||
          path.startsWith('/api/v1/jobs/')) {
        return _jsonResponse(200, {
          'id': 'j1',
          'project_id': 'p1',
          'job_type': 'export',
          'status': 'queued',
          'current_stage': null,
          'progress': 0,
          'input_data': <String, dynamic>{},
          'result_data': null,
          'error_code': null,
          'error_message': null,
          'created_at': '2027-01-01T10:00:00Z',
          'started_at': null,
          'completed_at': null,
          'updated_at': '2027-01-01T10:00:00Z',
        });
      }
      if (path.startsWith('/api/v1/media/')) {
        return _jsonResponse(200, {
          'id': 'm1',
          'project_id': 'p1',
          'original_filename': 'a.mp4',
          'stored_filename': 'a.mp4',
          'relative_path': 'originals/p1/a.mp4',
          'thumbnail_relative_path': null,
          'mime_type': 'video/mp4',
          'file_size': 10,
          'duration_seconds': null,
          'width': null,
          'height': null,
          'frame_rate': null,
          'video_codec': null,
          'audio_codec': null,
          'has_video': true,
          'has_audio': false,
          'status': 'ready',
          'error_code': null,
          'error_message': null,
          'metadata_json': <String, dynamic>{},
          'imported_at': '2027-01-01T10:00:00Z',
          'last_probed_at': null,
          'updated_at': '2027-01-01T10:00:00Z',
        });
      }
      if (path.startsWith('/api/v1/exports/')) {
        return _jsonResponse(200, {
          'id': 'e1',
          'project_id': 'p1',
          'source_asset_id': 'm1',
          'job_id': 'j1',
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
        });
      }
      return _jsonResponse(404, {'detail': 'Not found'});
    });

    final cfg = BackendConfig(apiToken: 'tok');
    final dio = createBackendDio(cfg)..httpClientAdapter = adapter;
    final client = LoomaApiClient(dio: dio, config: cfg);

    const trickyId = 'id/with?spaces &chars#1';
    final encoded = Uri.encodeComponent(trickyId);

    await client.getProject(trickyId);
    expect(adapter.requests.last.path, '/api/v1/projects/$encoded');

    await client.createJob(trickyId, const JobCreateRequest(jobType: 'export'));
    expect(adapter.requests.last.path, '/api/v1/projects/$encoded/jobs');

    await client.getJob(trickyId, projectId: 'p1');
    expect(adapter.requests.last.path, '/api/v1/jobs/$encoded');
    expect(adapter.requests.last.queryParameters['project_id'], 'p1');

    await client.cancelJob(trickyId);
    expect(adapter.requests.last.path, '/api/v1/jobs/$encoded/cancel');

    await client.getMediaAsset(trickyId, projectId: 'p1');
    expect(adapter.requests.last.path, '/api/v1/media/$encoded');
    expect(adapter.requests.last.queryParameters['project_id'], 'p1');

    await client.getExport(trickyId, projectId: 'p1');
    expect(adapter.requests.last.path, '/api/v1/exports/$encoded');
    expect(adapter.requests.last.queryParameters['project_id'], 'p1');
  });

  test('Dio disables redirects and maps HTTP 500 to server ApiException', () async {
    var nextStatus = 302;
    final adapter = _FakeHttpClientAdapter((options) {
      if (nextStatus == 302) {
        return ResponseBody.fromString(
          '',
          302,
          headers: {
            'location': ['http://evil.example/steal'],
          },
        );
      }
      return _jsonResponse(500, {'detail': 'Internal failure'});
    });

    final cfg = BackendConfig(apiToken: 'secret-tok');
    final dio = createBackendDio(cfg)..httpClientAdapter = adapter;
    expect(dio.options.followRedirects, isFalse);

    final client = LoomaApiClient(dio: dio, config: cfg);
    await expectLater(client.getCapabilities(), throwsA(isA<ApiException>()));
    expect(adapter.requests, hasLength(1));

    nextStatus = 500;
    await expectLater(
      client.getCapabilities(),
      throwsA(
        isA<ApiException>()
            .having((e) => e.kind, 'kind', ApiErrorKind.server)
            .having((e) => e.statusCode, 'statusCode', 500),
      ),
    );
  });
}
