// Customer tracking of a home delivery: the driver's first name and recorded times; the driver's position only while
// out for delivery and fresh; nothing invented (no route, no arrival estimate).
import 'package:dealsmart_customer/core/providers.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'commerce_test.dart' show reveal, settle, signedIn;

Map<String, dynamic> delivery(String status, {String locationStatus = 'not_shared', Map<String, dynamic>? location}) => {
      'status': status, 'attempt': 1, 'driver_first_name': 'Ravi', 'picked_up_at': '2026-10-13T09:10:00Z',
      'out_for_delivery_at': status == 'assigned' ? null : '2026-10-13T09:15:00Z', 'delivered_at': status == 'delivered' ? '2026-10-13T09:40:00Z' : null,
      'failed': false, 'received_by': status == 'delivered' ? 'Asha' : null, 'cash_collected': status == 'delivered' ? '922.00' : null,
      'location_status': locationStatus, 'location': location,
    };

void main() {
  testWidgets('out for delivery with a fresh position: the driver can be seen on the map', (t) async {
    final opened = <Uri>[];
    final h = await signedIn(t, extra: [mapLinkOpenerProvider.overrideWithValue((u) async {
      opened.add(u);
      return true;
    })], setup: (b, c) {
      c.makeOrder(45, status: 'out_for_delivery');
      c.orderDeliveries[45] = delivery('out_for_delivery', locationStatus: 'live',
          location: {'lat': '17.420000', 'lng': '78.450000', 'accuracy_m': '8.0', 'recorded_at': '2026-10-13T09:30:00Z'});
    });
    await h.go('/orders/45');
    await reveal(t, find.byKey(const Key('delivery-headline')));
    expect(find.text('Ravi is on the way'), findsOneWidget);
    await reveal(t, find.byKey(const Key('driver-location')));
    await t.tap(find.byKey(const Key('driver-location')));
    await settle(t);
    expect(opened.single.queryParameters['query'], '17.42,78.45');
    expect(find.textContaining('arrive'), findsNothing);                      // no invented arrival estimate
  });

  testWidgets('stale position is not shown as live; delivered shows who received it and the cash paid', (t) async {
    final h = await signedIn(t, setup: (b, c) {
      c.makeOrder(45, status: 'out_for_delivery');
      c.orderDeliveries[45] = delivery('out_for_delivery', locationStatus: 'stale');
      c.makeOrder(46, status: 'delivered', pay: 'paid');
      c.orderDeliveries[46] = delivery('delivered');
    });
    await h.go('/orders/45');
    await reveal(t, find.byKey(const Key('delivery-headline')));
    expect(find.text("Ravi's location has not updated recently."), findsOneWidget);
    expect(find.byKey(const Key('driver-location')), findsNothing);
    await h.go('/orders/46');
    await reveal(t, find.byKey(const Key('delivery-headline')));
    expect(find.text('Delivered · received by Asha'), findsOneWidget);
    expect(find.textContaining('Cash paid to the driver'), findsOneWidget);
  });

  testWidgets('no driver assigned yet: no delivery panel', (t) async {
    final h = await signedIn(t, setup: (b, c) => c.makeOrder(45, status: 'confirmed'));
    await h.go('/orders/45');
    expect(find.byKey(const Key('delivery-headline')), findsNothing);
  });
}
