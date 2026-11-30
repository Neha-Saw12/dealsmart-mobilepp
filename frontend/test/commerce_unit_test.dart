import 'package:dealsmart_customer/core/api.dart';
import 'package:dealsmart_customer/core/commerce_models.dart';
import 'package:dealsmart_customer/core/commerce_repositories.dart';
import 'package:dealsmart_customer/core/config.dart';
import 'package:dealsmart_customer/core/idempotency.dart';
import 'package:dealsmart_customer/core/payments.dart';
import 'package:dio/dio.dart';
import 'package:flutter_test/flutter_test.dart';

import 'commerce_fake.dart';
import 'fake_backend.dart';

const start = PaymentStart(status: 'created', keyId: 'rzp_test_x', providerOrderId: 'order_1', amountMinor: 1000, currency: 'INR',
    merchantName: 'DealsMart', reference: 'DM-1');

void main() {
  group('PaymentRunner never trusts the client', () {
    Future<PayResult> run(GatewayResult r, List<bool?> states, {bool verifyThrows = false, List<String>? log}) {
      var i = 0;
      return fastRunner(ScriptedGateway((_) => r)).run(
        start: start, description: 'x',
        verify: (p) async {
          log?.add('verify:${p.paymentId}');
          if (verifyThrows) throw const ApiError('Payment signature mismatch', status: 400);
        },
        check: () async => states[i < states.length ? i++ : states.length - 1],
      );
    }

    final ok = GatewaySuccess(const GatewayProof(orderId: 'order_1', paymentId: 'pay_1', signature: 's'));

    test('success is reported only when the server says paid', () async {
      final log = <String>[];
      expect((await run(ok, [true], log: log)).outcome, PayOutcome.paid);
      expect(log, ['verify:pay_1']);
    });
    test('gateway success but the server keeps it unpaid -> pending, not paid', () async {
      expect((await run(ok, [null, null, null])).outcome, PayOutcome.pending);
    });
    test('rejected verification, then the webhook confirms -> paid', () async {
      expect((await run(ok, [null, true], verifyThrows: true)).outcome, PayOutcome.paid);
    });
    test('server reports a final failure -> failed', () async {
      expect((await run(ok, [false])).outcome, PayOutcome.failed);
    });
    test('cancelled sheet -> cancelled, unless the server already has the money', () async {
      expect((await run(const GatewayFailure('x', cancelled: true), [null])).outcome, PayOutcome.cancelled);
      expect((await run(const GatewayFailure('x', cancelled: true), [true])).outcome, PayOutcome.paid);
    });
    test('external wallet -> outcome decided by the server', () async {
      expect((await run(const GatewayExternalWallet('paytm'), [null, true])).outcome, PayOutcome.paid);
    });
    test('an attempt without a provider order never opens Checkout', () async {
      final g = ScriptedGateway(ScriptedGateway.success);
      final r = await fastRunner(g).run(
          start: const PaymentStart(status: 'failed', keyId: null, providerOrderId: null, amountMinor: 1, currency: 'INR', merchantName: 'D',
              reference: 'r', failureReason: 'Provider unavailable'),
          description: 'x', verify: (_) async {}, check: () async => true);
      expect(r.outcome, PayOutcome.failed);
      expect(r.message, 'Provider unavailable');
      expect(g.opened, isEmpty);
    });
  });

  test('idempotency keys are random, prefixed and URL/header safe', () {
    final keys = {for (var i = 0; i < 500; i++) newIdempotencyKey('order')};
    expect(keys.length, 500);
    expect(keys.every((k) => RegExp(r'^order-[0-9a-f]{32}$').hasMatch(k)), isTrue);
  });

  test('money in minor units is formatted without floating point', () {
    expect(minorToDecimal(29900), '299.00');
    expect(minorToDecimal(5), '0.05');
    expect(minorToDecimal(123456789), '1234567.89');
  });

  test('order, quote and payment DTOs parse the API shapes', () {
    final b = FakeBackend()..cart[110] = 2;
    final c = CommerceFake(b);
    final o = Order.fromJson(c.makeOrder(1, method: 'online', pay: 'failed'));
    expect(o.awaitingPayment, isTrue);
    expect(o.items.single.lineTotal, '882.00');
    expect(Order.fromJson(c.makeOrder(2, method: 'online', pay: 'paid')).awaitingPayment, isFalse);
    expect(Order.fromJson(c.makeOrder(3, status: 'cancelled', method: 'online')).awaitingPayment, isFalse);
    final pv = PaymentStatusView.fromJson({'payment_status': 'refund_pending', 'final': false, 'amount_minor': 1, 'currency': 'INR',
      'attempts': [{'failure_reason': 'x'}], 'refunds': []});
    expect(pv.paid, isTrue);
    expect(pv.lastFailure, 'x');
    final q = CheckoutQuote.fromJson({'location_id': 7, 'fulfillment_type': 'pickup', 'payment_method': 'online', 'lines': [], 'subtotal': '1.00',
      'tax_total': '0.00', 'delivery_fee': '0.00', 'grand_total': '1.00', 'currency': 'INR', 'can_place_order': true, 'issues': [],
      'checkout_token': 't', 'expires_at': 1791798000});
    expect(q.expiresAt!.toUtc(), DateTime.utc(2026, 10, 12, 9, 40));                // epoch seconds, not an ISO string
    final m = Membership.fromJson({'subscription': null, 'benefits': []});
    expect(m.subscription, isNull);
  });

  test('requests that create things carry the Idempotency-Key header; customer calls carry the bearer token', () async {
    final b = FakeBackend()..validToken = 'tok-1';
    final c = CommerceFake(b)..makeOrder(7);
    final tokens = MemoryTokens()..token = 'tok-1';
    final api = ApiClient(const AppConfig(apiBaseUrl: 'http://localhost:8000', orgCode: 'DM'), tokens, dio: Dio()..httpClientAdapter = b);
    await OrderRepository(api).startPayment(7, idempotencyKey: 'pay-abc12345');
    final (method, path, headers) = b.log.last;
    expect((method, path), ('POST', '/customer/orders/7/payments'));
    expect(headers['Idempotency-Key'], 'pay-abc12345');
    expect(headers['Authorization'], 'Bearer tok-1');
    expect(c.paymentStarts, 1);
    // catalog calls never send the customer token
    await api.get<List<dynamic>>('/shop/DM/branches');
    expect(b.log.last.$3.containsKey('Authorization'), isFalse);
  });

  test('media paths become absolute; CDN URLs pass through', () {
    final api = ApiClient(const AppConfig(apiBaseUrl: 'https://api.dealsmart.in', orgCode: 'DM'), MemoryTokens());
    expect(api.mediaUrl('/api/v1/media/p/1.webp'), 'https://api.dealsmart.in/api/v1/media/p/1.webp');
    expect(api.mediaUrl('https://cdn.example.com/p/1.webp'), 'https://cdn.example.com/p/1.webp');
  });
}
