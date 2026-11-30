import 'package:dealsmart_customer/app.dart';
import 'package:dealsmart_customer/core/providers.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';

import 'fake_backend.dart';

/// Pumps frames for a while (looping skeleton / progress animations never "settle").
Future<void> settle(WidgetTester t, [int frames = 12]) async {
  for (var i = 0; i < frames; i++) {
    await t.pump(const Duration(milliseconds: 100));
  }
}

Future<ProviderContainer> start(WidgetTester t, FakeBackend b, {MemoryTokens? tokens, Map<String, Object> prefs = const {'dm_onboarding_seen': true},
    Size size = const Size(390, 844)}) async {
  t.view.physicalSize = size * 3;
  t.view.devicePixelRatio = 3;
  addTearDown(t.view.reset);
  final overrides = await testOverrides(b, tokens: tokens, prefs: prefs);
  await t.pumpWidget(ProviderScope(overrides: overrides, child: const DealsMartApp()));
  await settle(t);
  return ProviderScope.containerOf(t.element(find.byType(DealsMartApp)));
}

FakeBackend withUser() => FakeBackend()
  ..users['asha@example.com'] = {'id': 1, 'full_name': 'Asha Rao', 'email': 'asha@example.com', 'phone': null, 'email_verified': false,
    'phone_verified': false, 'created_at': '2026-10-09T10:00:00Z', 'password': 'correct-horse-1'};

void main() {
  testWidgets('first launch shows onboarding, then the home screen with real catalog data', (t) async {
    await start(t, FakeBackend(), prefs: const {});
    expect(find.text('Your DealsMart store'), findsOneWidget);
    await t.tap(find.text('Skip'));
    await settle(t);
    expect(find.text('Shop by category'), findsOneWidget);
    expect(find.text('Staples'), findsWidgets);
    expect(find.text('Choose your store'), findsOneWidget);
    await t.scrollUntilVisible(find.text('Recently added'), 300, scrollable: find.byType(Scrollable).first);
    await settle(t);
    expect(find.text('Basmati Rice 5kg'), findsWidgets);           // no store yet: availability is unknown, not invented
    expect(find.textContaining('%'), findsNothing);                     // no fake discounts
  });

  testWidgets('login: wrong password shows the server message, then signs in', (t) async {
    final b = withUser();
    await start(t, b);
    await t.tap(find.text('Account'));
    await settle(t);
    await t.tap(find.text('Sign in'));
    await settle(t);
    await t.enterText(find.widgetWithText(TextFormField, 'Email'), 'asha@example.com');
    await t.enterText(find.widgetWithText(TextFormField, 'Password'), 'wrong-password');
    await t.tap(find.widgetWithText(FilledButton, 'Sign in'));
    await settle(t);
    expect(find.byKey(const Key('auth-error')), findsOneWidget);
    expect(find.text('Incorrect email or password'), findsOneWidget);
    await t.enterText(find.widgetWithText(TextFormField, 'Password'), 'correct-horse-1');
    await t.tap(find.widgetWithText(FilledButton, 'Sign in'));
    await settle(t);
    expect(find.text('Asha Rao'), findsOneWidget);                     // returned to the profile tab, signed in
  });

  testWidgets('registration validates locally, confirms the e-mailed code, creates the account and asks for a store', (t) async {
    final b = FakeBackend();
    await start(t, b);
    final c = ProviderScope.containerOf(t.element(find.byType(DealsMartApp)));
    c.read(routerProvider).go('/register');
    await settle(t);
    await t.enterText(find.widgetWithText(TextFormField, 'Full name'), 'Ravi Kumar');
    await t.enterText(find.widgetWithText(TextFormField, 'Email'), 'ravi@example.com');
    await t.enterText(find.widgetWithText(TextFormField, 'Password'), 'short');
    await t.tap(find.widgetWithText(FilledButton, 'Create account'));
    await settle(t);
    expect(find.text('Use at least 10 characters'), findsOneWidget);
    expect(b.users, isEmpty);
    await t.enterText(find.widgetWithText(TextFormField, 'Password'), 'long-enough-pass');
    await t.tap(find.widgetWithText(FilledButton, 'Create account'));
    await settle(t);
    expect(b.users, isEmpty);                                          // nothing exists until the e-mailed code is confirmed
    expect(find.text(FakeBackend.registerMessage), findsOneWidget);
    await t.enterText(find.widgetWithText(TextFormField, 'Code from the e-mail'), 'WRONG234');
    await t.tap(find.widgetWithText(FilledButton, 'Confirm and sign in'));
    await settle(t);
    expect(find.text('The code is invalid or has expired. Request a new one.'), findsOneWidget);
    await t.enterText(find.widgetWithText(TextFormField, 'Code from the e-mail'), 'abcd2345');     // case-insensitive entry
    expect(find.widgetWithText(FilledButton, 'Confirm and sign in').hitTestable(), findsOneWidget);   // fits a 390x844 phone
    await t.tap(find.widgetWithText(FilledButton, 'Confirm and sign in'));
    await settle(t);
    expect(b.users.keys, ['ravi@example.com']);
    expect(b.users['ravi@example.com']!['password'], 'long-enough-pass');
    expect(find.text('Choose your store'), findsOneWidget);
    await t.tap(find.text('Banjara Hills'));
    await settle(t);
    expect(c.read(storeProvider), 7);
  });

  testWidgets('category grid, subcategory chips and product listing', (t) async {
    await start(t, FakeBackend(), prefs: const {'dm_onboarding_seen': true, 'dm_store_id': 7});
    await t.tap(find.text('Categories'));
    await settle(t);
    await t.tap(find.text('Staples').last);
    await settle(t);
    expect(find.widgetWithText(ChoiceChip, 'Rice & Atta'), findsOneWidget);
    expect(find.text('Chakki Atta 10kg'), findsOneWidget);
    expect(find.text('Masala Tea 250g'), findsNothing);               // other category
    expect(find.text('In stock'), findsWidgets);
  });

  testWidgets('wellness & lifestyle category card displays 4 subcategories and opens with all subcategory chips', (t) async {
    await start(t, FakeBackend(), prefs: const {'dm_onboarding_seen': true});
    await t.tap(find.text('Categories'));
    await settle(t);
    // Should display Wellness & Lifestyle and 4 subcategories
    expect(find.text('Wellness &\nLifestyle'), findsOneWidget);
    expect(find.text('4 subcategories'), findsWidgets);

    // Tap on Wellness & Lifestyle card
    await t.tap(find.text('Wellness &\nLifestyle'));
    await settle(t);

    // Verify subcategories appear as choice chips
    expect(find.widgetWithText(ChoiceChip, 'All'), findsOneWidget);
    expect(find.widgetWithText(ChoiceChip, 'Wellness & Yoga'), findsOneWidget);
    expect(find.widgetWithText(ChoiceChip, 'Travel & Outdoor'), findsOneWidget);

    // Tap on Travel & Outdoor (empty subcategory)
    await t.tap(find.widgetWithText(ChoiceChip, 'Travel & Outdoor'), warnIfMissed: false);
    await settle(t);
    expect(find.text('No products available yet'), findsOneWidget);
    expect(find.text('New Wellness & Lifestyle products are coming soon.'), findsOneWidget);
  });

  testWidgets('product detail: price, variants, availability; add to cart needs sign-in', (t) async {
    await start(t, FakeBackend(), prefs: const {'dm_onboarding_seen': true, 'dm_store_id': 7});
    final c = ProviderScope.containerOf(t.element(find.byType(DealsMartApp)));
    c.read(routerProvider).push('/product/10');
    await settle(t);
    expect(find.text('Basmati Rice 5kg'), findsOneWidget);
    expect(find.text('₹640.00'), findsOneWidget);
    await t.tap(find.textContaining('10 kg'));
    await settle(t);
    expect(find.text('Out of stock here'), findsOneWidget);           // server-reported availability per SKU
    await t.tap(find.textContaining('5 kg'));
    await settle(t);
    await t.tap(find.text('Add to cart'));
    await settle(t);
    expect(find.text('Welcome back'), findsOneWidget);                // guests are sent to sign in
  });

  testWidgets('signed-in add to cart uses the cart API for the chosen store', (t) async {
    final b = withUser()..validToken = 'tok-1';
    await start(t, b, tokens: MemoryTokens()..token = 'tok-1', prefs: const {'dm_onboarding_seen': true, 'dm_store_id': 7});
    final c = ProviderScope.containerOf(t.element(find.byType(DealsMartApp)));
    c.read(routerProvider).push('/product/11');
    await settle(t);
    await t.tap(find.byTooltip('Increase quantity'));
    await t.tap(find.text('Add to cart'));
    await settle(t);
    expect(b.cartStore, 7);
    expect(b.cart, {110: 2});
    expect(find.textContaining('Added 2 × Chakki Atta 10kg'), findsOneWidget);
  });

  testWidgets('search is debounced, category-aware and shows a no-results state', (t) async {
    final b = FakeBackend();
    await start(t, b);
    await t.tap(find.text('Search'));
    await settle(t);
    final before = b.requests;
    await t.enterText(find.byType(TextField), 'a');
    await t.enterText(find.byType(TextField), 'at');
    await t.enterText(find.byType(TextField), 'atta');
    await settle(t, 6);
    expect(b.requests - before, inInclusiveRange(1, 2));               // debounced requests after typing, not one per keystroke
    expect(find.text('Chakki Atta 10kg'), findsWidgets);
    await t.enterText(find.byType(TextField), 'zzzz');
    await settle(t, 6);
    expect(find.text('No results for "zzzz"'), findsOneWidget);
    await t.tap(find.byTooltip('Clear search'));
    await settle(t);
    expect(find.text('Find what you need'), findsOneWidget);
  });

  testWidgets('expired session clears the token and asks to sign in again', (t) async {
    final b = withUser()..validToken = 'tok-1';
    final tokens = MemoryTokens()..token = 'tok-1';
    final c = await start(t, b, tokens: tokens);
    expect(c.read(sessionProvider).signedIn, isTrue);
    b.validToken = null;                                               // server-side expiry
    c.read(routerProvider).push('/cart');
    await settle(t);
    expect(tokens.token, isNull);
    expect(c.read(sessionProvider).signedIn, isFalse);
    expect(find.text('Your session ended. Please sign in again.'), findsOneWidget);
  });

  testWidgets('server errors show a friendly retry without internals', (t) async {
    final b = FakeBackend()..failCatalog = true;
    await start(t, b);
    await t.tap(find.text('Categories'));
    await settle(t);
    expect(find.text('Could not load'), findsWidgets);
    expect(find.textContaining('psycopg'), findsNothing);
    b.failCatalog = false;
    await t.tap(find.text('Retry').first);
    await settle(t);
    expect(find.text('Beverages'), findsWidgets);
  });

  for (final size in const [Size(320, 640), Size(430, 932)]) {
    testWidgets('home and product screens fit ${size.width.toInt()}x${size.height.toInt()} without overflow', (t) async {
      await start(t, FakeBackend(), size: size, prefs: const {'dm_onboarding_seen': true, 'dm_store_id': 7});
      expect(t.takeException(), isNull);
      final c = ProviderScope.containerOf(t.element(find.byType(DealsMartApp)));
      c.read(routerProvider).push('/product/10');
      await settle(t);
      expect(t.takeException(), isNull);
    });
  }
}
