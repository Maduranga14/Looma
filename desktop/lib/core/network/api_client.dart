import 'package:dio/dio.dart';

import '../config/backend_config.dart';
import '../errors/api_exception.dart';
import '../models/export_artifact.dart';
import '../models/health_status.dart';
import '../models/job.dart';
import '../models/media_asset.dart';
import '../models/paginated_response.dart';
import '../models/project.dart';

/// Attaches the in-memory Bearer token to outgoing requests without logging it.
class BearerAuthInterceptor extends Interceptor {
  BearerAuthInterceptor(this._tokenReader);

  final String Function() _tokenReader;

  @override
  void onRequest(RequestOptions options, RequestInterceptorHandler handler) {
    final token = _tokenReader().trim();
    if (token.isNotEmpty) {
      options.headers['Authorization'] = 'Bearer $token';
    } else {
      options.headers.remove('Authorization');
    }
    handler.next(options);
  }
}

/// Builds a configured Dio client for the local Looma backend.
Dio createBackendDio(BackendConfig config) {
  config.validate();
  final dio = Dio(
    BaseOptions(
      baseUrl: config.httpBaseUri.toString(),
      connectTimeout: config.connectTimeout,
      receiveTimeout: config.receiveTimeout,
      followRedirects: false,
      headers: const {'Accept': 'application/json'},
    ),
  );
  dio.interceptors.add(BearerAuthInterceptor(() => config.apiToken));
  return dio;
}

/// Typed REST client matching the FastAPI backend API contracts.
class LoomaApiClient {
  LoomaApiClient({
    required Dio dio,
    required BackendConfig config,
  }) : this._internal(dio, config);

  LoomaApiClient._internal(this._dio, this._config) {
    _config.validate();
  }

  final Dio _dio;
  final BackendConfig _config;

  Future<T> _guard<T>(Future<T> Function() action) async {
    try {
      return await action();
    } on ApiException {
      rethrow;
    } on DioException catch (exc) {
      throw ApiException.fromDioException(exc);
    } on FormatException catch (exc) {
      throw ApiException(
        kind: ApiErrorKind.unknown,
        message: 'Invalid response format from backend: ${exc.message}',
      );
    }
  }

  Map<String, dynamic> _asMap(dynamic data) {
    if (data is Map<String, dynamic>) {
      return data;
    }
    throw const FormatException('Expected JSON object response.');
  }

  List<dynamic> _asList(dynamic data) {
    if (data is List<dynamic>) {
      return data;
    }
    throw const FormatException('Expected JSON array response.');
  }

  // ---------------------------------------------------------------------------
  // Health & Capabilities
  // ---------------------------------------------------------------------------

  Future<HealthStatus> getHealth() {
    return _guard(() async {
      final response = await _dio.get<dynamic>(
        '/health',
        options: Options(
          validateStatus: (status) => status == 200 || status == 503,
        ),
      );
      return HealthStatus.fromJson(_asMap(response.data));
    });
  }

  Future<Capabilities> getCapabilities() {
    return _guard(() async {
      final response = await _dio.get<dynamic>('/api/v1/capabilities');
      return Capabilities.fromJson(_asMap(response.data));
    });
  }

  // ---------------------------------------------------------------------------
  // Projects
  // ---------------------------------------------------------------------------

  Future<Project> createProject(ProjectCreateRequest request) {
    return _guard(() async {
      final response = await _dio.post<dynamic>(
        '/api/v1/projects',
        data: request.toJson(),
      );
      return Project.fromJson(_asMap(response.data));
    });
  }

  Future<List<Project>> listProjects() {
    return _guard(() async {
      final response = await _dio.get<dynamic>('/api/v1/projects');
      final rawList = _asList(response.data);
      return List<Project>.unmodifiable(
        rawList.map((entry) => Project.fromJson(_asMap(entry))),
      );
    });
  }

  Future<Project> getProject(String projectId) {
    return _guard(() async {
      final response = await _dio.get<dynamic>(
        '/api/v1/projects/${Uri.encodeComponent(projectId)}',
      );
      return Project.fromJson(_asMap(response.data));
    });
  }

  Future<void> deleteProject(String projectId) {
    return _guard(() async {
      await _dio.delete<void>(
        '/api/v1/projects/${Uri.encodeComponent(projectId)}',
      );
    });
  }

  // ---------------------------------------------------------------------------
  // Jobs
  // ---------------------------------------------------------------------------

  Future<Job> createJob(String projectId, JobCreateRequest request) {
    return _guard(() async {
      final response = await _dio.post<dynamic>(
        '/api/v1/projects/${Uri.encodeComponent(projectId)}/jobs',
        data: request.toJson(),
      );
      return Job.fromJson(_asMap(response.data));
    });
  }

  Future<PaginatedResponse<Job>> listProjectJobs(
    String projectId, {
    int limit = 50,
    int offset = 0,
  }) {
    return _guard(() async {
      final response = await _dio.get<dynamic>(
        '/api/v1/projects/${Uri.encodeComponent(projectId)}/jobs',
        queryParameters: {'limit': limit, 'offset': offset},
      );
      return PaginatedResponse.fromJson(_asMap(response.data), Job.fromJson);
    });
  }

  Future<Job> getJob(String jobId, {String? projectId}) {
    return _guard(() async {
      final response = await _dio.get<dynamic>(
        '/api/v1/jobs/${Uri.encodeComponent(jobId)}',
        queryParameters: {
          'project_id': ?projectId,
        },
      );
      return Job.fromJson(_asMap(response.data));
    });
  }

  Future<Job> cancelJob(String jobId) {
    return _guard(() async {
      final response = await _dio.post<dynamic>(
        '/api/v1/jobs/${Uri.encodeComponent(jobId)}/cancel',
      );
      return Job.fromJson(_asMap(response.data));
    });
  }

  // ---------------------------------------------------------------------------
  // Media
  // ---------------------------------------------------------------------------

  Future<MediaAsset> importMedia(
    String projectId,
    MediaImportRequest request,
  ) {
    return _guard(() async {
      final response = await _dio.post<dynamic>(
        '/api/v1/projects/${Uri.encodeComponent(projectId)}/media/import',
        data: request.toJson(),
      );
      return MediaAsset.fromJson(_asMap(response.data));
    });
  }

  Future<PaginatedResponse<MediaAsset>> listProjectMedia(
    String projectId, {
    int limit = 50,
    int offset = 0,
  }) {
    return _guard(() async {
      final response = await _dio.get<dynamic>(
        '/api/v1/projects/${Uri.encodeComponent(projectId)}/media',
        queryParameters: {'limit': limit, 'offset': offset},
      );
      return PaginatedResponse.fromJson(
        _asMap(response.data),
        MediaAsset.fromJson,
      );
    });
  }

  Future<MediaAsset> getMediaAsset(String assetId, {String? projectId}) {
    return _guard(() async {
      final response = await _dio.get<dynamic>(
        '/api/v1/media/${Uri.encodeComponent(assetId)}',
        queryParameters: {
          'project_id': ?projectId,
        },
      );
      return MediaAsset.fromJson(_asMap(response.data));
    });
  }

  Future<void> deleteMediaAsset(String assetId) {
    return _guard(() async {
      await _dio.delete<void>(
        '/api/v1/media/${Uri.encodeComponent(assetId)}',
      );
    });
  }

  // ---------------------------------------------------------------------------
  // Exports
  // ---------------------------------------------------------------------------

  Future<ExportCreateResult> createExport(
    String projectId,
    ExportCreateRequest request,
  ) {
    return _guard(() async {
      final response = await _dio.post<dynamic>(
        '/api/v1/projects/${Uri.encodeComponent(projectId)}/exports',
        data: request.toJson(),
      );
      return ExportCreateResult.fromJson(_asMap(response.data));
    });
  }

  Future<PaginatedResponse<ExportArtifact>> listProjectExports(
    String projectId, {
    int limit = 50,
    int offset = 0,
  }) {
    return _guard(() async {
      final response = await _dio.get<dynamic>(
        '/api/v1/projects/${Uri.encodeComponent(projectId)}/exports',
        queryParameters: {'limit': limit, 'offset': offset},
      );
      return PaginatedResponse.fromJson(
        _asMap(response.data),
        ExportArtifact.fromJson,
      );
    });
  }

  Future<ExportArtifact> getExport(String exportId, {String? projectId}) {
    return _guard(() async {
      final response = await _dio.get<dynamic>(
        '/api/v1/exports/${Uri.encodeComponent(exportId)}',
        queryParameters: {
          'project_id': ?projectId,
        },
      );
      return ExportArtifact.fromJson(_asMap(response.data));
    });
  }

  Future<void> deleteExport(String exportId) {
    return _guard(() async {
      await _dio.delete<void>(
        '/api/v1/exports/${Uri.encodeComponent(exportId)}',
      );
    });
  }
}
