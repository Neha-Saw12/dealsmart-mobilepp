// On-device end-to-end test: the real app UI on an Android emulator against an isolated DealsMart API
// (tool/integration_stack.sh --device). Only the Razorpay Checkout sheet is replaced: the local stub completes the payment
// and returns a signed proof, which the real API verifies. Not a Razorpay sandbox verification.
import 'package:dealsmart_customer/app.dart';
import 'package:dealsmart_customer/core/commerce_models.dart';
import 'package:dealsmart_customer/core/commerce_repositories.dart';
import 'package:dealsmart_customer/core/config.dart';
import 'package:dealsmart_customer/core/payments.dart';
import 'package:dealsmart_customer/core/providers.dart';
import 'package:dio/dio.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:integration_test/integration_test.dart';
import 'package:shared_preferences/shared_preferences.dart';

const apiUrl = String.fromEnvironment('DM_IT_API', defaultValue: 'http://10.0.2.2:8299');
const stubUrl = String.fromEnvironment('DM_IT_STUB', defaultValue: 'http://10.0.2.2:8298');
const mailUrl = String.fromEnvironment('DM_IT_MAIL', defaultValue: 'http://10.0.2.2:8296');

/// The sign-up code e-mailed to [email], read from the local SMTP sink on the host (the emulator cannot read its files).
Future<String> signupCode(String email) async {
  final dio = Dio(BaseOptions(baseUrl: mailUrl, validateStatus: (_) => true, responseType: ResponseType.plain));
  for (var i = 0; i < 60; i++) {
    final r = await dio.get<String>('/latest', queryParameters: {'to': email, 'subject': 'Finish creating'});
    if (r.statusCode == 200) return RegExp(r'\b([A-Z2-9]{8})\b').firstMatch(r.data!.substring(r.data!.indexOf('\n\n')))!.group(1)!;
    await Future<void>.delayed(const Duration(milliseconds: 300));
  }
  throw TestFailure('no sign-up code for $email');
}

class StubCheckout implements PaymentGateway {
  final _dio = Dio(BaseOptions(baseUrl: stubUrl));
  @override
  Future<GatewayResult> open(PaymentStart start, {required String description}) async {
    final r = (await _dio.post<Map<String, dynamic>>('/__test/pay', data: {'provider_order_id': start.providerOrderId})).data!;
    return GatewaySuccess(GatewayProof(orderId: r['razorpay_order_id'] as String, paymentId: r['razorpay_payment_id'] as String,
        signature: r['razorpay_signature'] as String));
  }
}

Future<void> waitFor(WidgetTester t, Finder f, {Duration timeout = const Duration(seconds: 25)}) async {
  final end = DateTime.now().add(timeout);
  while (f.evaluate().isEmpty) {
    if (DateTime.now().isAfter(end)) throw TestFailure('Timed out waiting for $f');
    await t.pump(const Duration(milliseconds: 100));
    await Future<void>.delayed(const Duration(milliseconds: 100));
  }
  await t.pump(const Duration(milliseconds: 300));
}

Future<void> tapOn(WidgetTester t, Finder f) async {
  FocusManager.instance.primaryFocus?.unfocus();                              // the keyboard would cover bottom bars
  await t.pump(const Duration(milliseconds: 600));
  await waitFor(t, f);
  await t.ensureVisible(f.last);
  await waitFor(t, f.hitTestable());
  await t.tap(f.hitTestable().last);
  await t.pump(const Duration(milliseconds: 300));
}

void main() {
  IntegrationTestWidgetsFlutterBinding.ensureInitialized();

  testWidgets('shop, pay at store, pay online, join membership - on device against the real API', (t) async {
    SharedPreferences.setMockInitialValues({});
    final prefs = await SharedPreferences.getInstance();
    await t.pumpWidget(ProviderScope(overrides: [
      prefsProvider.overrideWithValue(prefs),
      configProvider.overrideWithValue(const AppConfig(apiBaseUrl: apiUrl, orgCode: 'DM')),
      paymentGatewayProvider.overrideWithValue(StubCheckout()),
    ], child: const DealsMartApp()));
    final container = ProviderScope.containerOf(t.element(find.byType(DealsMartApp)));
    await container.read(tokenStoreProvider).clear();

    // onboarding -> home -> choose the store (real branches API)
    await tapOn(t, find.text('Skip'));
    await tapOn(t, find.text('Choose your store'));
    await tapOn(t, find.text('Banjara Hills'));
    await waitFor(t, find.textContaining('Fresh stock at'));

    // create an account
    await tapOn(t, find.text('Account'));
    await tapOn(t, find.widgetWithText(OutlinedButton, 'Sign in'));
    await tapOn(t, find.text('New to DealsMart? Create an account'));
    final email = 'device.${DateTime.now().millisecondsSinceEpoch}@example.com';
    await waitFor(t, find.widgetWithText(TextFormField, 'Full name'));
    await t.pump(const Duration(seconds: 1));                                   // let the route transition finish
    await t.enterText(find.widgetWithText(TextFormField, 'Full name'), 'Device Shopper');
    await t.enterText(find.widgetWithText(TextFormField, 'Email').last, email);
    await t.enterText(find.widgetWithText(TextFormField, 'Password').last, 'device-pass-123');
    FocusManager.instance.primaryFocus?.unfocus();                             // close the keyboard
    await t.pump(const Duration(milliseconds: 500));
    await tapOn(t, find.widgetWithText(FilledButton, 'Create account'));
    await waitFor(t, find.widgetWithText(TextFormField, 'Code from the e-mail'));
    await t.enterText(find.widgetWithText(TextFormField, 'Code from the e-mail'), await signupCode(email));
    await tapOn(t, find.widgetWithText(FilledButton, 'Confirm and sign in'));
    await waitFor(t, find.textContaining('Hi Device'));

    Future<void> addRiceToCart() async {
      await tapOn(t, find.text('Search'));
      await t.enterText(find.byType(TextField).first, 'rice');
      await tapOn(t, find.text('Sona Masoori Rice 5kg'));
      await waitFor(t, find.text('₹410.00'));
      await tapOn(t, find.text('Add to cart'));
      await waitFor(t, find.textContaining('to your cart'));
      container.read(routerProvider).go('/cart');
      await waitFor(t, find.byKey(const Key('go-checkout')));
      await tapOn(t, find.byKey(const Key('go-checkout')));
    }

    // order 1: store pickup, pay at the store
    await addRiceToCart();
    await tapOn(t, find.text('Store pickup'));
    await tapOn(t, find.text('Pay at the store'));
    await waitFor(t, find.text('Order summary'));
    await tapOn(t, find.byKey(const Key('place-order')));
    await waitFor(t, find.textContaining('Order placed!'));
    expect(find.text('Ready for pickup'), findsOneWidget);

    // the order produced a real inbox notification; history-dated tracking; a support request about it
    container.read(routerProvider).go('/notifications');
    await waitFor(t, find.text('Order placed'));
    await tapOn(t, find.text('Order placed'));
    await waitFor(t, find.text('Tracking'));
    await tapOn(t, find.text('Get help'));
    await waitFor(t, find.textContaining('About order ORD-'));
    await t.enterText(find.widgetWithText(TextField, 'Subject'), 'Pickup time');
    await t.enterText(find.widgetWithText(TextField, 'Message'), 'Can I collect after 6 pm?');
    await t.pump(const Duration(milliseconds: 300));
    await tapOn(t, find.byKey(const Key('send-ticket')));
    await waitFor(t, find.textContaining('SUP-'));                              // the ticket screen (reference from the API)
    expect(find.text('Can I collect after 6 pm?'), findsOneWidget);
    expect(find.byType(TextField), findsOneWidget);                               // only the reply box: the form is gone

    // order 2: pickup, pay online -> server-verified
    container.read(routerProvider).go('/home');
    await addRiceToCart();
    await tapOn(t, find.text('Store pickup'));
    await waitFor(t, find.textContaining('Place order & pay'));
    await tapOn(t, find.byKey(const Key('place-order')));
    await waitFor(t, find.text('Payment received and confirmed by DealsMart.'), timeout: const Duration(seconds: 40));

    // both orders in the Orders tab
    container.read(routerProvider).go('/orders');
    await waitFor(t, find.text('Paid'));
    expect(find.textContaining('ORD-'), findsNWidgets(2));

    // membership: join and pay
    container.read(routerProvider).go('/membership');
    await tapOn(t, find.textContaining('Join for'));
    await waitFor(t, find.text('Payment confirmed. Your membership benefits are active.'), timeout: const Duration(seconds: 40));
    expect(find.text('Active benefits'), findsOneWidget);
  });
}
