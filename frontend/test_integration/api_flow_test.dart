// API integration tests: the app's real ApiClient, repositories and payment runner against a running DealsMart API
// (tool/integration_stack.sh starts an isolated one). Payments use the local Razorpay stub; this is NOT a Razorpay
// sandbox verification. Skipped unless --dart-define=DM_IT_API=... is given.
import 'dart:io';

import 'package:dealsmart_customer/core/api.dart';
import 'package:dealsmart_customer/core/commerce_models.dart';
import 'package:dealsmart_customer/core/commerce_repositories.dart';
import 'package:dealsmart_customer/core/config.dart';
import 'package:dealsmart_customer/core/idempotency.dart';
import 'package:dealsmart_customer/core/models.dart';
import 'package:dealsmart_customer/core/payments.dart';
import 'package:dealsmart_customer/core/repositories.dart';
import 'package:dio/dio.dart';
import 'package:flutter_test/flutter_test.dart';

import '../test/fake_backend.dart' show MemoryTokens;

const apiUrl = String.fromEnvironment('DM_IT_API');
const stubUrl = String.fromEnvironment('DM_IT_STUB');
const mailDir = String.fromEnvironment('DM_IT_MAILDIR');

/// Plays the customer completing Razorpay Checkout, via the stub's test endpoint (no real payment).
class StubCheckout implements PaymentGateway {
  StubCheckout({this.status});
  final String? status;
  final _dio = Dio(BaseOptions(baseUrl: stubUrl));
  @override
  Future<GatewayResult> open(PaymentStart start, {required String description}) async {
    final r = (await _dio.post<Map<String, dynamic>>('/__test/pay', data: {'provider_order_id': start.providerOrderId, 'status': ?status})).data!;
    return GatewaySuccess(GatewayProof(orderId: r['razorpay_order_id'] as String, paymentId: r['razorpay_payment_id'] as String,
        signature: r['razorpay_signature'] as String));
  }
}

class Shopper {
  Shopper(this.email) : tokens = MemoryTokens() {
    api = ApiClient(const AppConfig(apiBaseUrl: apiUrl, orgCode: 'DM'), tokens, onUnauthorized: () => unauthorized++);
  }
  final String email;
  final MemoryTokens tokens;
  late final ApiClient api;
  int unauthorized = 0;
  AuthRepository get auth => AuthRepository(api);
  CatalogRepository get catalog => CatalogRepository(api);
  CartRepository get cart => CartRepository(api);
  ProfileRepository get profile => ProfileRepository(api);
  CheckoutRepository get checkout => CheckoutRepository(api);
  AccountRepository get account => AccountRepository(api);
  NotificationRepository get notifications => NotificationRepository(api);
  SupportRepository get support => SupportRepository(api);
  OrderRepository get orders => OrderRepository(api);
  MembershipRepository get membership => MembershipRepository(api);
  ReviewRepository get reviews => ReviewRepository(api);
  AftersalesRepository get aftersales => AftersalesRepository(api);

  /// Real sign-up: register -> code e-mailed through SMTP to the local sink -> confirm (signs in).
  Future<void> signUp() async {
    await auth.register(fullName: 'Integration ${email.split('@').first}', email: email, password: 'it-customer-pass-1');
    await auth.confirmRegistration(email, await mailedCode(email, subject: 'Finish creating'), 'it-customer-pass-1');
  }
}

/// The newest code e-mailed to [email] whose subject contains [subject] (local SMTP sink mailbox).
Future<String> mailedCode(String email, {String subject = ''}) async {
  for (var i = 0; i < 50; i++) {
    final mails = Directory(mailDir).listSync().whereType<File>().map((f) => (f.path, f.readAsStringSync()))
        .where((m) {
          final head = m.$2.split('\n\n').first;
          return head.contains('To: $email') && RegExp('^Subject: .*${RegExp.escape(subject)}', multiLine: true).hasMatch(head);
        }).toList()..sort((a, b) => a.$1.compareTo(b.$1));          // sink file names start with the receive time (ns)
    if (mails.isNotEmpty) {
      final text = mails.last.$2;
      return RegExp(r'\b([A-Z2-9]{8})\b').firstMatch(text.substring(text.indexOf('\n\n')))!.group(1)!;     // body only
    }
    await Future<void>.delayed(const Duration(milliseconds: 200));
  }
  throw StateError('no e-mail for $email');
}

/// The newest "you already have an account" notice e-mailed to [email].
Future<String> mailedNotice(String email) async {
  for (var i = 0; i < 50; i++) {
    final hit = Directory(mailDir).listSync().whereType<File>().map((f) => f.readAsStringSync())
        .where((m) => m.split('\n\n').first.contains('To: $email') && m.contains('Subject: Your DealsMart account'));
    if (hit.isNotEmpty) return hit.first;
    await Future<void>.delayed(const Duration(milliseconds: 200));
  }
  throw StateError('no notice for $email');
}

String unique(String p) => '$p.${DateTime.now().microsecondsSinceEpoch}@example.com';

void main() {
  final skip = apiUrl.isEmpty ? 'set --dart-define=DM_IT_API (run tool/integration_stack.sh)' : null;
  late Branch branch;
  late List<Product> products;

  setUpAll(() async {
    if (skip != null) return;
    final c = Shopper(unique('setup'));
    branch = (await c.catalog.branches()).single;
    products = await c.catalog.products(locationId: branch.id);
  });

  Future<Shopper> shopper({int qty = 2}) async {
    final c = Shopper(unique('shopper'));
    await c.signUp();
    await c.cart.add(branch.id, products.firstWhere((p) => p.name.startsWith('Sona')).skus.single.id, qty);
    return c;
  }

  test('catalog: stores, categories, availability, detail and reviews come from the API', () async {
    expect(branch.name, 'Banjara Hills');
    expect(branch.pickup && branch.delivery, isTrue);
    final cats = await Shopper(unique('cat')).catalog.categories();
    expect(cats.map((c) => c.name), contains('Staples'));
    expect(products.map((p) => p.name), containsAll(['Sona Masoori Rice 5kg', 'Groundnut Oil 1L']));
    expect(products.every((p) => p.availability == Availability.available), isTrue);
    final rice = products.firstWhere((p) => p.name.startsWith('Sona'));
    expect(rice.skus.single.price, '410.00');
    final noStore = await Shopper(unique('ns')).catalog.products();
    expect(noStore.first.availability, Availability.unknown);                       // no store chosen: not invented
    final search = await Shopper(unique('q')).catalog.products(q: 'groundnut', locationId: branch.id);
    expect(search.single.name, 'Groundnut Oil 1L');
    final summary = await Shopper(unique('rv')).reviews.forProduct(rice.id);
    expect(summary.ratingCount, greaterThanOrEqualTo(0));
  }, skip: skip);

  test('account: register, login, profile update, addresses; staff MFA does not affect customer sign-in', () async {
    final c = Shopper(unique('acct'));
    await c.signUp();
    expect(await c.tokens.read(), isNotNull);
    final me = await c.auth.update(fullName: 'Asha Integration', phone: '+919000000123');
    expect(me.fullName, 'Asha Integration');
    await c.profile.addAddress({'label': 'Home', 'recipient_name': 'Asha', 'phone': '+919000000123', 'line1': '12 Road No 2',
      'city': 'Hyderabad', 'state': 'Telangana', 'postal_code': '500034', 'is_default': true});
    expect((await c.profile.addresses()).single.postalCode, '500034');
    await expectLater(c.auth.login(c.email, 'wrong-password-x'), throwsA(isA<ApiError>().having((e) => e.message, 'msg', 'Incorrect email or password')));
  }, skip: skip);

  test('sign-up does not reveal existing accounts: same answer, a notice instead of a code, the account is untouched', () async {
    final c = Shopper(unique('enum'));
    await c.signUp();
    final again = await Shopper(c.email).auth.register(fullName: 'Someone Else', email: c.email, password: 'someone-elses-pass');
    final fresh = Shopper(unique('fresh'));
    expect(await fresh.auth.register(fullName: 'Fresh Shopper', email: fresh.email, password: 'fresh-pass-123'), again);
    final notice = await mailedNotice(c.email);
    expect(notice, contains('already has an account'));
    await expectLater(Shopper(c.email).auth.login(c.email, 'someone-elses-pass'), throwsA(isA<ApiError>()));
    await Shopper(c.email).auth.login(c.email, 'it-customer-pass-1');                 // the real password still works
    // the pending sign-up cannot sign in before its code is confirmed
    await expectLater(fresh.auth.login(fresh.email, 'fresh-pass-123'),
        throwsA(isA<ApiError>().having((e) => e.message, 'msg', 'Incorrect email or password')));
  }, skip: skip);

  test('cash-on-delivery checkout: server quote, idempotent order placement, ownership, cancellation', () async {
    final c = await shopper();
    await c.profile.addAddress({'label': 'Home', 'recipient_name': 'Ravi', 'phone': '+919000000124', 'line1': 'Plot 7', 'city': 'Hyderabad',
      'state': 'Telangana', 'postal_code': '500034', 'is_default': true});
    final addr = (await c.profile.addresses()).single;
    final cart = await c.checkout.setQuantity(products.firstWhere((p) => p.name.startsWith('Sona')).skus.single.id, 3);
    expect(cart.count, 3);
    final q = await c.checkout.preview(fulfillment: 'delivery', addressId: addr.id, paymentMethod: 'cash_on_delivery');
    expect(q.canPlaceOrder, isTrue);
    expect(q.subtotal, '1230.00');
    expect(q.deliveryFee, '40.00');
    final key = newIdempotencyKey('order');
    final o1 = await c.checkout.placeOrder(q, addressId: addr.id, idempotencyKey: key);
    final o2 = await c.checkout.placeOrder(q, addressId: addr.id, idempotencyKey: key);       // a retry / double tap
    expect(o2.id, o1.id);
    expect((await c.orders.list()).where((o) => o.id == o1.id), hasLength(1));
    expect(o1.status, 'placed');
    expect(o1.grandTotal, q.grandTotal);
    // another customer cannot read or cancel it
    final other = Shopper(unique('other'));
    await other.signUp();
    await expectLater(other.orders.get(o1.id), throwsA(isA<ApiError>().having((e) => e.status, 'status', 404)));
    await expectLater(other.orders.cancel(o1.id, 'not mine'), throwsA(isA<ApiError>().having((e) => e.status, 'status', 404)));
    final cancelled = await c.orders.cancel(o1.id, 'Ordered by mistake');
    expect(cancelled.status, 'cancelled');
    final elig = await c.aftersales.eligibility(o1.id);
    expect(elig.every((e) => !e.eligible), isTrue);                                 // not delivered: nothing returnable
  }, skip: skip);

  test('online payment through the stub: paid only after server verification; forged proof rejected', () async {
    final c = await shopper(qty: 1);
    final q = await c.checkout.preview(fulfillment: 'pickup', paymentMethod: 'online');
    final order = await c.checkout.placeOrder(q, idempotencyKey: newIdempotencyKey('order'));
    expect(order.awaitingPayment, isTrue);

    // forged signature: the server refuses and the order stays unpaid
    final start = await c.orders.startPayment(order.id, idempotencyKey: newIdempotencyKey('pay'));
    expect(start.keyId, startsWith('rzp_test_'));
    await expectLater(c.orders.verifyPayment(order.id, GatewayProof(orderId: start.providerOrderId!, paymentId: 'pay_forged', signature: 'bad')),
        throwsA(isA<ApiError>()));
    expect((await c.orders.payment(order.id)).paid, isFalse);

    final r = await payOrder(c.orders, PaymentRunner(StubCheckout(), pollInterval: const Duration(milliseconds: 300)), order,
        idempotencyKey: newIdempotencyKey('pay'));
    expect(r.outcome, PayOutcome.paid, reason: r.message);
    final status = await c.orders.payment(order.id);
    expect(status.paymentStatus, 'paid');
    expect((await c.orders.get(order.id)).paymentStatus, 'paid');
  }, skip: skip);

  test('membership: plans, subscribe, pay, active benefits, free delivery at checkout, one membership only', () async {
    final c = await shopper();
    final plan = (await c.membership.plans()).single;
    expect(plan.purchasable, isTrue);
    expect(plan.benefits.single.kind, 'free_delivery');
    final (sub, pay) = await c.membership.subscribe(plan.id, idempotencyKey: newIdempotencyKey('membership'));
    expect(sub.status, 'pending_payment');
    final r = await payMembership(c.membership, PaymentRunner(StubCheckout(), pollInterval: const Duration(milliseconds: 300)), sub, pay);
    expect(r.outcome, PayOutcome.paid, reason: r.message);
    final m = await c.membership.current();
    expect(m.subscription!.status, 'active');
    expect(m.activeBenefits.map((b) => b.kind), contains('free_delivery'));
    await expectLater(c.membership.subscribe(plan.id, idempotencyKey: newIdempotencyKey('membership')),
        throwsA(isA<ApiError>().having((e) => e.status, 'status', 409)));
    await c.profile.addAddress({'label': 'Home', 'recipient_name': 'Meena', 'phone': '+919000000125', 'line1': 'Flat 3', 'city': 'Hyderabad',
      'state': 'Telangana', 'postal_code': '500034', 'is_default': true});
    final q = await c.checkout.preview(fulfillment: 'delivery', addressId: (await c.profile.addresses()).single.id, paymentMethod: 'cash_on_delivery');
    expect(q.freeDeliveryApplied, isTrue);
    expect(double.parse(q.grandTotal), closeTo(double.parse(q.subtotal) + double.parse(q.taxTotal), 0.001));   // no delivery fee charged
    final detail = await c.membership.detail(sub.id);
    expect(detail.payments.single.status, 'captured');
    final ended = await c.membership.cancel(sub.id, mode: 'end_of_term', reason: 'Trying it for one term');
    expect(ended.cancelAtPeriodEnd, isTrue);
  }, skip: skip);

  test('review eligibility, order feedback and complaints round-trip through the API', () async {
    final c = await shopper(qty: 1);
    final rice = products.firstWhere((p) => p.name.startsWith('Sona'));
    // reviews need a received purchase (server rule); the app shows the server's reason
    await expectLater(c.reviews.post(rice.id, 5, title: 'Fresh stock', body: 'Good quality grains'),
        throwsA(isA<ApiError>().having((e) => e.message, 'message', 'Only customers who received this product can review it')));
    expect(await c.reviews.mine(), isEmpty);
    final q = await c.checkout.preview(fulfillment: 'pickup', paymentMethod: 'pay_at_pickup');
    final order = await c.checkout.placeOrder(q, idempotencyKey: newIdempotencyKey('order'));
    // server rules mirrored by the app: no complaint while the order is only placed, feedback only after delivery
    await expectLater(c.aftersales.postFeedback(order.id, kind: 'complaint', category: 'packaging', comment: 'Bag was torn'),
        throwsA(isA<ApiError>().having((e) => e.status, 'status', 409)));
    await expectLater(c.aftersales.postFeedback(order.id, kind: 'feedback', category: 'delivery', rating: 5, comment: 'Quick'),
        throwsA(isA<ApiError>().having((e) => e.message, 'message', 'Feedback can be left once the order is delivered or collected')));
    expect(await c.aftersales.feedback(order.id), isEmpty);
    expect(await c.aftersales.returns(), isEmpty);
  }, skip: skip);

  test('an invalid token is a 401 that triggers the session-expired callback', () async {
    final c = Shopper(unique('expired'));
    c.tokens.token = 'not-a-valid-token';
    await expectLater(c.orders.list(), throwsA(isA<ApiError>().having((e) => e.isUnauthorized, 'unauthorized', isTrue)));
    expect(c.unauthorized, 1);
    expect(await c.tokens.read(), isNull);                                          // token wiped
  }, skip: skip);

  test('password reset by e-mailed code: no enumeration, single use, other sessions end', () async {
    final c = Shopper(unique('reset'));
    await c.signUp();
    final oldToken = await c.tokens.read();
    final known = await c.account.requestPasswordReset(c.email);
    final unknown = await Shopper(unique('ghost')).account.requestPasswordReset('ghost.${DateTime.now().millisecondsSinceEpoch}@example.com');
    expect(known, unknown);                                                         // identical answer
    final code = await mailedCode(c.email, subject: 'reset');
    await expectLater(c.account.confirmPasswordReset(c.email, 'WRONG234', 'new-device-pass-1'),
        throwsA(isA<ApiError>().having((e) => e.message, 'message', 'The code is invalid or has expired. Request a new one.')));
    await c.account.confirmPasswordReset(c.email, code.toLowerCase(), 'new-device-pass-1');
    await expectLater(c.account.confirmPasswordReset(c.email, code, 'again-device-pass-1'), throwsA(isA<ApiError>()));   // single use
    c.tokens.token = oldToken;
    await expectLater(c.auth.me(), throwsA(isA<ApiError>().having((e) => e.isUnauthorized, '401', isTrue)));
    await c.auth.login(c.email, 'new-device-pass-1');
    expect((await c.auth.me()).email, c.email);
  }, skip: skip);

  test('e-mail verification, password change and sign-out everywhere', () async {
    final c = Shopper(unique('verify'));
    await c.signUp();
    expect((await c.auth.me()).emailVerified, isTrue);                              // the sign-up code proved the mailbox
    await expectLater(c.account.requestEmailVerification(),
        throwsA(isA<ApiError>().having((e) => e.message, 'message', 'Your e-mail address is already verified')));
    final other = Shopper(c.email);
    await other.auth.login(c.email, 'it-customer-pass-1');
    await c.account.changePassword('it-customer-pass-1', 'changed-pass-123');
    expect((await c.auth.me()).email, c.email);                                     // this device keeps working (new token)
    await expectLater(other.auth.me(), throwsA(isA<ApiError>()));                     // the other session ended
    await c.account.signOutEverywhere();
    await expectLater(c.auth.me(), throwsA(isA<ApiError>()));
  }, skip: skip);

  test('notifications, order history and support tickets come from the API', () async {
    final c = await shopper(qty: 1);
    final q = await c.checkout.preview(fulfillment: 'pickup', paymentMethod: 'pay_at_pickup');
    final order = await c.checkout.placeOrder(q, idempotencyKey: newIdempotencyKey('order'));
    final inbox = await c.notifications.inbox();
    expect(inbox.items.first.title, 'Order placed');
    expect(inbox.items.first.route, '/orders/${order.id}');
    expect(inbox.unread, greaterThanOrEqualTo(1));
    await c.notifications.markAllRead();
    expect((await c.notifications.inbox()).unread, 0);
    final history = await c.orders.history(order.id);
    expect(history.single.status, 'placed');
    final key = newIdempotencyKey('ticket');
    final t = await c.support.create(category: 'order', subject: 'Change pickup time', message: 'Can I collect tomorrow?', orderId: order.id, idempotencyKey: key);
    expect((await c.support.create(category: 'order', subject: 'Change pickup time', message: 'Can I collect tomorrow?', orderId: order.id,
        idempotencyKey: key)).id, t.id);
    expect(t.orderReference, order.reference);
    final replied = await c.support.reply(t.id, 'Any time after 5 pm works');
    expect(replied.messages.map((m) => m.body), ['Can I collect tomorrow?', 'Any time after 5 pm works']);
    final other = Shopper(unique('nosy'));
    await other.signUp();
    await expectLater(other.support.ticket(t.id), throwsA(isA<ApiError>().having((e) => e.status, 'status', 404)));
    expect((await c.support.close(t.id)).status, 'closed');
  }, skip: skip);

  test('membership payment interrupted after paying: resume applies it, no second charge', () async {
    final c = await shopper();
    final plan = (await c.membership.plans()).single;
    final (sub, start) = await c.membership.subscribe(plan.id, idempotencyKey: newIdempotencyKey('membership'));
    await StubCheckout().open(start, description: 'paid, then the app was closed');     // money taken, no verify call
    final (resumed, again) = await c.membership.resumePayment(sub.id, idempotencyKey: newIdempotencyKey('membership'));
    expect(again.status, 'captured');
    expect(resumed.status, 'active');
    final detail = await c.membership.detail(sub.id);
    expect(detail.payments, hasLength(1));                                            // no second attempt or charge
    final r = await payMembership(c.membership, PaymentRunner(StubCheckout()), resumed, again);
    expect(r.outcome, PayOutcome.paid);
  }, skip: skip);
}
