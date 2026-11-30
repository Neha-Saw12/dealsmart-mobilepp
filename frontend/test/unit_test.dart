import 'package:dealsmart_customer/core/api.dart';
import 'package:dealsmart_customer/core/config.dart';
import 'package:dealsmart_customer/core/models.dart';
import 'package:dealsmart_customer/core/repositories.dart';
import 'package:dealsmart_customer/core/widgets.dart';
import 'package:dio/dio.dart';
import 'package:flutter_test/flutter_test.dart';

import 'fake_backend.dart';

void main() {
  group('models', () {
    test('parse shop products without inventing data', () {
      final p = Product.fromJson(FakeBackend().products(7).first);
      expect(p.skus, hasLength(2));
      expect(p.leadSku.code, 'RICE-5');
      expect(p.availability, Availability.available);
      expect(p.skus[1].availability, Availability.outOfStock);
      expect(p.skus.first.variantLabel, '5 kg');
      expect(Product.fromJson(FakeBackend().products(null).first).availability, Availability.unknown);
    });

    test('customer initials and first name', () {
      final c = Customer.fromJson({'id': 1, 'full_name': 'Asha Rao', 'email': 'a@example.com', 'phone': null, 'email_verified': false});
      expect(c.initials, 'AR');
      expect(c.firstName, 'Asha');
    });
  });

  test('money formats server decimal strings (display only)', () {
    expect(money('1220.00'), '₹1,220.00');
    expect(money('123456.5'), '₹1,23,456.50');
    expect(money(null), '—');
  });

  group('config', () {
    test('non-local API must use HTTPS', () {
      expect(() => const AppConfig(apiBaseUrl: 'http://api.dealsmart.example', orgCode: 'DM').validate(), throwsStateError);
      const AppConfig(apiBaseUrl: 'https://api.dealsmart.example', orgCode: 'DM').validate();
      const AppConfig(apiBaseUrl: 'http://10.0.2.2:8000', orgCode: 'DM').validate();
    });
  });

  group('API error mapping', () {
    ApiError err(int status, Object body) => ApiError.from(DioException(
        requestOptions: RequestOptions(path: '/x'), type: DioExceptionType.badResponse,
        response: Response(requestOptions: RequestOptions(path: '/x'), statusCode: status, data: body)));

    test('server errors never expose internals', () {
      final e = err(500, {'detail': 'Traceback: psycopg.OperationalError at db-host-01'});
      expect(e.message, isNot(contains('psycopg')));
      expect(e.message, contains('trouble'));
    });
    test('validation details are actionable', () {
      expect(err(422, {'detail': [{'loc': ['body', 'password'], 'msg': 'too short'}]}).message, 'Check password: too short');
      expect(err(409, {'detail': 'Already exists'}).message, 'Already exists');
      expect(err(401, {'detail': 'x'}).isUnauthorized, isTrue);
      expect(err(429, {}).message, contains('Too many'));
    });
    test('network errors are friendly', () {
      final e = ApiError.from(DioException(requestOptions: RequestOptions(path: '/x'), type: DioExceptionType.connectionError));
      expect(e.kind, ApiErrorKind.network);
    });
  });

  test('repository sends only allowed fields and stores only the token', () async {
    final backend = FakeBackend();
    final tokens = MemoryTokens();
    final api = ApiClient(const AppConfig(apiBaseUrl: 'http://localhost:8000', orgCode: 'DM'), tokens, dio: Dio()..httpClientAdapter = backend);
    final repo = AuthRepository(api);
    expect(await repo.register(fullName: ' Asha Rao ', email: 'asha@example.com', password: 'correct-horse-1'), FakeBackend.registerMessage);
    expect(tokens.token, isNull);                                // no session before the code is confirmed
    expect((await repo.confirmRegistration('asha@example.com', ' abcd2345 ', 'correct-horse-1')).fullName, 'Asha Rao');
    final c = await repo.login('asha@example.com', 'correct-horse-1');
    expect(c.fullName, 'Asha Rao');
    expect(tokens.token, startsWith('tok-'));                 // only the bearer token is persisted
    expect(await CatalogRepository(api).products(q: 'tea'), hasLength(1));
    await repo.logout();
    expect(tokens.token, isNull);
  });
}
