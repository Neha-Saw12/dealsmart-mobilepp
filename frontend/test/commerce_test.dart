import 'dart:convert';
import 'dart:typed_data';

import 'package:dealsmart_customer/app.dart';
import 'package:dealsmart_customer/core/payments.dart';
import 'package:dealsmart_customer/core/providers.dart';
import 'package:dealsmart_customer/features/orders/return_screens.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';

import 'commerce_fake.dart';
import 'fake_backend.dart';

Future<void> settle(WidgetTester t, [int frames = 14]) async {
  for (var i = 0; i < frames; i++) {
    await t.pump(const Duration(milliseconds: 100));
  }
}

/// Scrolls the target's own scrollable so the target sits mid-screen (clear of pinned headers and bottom bars).
Future<void> reveal(WidgetTester t, Finder f) async {
  if (f.evaluate().isEmpty) await t.scrollUntilVisible(f, 250, scrollable: find.byType(Scrollable).hitTestable().first);
  await Scrollable.ensureVisible(t.element(f.first), alignment: 0.5);
  await settle(t, 4);
}

class FakePhotos implements PhotoSource {
  int picks = 0;
  @override
  Future<Uint8List?> pick({required bool camera}) async {
    picks++;
    // a valid 1x1 PNG stands in for the camera; the server validates and re-encodes real images
    return base64Decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==');
  }
}

class Harness {
  Harness(this.t, this.b, this.c, this.gateway, this.container);
  final WidgetTester t;
  final FakeBackend b;
  final CommerceFake c;
  final ScriptedGateway gateway;
  final ProviderContainer container;

  Future<void> go(String loc) async {
    container.read(routerProvider).go(loc);
    await settle(t);
  }

  List<(String, String, Map<String, dynamic>)> calls(String method, String path) =>
      b.log.where((e) => e.$1 == method && e.$2 == path).toList();
}

Future<Harness> signedIn(WidgetTester t, {bool signIn = true, Map<int, int> cart = const {110: 2}, List<Override> extra = const [],
    void Function(FakeBackend b, CommerceFake c)? setup, Size size = const Size(390, 844)}) async {
  t.view.physicalSize = size * 3;
  t.view.devicePixelRatio = 3;
  addTearDown(t.view.reset);
  final b = FakeBackend()
    ..users['asha@example.com'] = {'id': 1, 'full_name': 'Asha Rao', 'email': 'asha@example.com', 'phone': null, 'email_verified': false,
      'phone_verified': false, 'created_at': '2026-10-09T10:00:00Z', 'password': 'correct-horse-1'};
  final tokens = MemoryTokens();
  if (signIn) {
    b.validToken = 'tok-1';
    tokens.token = 'tok-1';
    b.cartStore = 7;
    b.cart.addAll(cart);
  }
  final c = CommerceFake(b);
  setup?.call(b, c);
  final gateway = ScriptedGateway(ScriptedGateway.success);
  final overrides = await testOverrides(b, tokens: tokens, prefs: const {'dm_onboarding_seen': true, 'dm_store_id': 7});
  await t.pumpWidget(ProviderScope(overrides: [
    ...overrides,
    paymentGatewayProvider.overrideWithValue(gateway),
    paymentRunnerProvider.overrideWith((ref) => fastRunner(ref.watch(paymentGatewayProvider))),
    photoSourceProvider.overrideWithValue(FakePhotos()),
    ...extra,
  ], child: const DealsMartApp()));
  await settle(t);
  return Harness(t, b, c, gateway, ProviderScope.containerOf(t.element(find.byType(DealsMartApp))));
}

Future<void> checkoutTo(Harness h, {required String payment}) async {
  await h.go('/cart');
  expect(find.text('Chakki Atta 10kg'), findsOneWidget);
  await h.t.tap(find.byKey(const Key('go-checkout')));
  await settle(h.t);
  expect(find.text('Checkout'), findsWidgets);
  if (payment != 'online') {
    await h.t.tap(find.text('Cash on delivery'));
    await settle(h.t);
  }
}

void main() {
  testWidgets('bottom navigation has five tabs; signed-out Orders tab and protected routes ask to sign in', (t) async {
    final h = await signedIn(t, signIn: false);
    for (final label in ['Home', 'Categories', 'Search', 'Orders', 'Account']) {
      expect(find.text(label), findsWidgets);
    }
    await t.tap(find.text('Orders'));
    await settle(t);
    expect(find.text('Your orders appear here'), findsOneWidget);
    for (final loc in ['/checkout', '/orders/41', '/returns', '/membership/5', '/reviews', '/cart']) {
      await h.go(loc);
      expect(find.widgetWithText(FilledButton, 'Sign in'), findsOneWidget, reason: loc);
    }
    await h.go('/membership');                                                      // plans are public
    expect(find.text('Gold 3 months'), findsOneWidget);
  });

  testWidgets('cash-on-delivery checkout: server quote, one order despite a double tap, then tracking', (t) async {
    final h = await signedIn(t);
    await checkoutTo(h, payment: 'cod');
    expect(find.text('Order summary'), findsOneWidget);
    expect(find.text('₹922.00'), findsWidgets);                                    // 882 + 40 delivery, from the server quote
    expect(find.text('Home'), findsWidgets);                                       // default address
    final place = find.byKey(const Key('place-order'));
    await t.tap(place);
    await t.tap(place, warnIfMissed: false);
    await settle(t);
    final posts = h.calls('POST', '/customer/orders');
    expect(posts.length, lessThanOrEqualTo(2));
    expect(h.c.orders.length, 1);                                                  // same Idempotency-Key -> one order
    expect(posts.map((p) => p.$3['Idempotency-Key']).toSet().length, 1);
    expect(find.textContaining('Order placed!'), findsOneWidget);
    expect(find.text('Tracking'), findsOneWidget);
    expect(find.text('Order placed'), findsOneWidget);
    await reveal(t, find.text('Cancel order'));
    expect(find.text('Cancel order'), findsOneWidget);
    expect(h.gateway.opened, isEmpty);                                             // no payment sheet for cash on delivery
  });

  testWidgets('online payment counts only after the server confirms it', (t) async {
    final h = await signedIn(t);
    await checkoutTo(h, payment: 'online');
    await t.tap(find.byKey(const Key('place-order')));
    await settle(t, 20);
    expect(h.gateway.opened.single.providerOrderId, 'order_P1');                  // values from the server's payment attempt
    expect(h.calls('POST', '/customer/orders/40/payments/verify'), hasLength(1));
    expect(find.text('Payment received and confirmed by DealsMart.'), findsOneWidget);
    expect(find.byKey(const Key('pay-now')), findsNothing);
  });

  testWidgets('gateway "success" without server confirmation is not shown as paid', (t) async {
    final h = await signedIn(t);
    h.c.verifyFails = true;                                                        // e.g. forged / mismatched signature
    await checkoutTo(h, payment: 'online');
    await t.tap(find.byKey(const Key('place-order')));
    await settle(t, 20);
    expect(find.textContaining('confirming your payment'), findsOneWidget);
    expect(find.textContaining('confirmed by DealsMart'), findsNothing);
    expect(h.c.orders[40]!['payment_status'], 'pending');
  });

  testWidgets('cancelled payment can be retried with a new attempt', (t) async {
    final h = await signedIn(t);
    h.gateway.next = (_) => const GatewayFailure('Payment cancelled', cancelled: true);
    await checkoutTo(h, payment: 'online');
    await t.tap(find.byKey(const Key('place-order')));
    await settle(t, 20);
    expect(find.text('Payment cancelled. You have not been charged.'), findsOneWidget);
    h.gateway.next = ScriptedGateway.success;
    await t.tap(find.byKey(const Key('pay-now')));
    await settle(t, 20);
    final starts = h.calls('POST', '/customer/orders/40/payments');
    expect(starts, hasLength(2));
    expect(starts[0].$3['Idempotency-Key'], isNot(starts[1].$3['Idempotency-Key']));
    expect(find.text('Payment received and confirmed by DealsMart.'), findsOneWidget);
  });

  testWidgets('cancel an order with a reason; feedback and complaint go to the order API', (t) async {
    final h = await signedIn(t);
    h.c.makeOrder(41);
    await h.go('/orders/41');
    await reveal(t, find.text('Cancel order'));
    await t.tap(find.text('Cancel order'));
    await settle(t);
    await t.enterText(find.byType(TextField).last, 'Ordered by mistake');
    await t.pump();
    await t.tap(find.widgetWithText(FilledButton, 'Cancel order'));
    await settle(t);
    expect(h.c.orders[41]!['status'], 'cancelled');
    expect(find.textContaining('Reason: Ordered by mistake'), findsOneWidget);

    h.c.makeOrder(42, status: 'delivered');
    await h.go('/orders/42');
    await reveal(t, find.text('Feedback or complaint'));
    await t.tap(find.text('Feedback or complaint'));
    await settle(t);
    await t.tap(find.text('Complaint'));
    await settle(t);
    await t.enterText(find.widgetWithText(TextField, 'What went wrong?'), 'Packet was torn');
    await t.pump();
    await t.tap(find.widgetWithText(FilledButton, 'Send complaint'));
    await settle(t);
    expect(h.c.feedback.single['kind'], 'complaint');
    expect(h.c.feedback.single['comment'], 'Packet was torn');
  });

  testWidgets('return request: eligibility from the server, required photo, idempotent submit, tracking', (t) async {
    final h = await signedIn(t);
    h.c.makeOrder(43, status: 'delivered');
    await h.go('/orders/43/return');
    expect(find.text('Photo required'), findsOneWidget);
    await t.tap(find.text('Select'));
    await settle(t);
    final submit = find.byKey(const Key('submit-return'));
    await reveal(t, submit);
    expect(t.widget<FilledButton>(submit).onPressed, isNull);                      // photo still missing
    await t.tap(find.text('Wrong item delivered'));
    await t.tap(find.text('Camera'));
    await settle(t);
    await reveal(t, submit);
    await t.tap(submit);
    await settle(t);
    final body = h.c.returnBodies.single;
    expect(body['reason'], 'wrong_item');
    expect((body['items'] as List).single, {'order_item_id': 900, 'quantity': 1});
    expect((body['images_base64'] as List), hasLength(1));
    expect(body['_key'], startsWith('return-'));
    expect(find.text('RMA-30'), findsWidgets);
    expect(find.text('Progress'), findsOneWidget);
  });

  testWidgets('membership: join, pay, activated only after verification; free delivery at checkout', (t) async {
    final h = await signedIn(t);
    await h.go('/membership');
    expect(find.text('Free delivery · On orders of ₹199.00 or more'), findsOneWidget);
    await t.tap(find.byKey(const Key('join-1')));
    await settle(t, 20);
    expect(h.calls('POST', '/customer/subscriptions').single.$3['Idempotency-Key'], startsWith('membership-'));
    expect(h.calls('POST', '/customer/subscriptions/5/payments/verify'), hasLength(1));
    expect(find.text('Payment confirmed. Your membership benefits are active.'), findsOneWidget);
    expect(find.text('Active benefits'), findsOneWidget);
    await checkoutTo(h, payment: 'cod');
    expect(find.text('Membership benefit: free delivery'), findsOneWidget);
    expect(find.text('Free'), findsOneWidget);
  });

  testWidgets('product page shows server ratings and posts a review', (t) async {
    final h = await signedIn(t);
    await h.go('/product/10');
    await reveal(t, find.text('Ratings & reviews'));
    expect(find.text('Good grain'), findsOneWidget);
    expect(find.text('Verified purchase'), findsOneWidget);
    await t.tap(find.byKey(const Key('write-review')));
    await settle(t);
    await t.tap(find.byKey(const Key('star-5')));
    await t.enterText(find.widgetWithText(TextField, 'Your review (optional)'), 'Excellent');
    await t.tap(find.byKey(const Key('submit-review')));
    await settle(t);
    final posted = h.c.reviews.last;
    expect(posted['rating'], 5);
    expect(posted['body'], 'Excellent');
  });

  testWidgets('category "In stock" filter is applied by the server for the chosen store', (t) async {
    final h = await signedIn(t);
    await h.go('/categories/1');
    await t.tap(find.widgetWithText(FilterChip, 'In stock'));
    await settle(t);
    final q = h.b.queries.lastWhere((q) => q.containsKey('category_id'));
    expect(q['in_stock'], true);
    expect(q['location_id'], 7);
  });

  testWidgets('a 401 while viewing orders ends the session and returns to sign-in', (t) async {
    final h = await signedIn(t);
    h.c.makeOrder(44);
    h.b.validToken = 'rotated';                                                    // server revoked the token
    await h.go('/orders');
    await settle(t);
    expect(find.text('Your session ended. Please sign in again.'), findsOneWidget);
  });

  testWidgets('reorder / buy again from delivered order adds items to cart and navigates to cart', (t) async {
    final h = await signedIn(t);
    h.c.makeOrder(46, status: 'delivered');
    await h.go('/orders/46');
    await reveal(t, find.byKey(const Key('reorder-button')));
    expect(find.byKey(const Key('reorder-button')), findsOneWidget);
    await t.tap(find.byKey(const Key('reorder-button')));
    await settle(t);
    expect(h.calls('POST', '/customer/orders/46/reorder'), hasLength(1));
    expect(find.text('Your cart'), findsOneWidget);
  });

  testWidgets('wishlist displays empty state when no items are saved', (t) async {
    final h = await signedIn(t);
    await h.go('/wishlist');
    await settle(t);
    expect(find.text('Your Wishlist is Empty'), findsOneWidget);
    expect(find.text('Explore Products'), findsOneWidget);
  });

  testWidgets('wishlist displays saved products and allows moving items to cart', (t) async {
    final h = await signedIn(t);
    // Add product 10 to favorites
    h.container.read(favoritesProvider.notifier).toggle(10);
    await h.go('/wishlist');
    await settle(t);
    expect(find.text('Basmati Rice 5kg'), findsOneWidget);
    expect(find.text('Move In-Stock to Cart'), findsOneWidget);
    await t.tap(find.text('Move In-Stock to Cart'));
    await settle(t);
    expect(find.textContaining('Added 1 item(s) to your cart'), findsOneWidget);
  });

  testWidgets('checkout applies coupon discount and updates order total, and can be removed', (t) async {
    final h = await signedIn(t);
    await checkoutTo(h, payment: 'cod');
    expect(find.text('₹922.00'), findsWidgets); // base 882 + 40

    // Reveal the coupon input
    await reveal(t, find.byKey(const Key('coupon-input')));
    expect(find.byKey(const Key('coupon-input')), findsOneWidget);

    // Apply WELCOME50
    await t.enterText(find.byKey(const Key('coupon-input')), 'welcome50');
    await t.tap(find.byKey(const Key('apply-coupon-button')));
    await settle(t);

    // Verify discount row and updated total
    expect(find.text('Discount (WELCOME50)'), findsOneWidget);
    expect(find.text('- ₹50.00'), findsOneWidget);
    expect(find.text('₹872.00'), findsWidgets);
    expect(find.text('Remove'), findsOneWidget);

    // Remove the coupon
    await t.tap(find.byKey(const Key('remove-coupon-button')));
    await settle(t);

    // Total reverts to ₹922.00
    expect(find.text('Discount (WELCOME50)'), findsNothing);
    expect(find.text('₹922.00'), findsWidgets);
  });
}

