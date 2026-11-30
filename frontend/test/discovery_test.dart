import 'package:dealsmart_customer/app.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';

import 'fake_backend.dart';

Future<void> settle(WidgetTester t, [int frames = 12]) async {
  for (var i = 0; i < frames; i++) {
    await t.pump(const Duration(milliseconds: 100));
  }
}

Future<ProviderContainer> start(
  WidgetTester t,
  FakeBackend b, {
  MemoryTokens? tokens,
  Map<String, Object> prefs = const {'dm_onboarding_seen': true},
  Size size = const Size(390, 844),
}) async {
  t.view.physicalSize = size * 3;
  t.view.devicePixelRatio = 3;
  addTearDown(t.view.reset);
  final overrides = await testOverrides(b, tokens: tokens, prefs: prefs);
  await t.pumpWidget(ProviderScope(overrides: overrides, child: const DealsMartApp()));
  await settle(t);
  return ProviderScope.containerOf(t.element(find.byType(DealsMartApp)));
}

void main() {
  testWidgets('dynamic homepage banner renders backend data and navigates on tap', (t) async {
    final b = FakeBackend();
    await start(t, b);

    // Dynamic banner should show title and cta
    expect(find.text('Groceries for a Healthier Tomorrow'), findsOneWidget);
    expect(find.text('FRESHNESS DELIVERED'), findsOneWidget);
    expect(find.text('Shop Now'), findsWidgets);

    // Tap CTA -> navigates to category 2
    await t.tap(find.widgetWithText(InkWell, 'Shop Now').first);
    await settle(t);

    // Should navigate into category
    expect(find.text('Rice & Atta'), findsWidgets);
  });

  testWidgets('fallback hero banner renders safely when banners list is empty', (t) async {
    final b = FakeBackend();
    b.extra = (method, path, body, query, authed, headers) {
      if (path == '/shop/DM/banners') {
        return b.json([]);
      }
      return null;
    };

    await start(t, b);

    // Fallback banner displays without throwing errors
    expect(find.text('FRESHNESS DELIVERED'), findsOneWidget);
    expect(find.text('Shop by category'), findsOneWidget);
  });

  testWidgets('recently viewed products displayed for signed-in customer and can be cleared', (t) async {
    final b = FakeBackend();
    b.users['shopper@dealsmart.test'] = {
      'id': 1,
      'full_name': 'Aarav Patel',
      'email': 'shopper@dealsmart.test',
      'phone': '+919876543210',
      'email_verified': true,
      'phone_verified': true,
    };
    b.validToken = 'tok-1';
    b.recentlyViewedIds.addAll([11, 10]);

    await start(t, b, tokens: MemoryTokens()..token = 'tok-1');

    // Scroll down so Recently viewed is rendered in viewport
    await t.drag(find.byType(CustomScrollView), const Offset(0, -500));
    await settle(t);
    expect(find.text('Recently viewed'), findsOneWidget);
    expect(find.text('Chakki Atta 10kg'), findsWidgets);

    await t.tap(find.widgetWithText(InkWell, 'Clear'));
    await settle(t);

    expect(find.text('Clear Browsing History?'), findsOneWidget);

    // Tap Clear History button
    await t.tap(find.text('Clear History'));
    await settle(t);

    // History is cleared in backend
    expect(b.recentlyViewedIds, isEmpty);
    // Recently viewed section disappears
    expect(find.text('Recently viewed'), findsNothing);
  });

  testWidgets('recently viewed row is hidden for anonymous users', (t) async {
    final b = FakeBackend();
    b.recentlyViewedIds.addAll([11]);

    await start(t, b); // No auth token

    expect(find.text('Recently viewed'), findsNothing);
  });

  testWidgets('recommended for you rail displays curated products with badge', (t) async {
    final b = FakeBackend();
    await start(t, b);

    // Recommended for you section should be rendered on Home
    await t.drag(find.byType(CustomScrollView), const Offset(0, -200));
    await settle(t);
    expect(find.text('Recommended for you'), findsOneWidget);
    expect(find.text('Curated based on your browsing and preferences'), findsOneWidget);
    expect(find.text('Curated'), findsWidgets);
  });

  testWidgets('smart search shows suggestions while typing, applies price filter, and handles no results', (t) async {
    final b = FakeBackend();
    await start(t, b);

    // Tap Search tab in navigation
    await t.tap(find.text('Search'));
    await settle(t);

    // Type query "tea" into search field
    await t.enterText(find.byType(TextField), 'tea');
    await settle(t, 6); // Wait for debounce

    // Suggestions list shows "Masala Tea 250g"
    expect(find.text('Masala Tea 250g'), findsWidgets);

    // Tap suggestion to search
    await t.tap(find.text('Masala Tea 250g').first);
    await settle(t);

    expect(find.text('Showing results for "Masala Tea 250g"'), findsOneWidget);

    // Test Price Filter
    expect(find.text('Price'), findsOneWidget);
    await t.tap(find.text('Price'));
    await settle(t);

    expect(find.text('Filter by Price'), findsOneWidget);
    await t.tap(find.text('Under ₹50'));
    await settle(t);

    // Price chip label updates to "Under ₹50"
    expect(find.text('Under ₹50'), findsOneWidget);

    // Search for a non-existent item to test no-results suggestions
    await t.enterText(find.byType(TextField), 'xyznonexistentitem');
    await t.testTextInput.receiveAction(TextInputAction.search);
    await settle(t, 6);

    expect(find.text('Try searching for:'), findsOneWidget);
    expect(find.text('Basmati Rice'), findsWidgets);
  });
}
