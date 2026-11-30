import 'dart:async';

import 'package:dealsmart_customer/core/commerce_models.dart';
import 'package:dealsmart_customer/core/payments.dart';
import 'package:dealsmart_customer/core/providers.dart';
import 'package:dealsmart_customer/core/push.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'commerce_test.dart' show reveal, settle, signedIn;

class FakePush implements PushRegistrar {
  FakePush({this.granted = true});
  final bool granted;
  final refresh = StreamController<String>.broadcast();
  int deleted = 0;
  @override
  Future<String?> token() async => granted ? 'fcm_test_token_0123456789abcdef' : null;   // null = permission refused
  @override
  Stream<String> get tokenRefresh => refresh.stream;
  @override
  Future<void> deleteToken() async => deleted++;
  @override
  String get platform => 'android';
}

class FakeMessages implements PushMessages {
  final fg = StreamController<PushMessage>.broadcast();
  final tapped = StreamController<PushMessage>.broadcast();
  PushMessage? launch;
  final shown = <PushMessage>[];
  @override
  Stream<PushMessage> get foreground => fg.stream;
  @override
  Stream<PushMessage> get opened => tapped.stream;
  @override
  Future<PushMessage?> initial() async => launch;
  @override
  Future<void> showLocal(PushMessage m) async => shown.add(m);
}

Map<String, dynamic> note(int id, String kind, String title, Map<String, dynamic> data, {bool read = false}) => {
      'id': id, 'kind': kind, 'title': title, 'body': '$title body', 'data': data, 'created_at': '2026-10-12T10:0$id:00Z',
      'read_at': read ? '2026-10-12T11:00:00Z' : null};

void main() {
  testWidgets('forgot password: same answer for any e-mail, code + new password, then sign in again', (t) async {
    final h = await signedIn(t, signIn: false);
    await h.go('/login');
    await t.tap(find.text('Forgot password?'));
    await settle(t);
    await t.enterText(find.widgetWithText(TextFormField, 'Email'), 'asha@example.com');
    await t.tap(find.widgetWithText(FilledButton, 'Send code'));
    await settle(t);
    expect(find.textContaining('If an account exists for this e-mail'), findsOneWidget);
    await t.enterText(find.widgetWithText(TextFormField, 'Code from the e-mail'), 'WRONG234');
    await t.enterText(find.widgetWithText(TextFormField, 'New password'), 'brand-new-pass-1');
    await t.tap(find.widgetWithText(FilledButton, 'Set new password'));
    await settle(t);
    expect(find.text('The code is invalid or has expired. Request a new one.'), findsOneWidget);
    await t.enterText(find.widgetWithText(TextFormField, 'Code from the e-mail'), 'abcd2345');      // case-insensitive entry
    await t.tap(find.widgetWithText(FilledButton, 'Set new password'));
    await settle(t);
    expect(h.b.users['asha@example.com']!['password'], 'brand-new-pass-1');
    expect(find.text('Welcome back'), findsOneWidget);
    expect(h.b.log.where((e) => e.$2.startsWith('/customer/auth/password-reset')).every((e) => !e.$3.containsKey('Authorization')), isTrue);
  });

  testWidgets('notifications: unread badge, inbox, deep link into the order, mark all read', (t) async {
    final h = await signedIn(t, setup: (b, c) {
      c.makeOrder(45, status: 'confirmed');
      c.notifications.addAll([note(1, 'order.placed', 'Order placed', {'order_id': 45}), note(2, 'order.status', 'Order confirmed', {'order_id': 45, 'status': 'confirmed'})]);
    });
    expect(find.byTooltip('Notifications, 2 unread'), findsOneWidget);
    await t.tap(find.byTooltip('Notifications, 2 unread'));
    await settle(t);
    expect(find.text('Order confirmed'), findsOneWidget);
    await t.tap(find.text('Order confirmed'));
    await settle(t);
    expect(find.text('DM-HYD-1045'), findsWidgets);                                   // the order screen opened
    expect(h.calls('POST', '/customer/notifications/2/read'), hasLength(1));
    expect(find.text('Confirmed by the store'), findsOneWidget);
    expect(find.textContaining('12 Oct 2026'), findsWidgets);                         // dated from the recorded history
    await h.go('/notifications');
    await t.tap(find.text('Mark all read'));
    await settle(t);
    expect(h.c.notifications.every((n) => n['read_at'] != null), isTrue);
  });

  testWidgets('push token: registered after sign-in, re-registered on refresh, removed and deleted at sign-out', (t) async {
    final push = FakePush();
    final h = await signedIn(t, extra: [pushRegistrarProvider.overrideWithValue(push)]);
    expect(h.c.devices.single, {'token': 'fcm_test_token_0123456789abcdef', 'platform': 'android'});
    push.refresh.add('fcm_rotated_token_abcdef0123456789');
    await settle(t);
    expect(h.c.devices.last, {'token': 'fcm_rotated_token_abcdef0123456789', 'platform': 'android'});
    await h.go('/profile');
    final signOut = find.widgetWithText(OutlinedButton, 'Sign out').hitTestable();
    await t.scrollUntilVisible(signOut, 200, scrollable: find.byType(Scrollable).hitTestable().first);
    await t.tap(signOut);
    await settle(t);
    final unreg = h.calls('POST', '/customer/devices/unregister');
    expect(unreg, hasLength(1));                                                   // sent while still authenticated
    expect(unreg.single.$3['Authorization'], 'Bearer tok-1');
    expect(push.deleted, 1);
  });

  testWidgets('push permission refused: nothing registered, the inbox still works', (t) async {
    final h = await signedIn(t, extra: [pushRegistrarProvider.overrideWithValue(FakePush(granted: false))]);
    expect(h.c.devices, isEmpty);
    expect(h.calls('GET', '/customer/notifications'), isNotEmpty);
  });

  testWidgets('foreground push shows a heads-up and refreshes the inbox; tapping a push opens the right screen', (t) async {
    final msgs = FakeMessages()..launch = const PushMessage(title: 'Return approved', data: {'return_id': '30', 'order_id': '43'});
    final h = await signedIn(t, extra: [pushMessagesProvider.overrideWithValue(msgs)], setup: (b, c) {
      c.makeOrder(43, status: 'delivered');
      c.returns.add({'id': 30, 'reference': 'RMA-30', 'order_id': 43, 'order_number': 'DM-HYD-1043', 'customer_id': 1, 'customer_name': 'Asha Rao',
        'location_id': 7, 'status': 'approved', 'reason': 'damaged', 'comment': null, 'currency': 'INR', 'payment_method': 'cash_on_delivery',
        'items_refund_minor': 44100, 'shipping_refund_minor': 0, 'refund_method': null, 'refund_request_id': null, 'refund_status': null,
        'offline_refund_reference': null, 'pickup_carrier': null, 'pickup_tracking_ref': null, 'pickup_date': null, 'decision_note': 'OK',
        'decided_at': null, 'received_at': null, 'inspected_at': null, 'refunded_at': null, 'created_at': '2026-10-12T11:00:00Z',
        'items': [], 'image_ids': [], 'events': []});
    });
    await settle(t);
    expect(find.text('RMA-30'), findsWidgets);                                     // cold start from a tapped notification
    final before = h.calls('GET', '/customer/notifications').length;
    msgs.fg.add(const PushMessage(title: 'Order dispatched', body: 'Order DM-HYD-1043 has left the store.', data: {'order_id': '43'}));
    await settle(t);
    expect(msgs.shown.single.title, 'Order dispatched');
    expect(h.calls('GET', '/customer/notifications').length, greaterThan(before));
    msgs.tapped.add(const PushMessage(data: {'order_id': '43'}));
    await settle(t);
    expect(find.text('DM-HYD-1043'), findsWidgets);
  });

  test('push payload routes accept numeric ids only', () {
    expect(routeForNotificationData({'ticket_id': '61', 'order_id': '5'}), '/support/61');
    expect(routeForNotificationData({'order_id': 5}), '/orders/5');
    expect(routeForNotificationData({'subscription_id': '9'}), '/membership');
    expect(routeForNotificationData({'order_id': '5/../../profile'}), isNull);
    expect(routeForNotificationData({'order_id': 'javascript:alert(1)'}), isNull);
    expect(routeForNotificationData({}), isNull);
  });

  testWidgets('support: get help from an order, idempotent create, conversation, reply, close', (t) async {
    final h = await signedIn(t, setup: (b, c) => c.makeOrder(46, status: 'confirmed'));
    await h.go('/orders/46');
    await reveal(t, find.text('Get help'));
    await t.tap(find.text('Get help'));
    await settle(t);
    expect(find.text('About order DM-HYD-1046'), findsOneWidget);
    await t.enterText(find.widgetWithText(TextField, 'Subject'), 'Missing item');
    await t.enterText(find.widgetWithText(TextField, 'Message'), 'One packet of atta was missing.');
    await t.pump();
    await reveal(t, find.byKey(const Key('send-ticket')));
    await t.tap(find.byKey(const Key('send-ticket')));
    await t.tap(find.byKey(const Key('send-ticket')), warnIfMissed: false);
    await settle(t);
    final posts = h.calls('POST', '/customer/support/tickets');
    expect(h.c.tickets, hasLength(1));
    expect(posts.map((p) => p.$3['Idempotency-Key']).toSet(), hasLength(1));
    expect(h.c.tickets.single['order_id'], 46);
    expect(find.text('One packet of atta was missing.'), findsOneWidget);
    await t.enterText(find.widgetWithText(TextField, 'Write a reply'), 'Order photo attached at the store');
    await t.pump();
    await t.tap(find.byTooltip('Send reply'));
    await settle(t);
    expect(find.text('Order photo attached at the store'), findsOneWidget);
    await t.tap(find.text('Close'));
    await settle(t);
    expect(find.textContaining('This request is closed'), findsOneWidget);
  });

  testWidgets('interrupted membership payment: "Complete payment" resumes without a second charge', (t) async {
    final h = await signedIn(t);
    h.gateway.next = (_) => const GatewayFailure('closed', cancelled: true);           // the app is closed mid-payment
    await h.go('/membership');
    await t.tap(find.byKey(const Key('join-1')));
    await settle(t, 20);
    expect(find.byKey(const Key('resume-payment')), findsOneWidget);
    h.c.resumeStatus = 'captured';                                                     // the bank had in fact taken the money
    await t.tap(find.byKey(const Key('resume-payment')));
    await settle(t, 20);
    expect(h.c.resumeCalls, 1);
    expect(h.calls('POST', '/customer/subscriptions/5/payments/resume').single.$3['Idempotency-Key'], startsWith('membership-'));
    expect(h.gateway.opened, hasLength(1));                                            // Checkout was not opened again
    expect(find.text('Payment confirmed. Your membership benefits are active.'), findsOneWidget);
  });

  testWidgets('account security: verify e-mail, change password keeps this device signed in, sign out everywhere', (t) async {
    final h = await signedIn(t);
    await h.go('/profile/security');
    expect(find.text('Not verified'), findsOneWidget);
    await t.tap(find.byKey(const Key('send-verify-code')));
    await settle(t);
    await t.enterText(find.widgetWithText(TextField, 'Code from the e-mail'), 'verify23');
    await t.tap(find.widgetWithText(FilledButton, 'Verify'));
    await settle(t);
    expect(find.text('Verified'), findsOneWidget);
    await t.enterText(find.widgetWithText(TextField, 'Current password'), 'correct-horse-1');
    await t.enterText(find.widgetWithText(TextField, 'New password'), 'another-pass-123');
    await t.tap(find.widgetWithText(FilledButton, 'Change password'));
    await settle(t);
    expect(await h.container.read(tokenStoreProvider).read(), 'tok-rotated');          // new token stored for this device
    await reveal(t, find.text('Sign out on all devices'));
    await t.tap(find.text('Sign out on all devices'));
    await settle(t);
    expect(find.text('Welcome back'), findsOneWidget);
    expect(await h.container.read(tokenStoreProvider).read(), isNull);
  });

  testWidgets('saved addresses: validated form, edit an existing address and make it the default', (t) async {
    final h = await signedIn(t);
    await h.go('/profile/addresses');
    await t.tap(find.text('Add address'));
    await settle(t);
    await t.enterText(find.widgetWithText(TextFormField, 'Label (e.g. Home)'), 'Office');
    await t.enterText(find.widgetWithText(TextFormField, 'PIN code'), '5!');
    await t.tap(find.widgetWithText(FilledButton, 'Save address'));
    await settle(t);
    expect(find.text('Enter a valid PIN code'), findsOneWidget);                      // validated before any request
    expect(h.calls('POST', '/customer/addresses'), isEmpty);
    Navigator.of(t.element(find.text('New address'))).pop();                         // dismiss the sheet
    await settle(t);
    await t.tap(find.textContaining('Home · Default'));                              // the existing address
    await settle(t);
    expect(find.text('Edit address'), findsOneWidget);
    await t.enterText(find.widgetWithText(TextFormField, 'Address line 2 (optional)'), 'Near the metro station');
    await t.tap(find.widgetWithText(FilledButton, 'Save address'));
    await settle(t);
    final put = h.calls('PUT', '/customer/addresses/3');
    expect(put, hasLength(1));
    expect(h.c.addresses.single['line2'], 'Near the metro station');
    expect(h.c.addresses.single['is_default'], isTrue);                               // kept as default
  });
}
