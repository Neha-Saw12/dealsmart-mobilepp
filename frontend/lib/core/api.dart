import 'package:dio/dio.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';

import 'config.dart';

/// User-safe error: never carries stack traces, SQL or other server internals.
class ApiError implements Exception {
  const ApiError(this.message, {this.status, this.kind = ApiErrorKind.server});

  final String message;
  final int? status;
  final ApiErrorKind kind;

  bool get isUnauthorized => status == 401;

  @override
  String toString() => message;

  static ApiError from(Object e) {
    if (e is ApiError) return e;
    if (e is DioException) {
      switch (e.type) {
        case DioExceptionType.connectionTimeout:
        case DioExceptionType.sendTimeout:
        case DioExceptionType.receiveTimeout:
          return const ApiError('The connection timed out. Please try again.', kind: ApiErrorKind.network);
        case DioExceptionType.connectionError:
          return const ApiError('You appear to be offline. Check your connection and retry.', kind: ApiErrorKind.network);
        case DioExceptionType.cancel:
          return const ApiError('Request cancelled', kind: ApiErrorKind.cancelled);
        default:
          break;
      }
      final status = e.response?.statusCode;
      // a 401 from sign-in means wrong credentials, not an expired session
      final authCall = e.requestOptions.path.startsWith('/customer/auth');
      return ApiError(authCall && status == 401 ? 'Incorrect email or password' : _message(status, e.response?.data), status: status,
          kind: status == 401 ? ApiErrorKind.unauthorized : ApiErrorKind.server);
    }
    return const ApiError('Something went wrong. Please try again.');
  }

  /// FastAPI `detail` is shown only for 4xx (actionable validation messages); 5xx gets a generic text.
  static String _message(int? status, Object? data) {
    if (status == null || status >= 500) return 'DealsMart is having trouble right now. Please try again shortly.';
    if (status == 401) return 'Your session has ended. Please sign in again.';
    if (status == 429) return 'Too many attempts. Please wait a minute and try again.';
    final detail = data is Map ? data['detail'] : null;
    if (detail is String) return detail;
    if (detail is Map && detail['message'] is String) return detail['message'] as String;
    if (detail is List && detail.isNotEmpty && detail.first is Map) {
      final first = detail.first as Map;
      final field = (first['loc'] is List && (first['loc'] as List).isNotEmpty) ? (first['loc'] as List).last : null;
      return field == null ? '${first['msg']}' : 'Check $field: ${first['msg']}';
    }
    return 'The request could not be completed.';
  }
}

enum ApiErrorKind { network, unauthorized, server, cancelled }

/// Bearer token storage in the platform keystore / keychain. Passwords are never stored.
class TokenStore {
  TokenStore([FlutterSecureStorage? storage]) : _s = storage ?? const FlutterSecureStorage();
  final FlutterSecureStorage _s;
  static const _key = 'dm_customer_token';

  Future<String?> read() => _s.read(key: _key);
  Future<void> write(String token) => _s.write(key: _key, value: token);
  Future<void> clear() => _s.delete(key: _key);
}

/// Centralized Dio client: base URL, timeouts, bearer token, 401 -> session-expired callback, safe logging.
class ApiClient {
  ApiClient(this.config, this.tokens, {Dio? dio, this.onUnauthorized}) : dio = dio ?? Dio() {
    this.dio.options
      ..baseUrl = '${config.apiBaseUrl}/api/v1'
      ..connectTimeout = const Duration(seconds: 10)
      ..receiveTimeout = const Duration(seconds: 20)
      ..sendTimeout = const Duration(seconds: 20)
      ..headers = {'Accept': 'application/json'};
    this.dio.interceptors.add(InterceptorsWrapper(
      onRequest: (o, h) async {
        final t = await tokens.read();
        if (t != null && o.path.startsWith('/customer') && !o.path.startsWith('/customer/auth')) {
          o.headers['Authorization'] = 'Bearer $t';
        }
        h.next(o);
      },
      onError: (e, h) async {
        if (e.response?.statusCode == 401 && !e.requestOptions.path.startsWith('/customer/auth')) {
          await tokens.clear();
          onUnauthorized?.call();
        }
        h.next(e);
      },
    ));
  }

  final AppConfig config;
  final TokenStore tokens;
  final Dio dio;
  void Function()? onUnauthorized;
  /// Called after any successful response: the server is reachable (used to restore a session after an offline start).
  void Function()? onReachable;

  String get org => config.orgCode;

  Future<T> get<T>(String path, {Map<String, dynamic>? query, CancelToken? cancel}) =>
      _wrap(() => dio.get<T>(path, queryParameters: _clean(query), cancelToken: cancel));

  /// [idempotencyKey]: generated once per user action and reused on retry, so a repeated tap or a retried request can
  /// never create a second order / payment / membership (the server returns the first result).
  Future<T> send<T>(String method, String path, {Object? body, Map<String, dynamic>? query, String? idempotencyKey}) =>
      _wrap(() => dio.request<T>(path, data: body, queryParameters: _clean(query),
          options: Options(method: method, headers: {'Idempotency-Key': ?idempotencyKey})));

  /// Absolute URL for media the API returns as a path (e.g. /api/v1/media/...). CDN URLs pass through.
  String mediaUrl(String url) {
    if (url.startsWith('http')) return url;
    final currentHost = dio.options.baseUrl.replaceAll(RegExp(r'/api/v1$'), '');
    return '$currentHost$url';
  }

  static Map<String, dynamic>? _clean(Map<String, dynamic>? q) => q == null ? null : (Map.of(q)..removeWhere((_, v) => v == null));

  T _reached<T>(T data) {
    final cb = onReachable;
    if (cb != null) Future.microtask(cb);
    return data;
  }

  /// One automatic retry on network errors; also falls back between 10.0.2.2 and 127.0.0.1 for local development.
  Future<T> _wrap<T>(Future<Response<T>> Function() call) async {
    try {
      return _reached((await call()).data as T);
    } on DioException catch (e) {
      final isNetworkFail = e.type == DioExceptionType.connectionError || e.type == DioExceptionType.connectionTimeout;
      // Auto-fallback for local development (e.g. Android physical device with adb reverse vs emulator)
      if (isNetworkFail) {
        final currentBase = dio.options.baseUrl;
        String? altBase;
        if (currentBase.contains('10.0.2.2')) {
          altBase = currentBase.replaceAll('10.0.2.2', '127.0.0.1');
        } else if (currentBase.contains('127.0.0.1') || currentBase.contains('localhost')) {
          altBase = currentBase.replaceAll('127.0.0.1', '10.0.2.2').replaceAll('localhost', '10.0.2.2');
        }
        if (altBase != null) {
          dio.options.baseUrl = altBase;
          try {
            return _reached((await call()).data as T);
          } catch (_) {
            dio.options.baseUrl = currentBase;
          }
        }
      }

      final transient = e.requestOptions.method == 'GET' && isNetworkFail;
      if (transient) {
        try {
          return _reached((await call()).data as T);
        } on DioException catch (e2) {
          throw ApiError.from(e2);
        }
      }
      throw ApiError.from(e);
    }
  }
}
