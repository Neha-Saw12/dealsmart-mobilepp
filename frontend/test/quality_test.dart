// Product QA: offline and error states, back navigation, session expiry and small-screen layouts across the customer
// journeys (browsing, cart and checkout, tracking, memberships, reviews and returns, support, notifications, account).
import 'package:dealsmart_customer/app.dart';
import 'package:dealsmart_customer/core/providers.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'commerce_test.dart' show settle, signedIn;
import 'release_features_test.dart' show note;

void main() {
  testWidgets('offline: browsing says so plainly and recovers on retry; a signed-in session is kept', (t) async {
    final h = await signedIn(t, setup: (b, c) => b.offline = true);
    expect(h.container.read(sessionProvider).signedIn, isFalse);                     // could not reach the server ...
    expect(await h.container.read(tokenStoreProvider).read(), 'tok-1');                // ... but the session is not thrown away
    await h.go('/categories');
    expect(find.textContaining('You appear to be offline'), findsWidgets);
    expect(find.textContaining('Dio'), findsNothing);
    h.b.offline = false;
    await t.tap(find.text('Retry').first);
    await settle(t);
    expect(find.text('Beverages'), findsWidgets);
    expect(h.container.read(sessionProvider).signedIn, isTrue);                      // back online: the kept session is restored
    expect(h.container.read(sessionProvider).customer!.fullName, 'Asha Rao');
  });

  testWidgets('offline while signed in: orders and inbox show the offline state, not "nothing here", and keep the session', (t) async {
    final h = await signedIn(t, setup: (b, c) => c.makeOrder(45, status: 'confirmed'));
    h.b.offline = true;
    await h.go('/orders');
    expect(find.textContaining('You appear to be offline'), findsWidgets);
    expect(find.text('No orders yet'), findsNothing);
    await h.go('/notifications');
    expect(find.textContaining('You appear to be offline'), findsWidgets);
    expect(find.text('No notifications yet'), findsNothing);
    expect(h.container.read(sessionProvider).signedIn, isTrue);
    h.b.offline = false;
    await t.tap(find.text('Retry').first);
    await settle(t);
    expect(find.textContaining('You appear to be offline'), findsNothing);
  });

  testWidgets('back navigation: product -> back to the list; checkout -> back to the cart; inbox deep link -> back to the inbox', (t) async {
    final h = await signedIn(t, setup: (b, c) {
      c.makeOrder(45, status: 'confirmed');
      c.notifications.add(note(1, 'order.status', 'Order confirmed', {'order_id': 45, 'status': 'confirmed'}));
    });
    await h.go('/categories');
    await t.tap(find.text('Staples').last);
    await settle(t);
    await t.tap(find.text('Chakki Atta 10kg').first);
    await settle(t);
    expect(find.text('Add to cart'), findsOneWidget);
    await t.binding.handlePopRoute();                                                 // Android back
    await settle(t);
    expect(find.text('Add to cart'), findsNothing);
    expect(find.text('Chakki Atta 10kg'), findsWidgets);                               // back on the product list

    h.container.read(routerProvider).push('/cart');
    await settle(t);
    await t.tap(find.byKey(const Key('go-checkout')));
    await settle(t);
    expect(find.text('Order summary'), findsOneWidget);
    await t.binding.handlePopRoute();
    await settle(t);
    expect(find.text('Order summary'), findsNothing);
    expect(find.byKey(const Key('go-checkout')), findsOneWidget);                     // the cart, untouched
    expect(h.calls('POST', '/customer/orders'), isEmpty);                             // backing out never places an order

    await h.go('/notifications');
    await t.tap(find.text('Order confirmed'));
    await settle(t);
    expect(find.text('DM-HYD-1045'), findsWidgets);
    await t.binding.handlePopRoute();
    await settle(t);
    expect(find.text('Order confirmed'), findsOneWidget);                             // back in the inbox
  });

  testWidgets('session expiry mid-checkout returns to sign-in and nothing is ordered', (t) async {
    final h = await signedIn(t);
    h.container.read(routerProvider).push('/cart');
    await settle(t);
    await t.tap(find.byKey(const Key('go-checkout')));
    await settle(t);
    h.b.validToken = null;                                                            // the session ends on the server
    await t.tap(find.byKey(const Key('place-order')));
    await settle(t);
    expect(find.text('Your session ended. Please sign in again.'), findsOneWidget);
    expect(h.c.orders, isEmpty);
  });

  // 320 x 568: the smallest phones still in use (iPhone SE 1st gen class); every screen must lay out without overflow
  for (final route in const ['/home', '/categories', '/search', '/cart', '/checkout', '/orders', '/orders/45', '/orders/45/return', '/returns',
      '/membership', '/notifications', '/support', '/support/new?order=45', '/profile', '/profile/security', '/profile/addresses',
      '/profile/edit', '/reviews', '/help', '/product/10', '/store']) {
    testWidgets('fits a 320x568 screen: $route', (t) async {
      final h = await signedIn(t, size: const Size(320, 568), setup: (b, c) {
        c.makeOrder(45, status: 'delivered', pay: 'paid');
        c.notifications.add(note(1, 'order.status', 'Order delivered', {'order_id': 45, 'status': 'delivered'}));
      });
      h.container.read(routerProvider).push(route);
      await settle(t);
      expect(t.takeException(), isNull, reason: route);
    });
  }

  for (final route in const ['/login', '/register', '/forgot-password', '/onboarding']) {
    testWidgets('fits a 320x568 screen signed out: $route', (t) async {
      final h = await signedIn(t, signIn: false, size: const Size(320, 568));
      h.container.read(routerProvider).go(route);
      await settle(t);
      expect(t.takeException(), isNull, reason: route);
    });
  }
}
