import 'package:dio/dio.dart';

enum ApiErrorKind {
  unauthorized,
  notFound,
  conflict,
  validation,
  serviceUnavailable,
  timeout,
  network,
  server,
  unknown,
}

/// Safe, structured exception for REST communication failures.
///
/// Never includes bearer tokens or Authorization headers.
class ApiException implements Exception {
  const ApiException({
    required this.kind,
    required this.message,
    this.statusCode,
  });

  final ApiErrorKind kind;
  final String message;
  final int? statusCode;

  bool get isUnauthorized => kind == ApiErrorKind.unauthorized;
  bool get isNotFound => kind == ApiErrorKind.notFound;
  bool get isConflict => kind == ApiErrorKind.conflict;
  bool get isValidationError => kind == ApiErrorKind.validation;
  bool get isTimeout => kind == ApiErrorKind.timeout;
  bool get isNetworkError =>
      kind == ApiErrorKind.network || kind == ApiErrorKind.timeout;

  factory ApiException.fromResponse(int? statusCode, dynamic data) {
    final parsedDetail = _extractDetail(data);
    switch (statusCode) {
      case 401:
        return ApiException(
          kind: ApiErrorKind.unauthorized,
          statusCode: statusCode,
          message: parsedDetail ?? 'Authentication failed. Check your API token.',
        );
      case 404:
        return ApiException(
          kind: ApiErrorKind.notFound,
          statusCode: statusCode,
          message: parsedDetail ?? 'Requested resource was not found.',
        );
      case 409:
        return ApiException(
          kind: ApiErrorKind.conflict,
          statusCode: statusCode,
          message: parsedDetail ?? 'Operation conflicts with current resource state.',
        );
      case 422:
        return ApiException(
          kind: ApiErrorKind.validation,
          statusCode: statusCode,
          message: parsedDetail ?? 'Request validation failed.',
        );
      case 503:
        return ApiException(
          kind: ApiErrorKind.serviceUnavailable,
          statusCode: statusCode,
          message: parsedDetail ?? 'Backend service is unavailable or degraded.',
        );
      default:
        if (statusCode != null && statusCode >= 500) {
          return ApiException(
            kind: ApiErrorKind.server,
            statusCode: statusCode,
            message: parsedDetail ?? 'Backend returned an internal server error.',
          );
        }
        return ApiException(
          kind: ApiErrorKind.unknown,
          statusCode: statusCode,
          message: parsedDetail ?? 'Request failed with status ${statusCode ?? 'unknown'}.',
        );
    }
  }

  factory ApiException.fromDioException(DioException error) {
    switch (error.type) {
      case DioExceptionType.connectionTimeout:
      case DioExceptionType.sendTimeout:
      case DioExceptionType.receiveTimeout:
      case DioExceptionType.transformTimeout:
        return const ApiException(
          kind: ApiErrorKind.timeout,
          message: 'Connection to the local backend timed out.',
        );
      case DioExceptionType.connectionError:
        return const ApiException(
          kind: ApiErrorKind.network,
          message: 'Unable to reach the local backend.',
        );
      case DioExceptionType.badResponse:
        return ApiException.fromResponse(
          error.response?.statusCode,
          error.response?.data,
        );
      case DioExceptionType.cancel:
        return const ApiException(
          kind: ApiErrorKind.unknown,
          message: 'Request was cancelled.',
        );
      case DioExceptionType.badCertificate:
      case DioExceptionType.unknown:
        return const ApiException(
          kind: ApiErrorKind.network,
          message: 'Network error communicating with the local backend.',
        );
    }
  }

  static String? _extractDetail(dynamic data) {
    if (data is! Map<String, dynamic>) {
      return null;
    }
    final detail = data['detail'];
    if (detail is String && detail.trim().isNotEmpty) {
      return detail.trim();
    }
    if (detail is List && detail.isNotEmpty) {
      final messages = <String>[];
      for (final item in detail) {
        if (item is Map<String, dynamic>) {
          final msg = item['msg'];
          if (msg is String && msg.trim().isNotEmpty) {
            final loc = item['loc'];
            if (loc is List && loc.isNotEmpty) {
              messages.add('${loc.join('.')}: ${msg.trim()}');
            } else {
              messages.add(msg.trim());
            }
          }
        } else if (item is String && item.trim().isNotEmpty) {
          messages.add(item.trim());
        }
      }
      if (messages.isNotEmpty) {
        return messages.join('; ');
      }
    }
    return null;
  }

  @override
  String toString() =>
      'ApiException(kind: ${kind.name}, statusCode: $statusCode, message: $message)';
}
