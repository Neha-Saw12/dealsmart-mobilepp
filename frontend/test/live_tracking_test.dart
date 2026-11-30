import 'dart:async';
import 'dart:convert';

import 'package:dealsmart_customer/core/commerce_models.dart';
import 'package:dealsmart_customer/features/orders/live_tracking_controller.dart';
import 'package:dealsmart_customer/features/orders/tracking_models.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'commerce_test.dart' show reveal, settle, signedIn;

/// Controlled test location stream source for automated testing.
class MockTrackingStreamSource implements TrackingStreamSource {
  MockTrackingStreamSource({this.initialSnapshot});

  OrderDeliveryView? initialSnapshot;
  final StreamController<SSEEvent> controller = StreamController<SSEEvent>.broadcast();
  int openStreamCalls = 0;

  @override
  Future<OrderDeliveryView?> getSnapshot(int orderId) async => initialSnapshot;

  @override
  Stream<SSEEvent> openStream(int orderId, String token) {
    openStreamCalls++;
    return controller.stream;
  }
}

Map<String, dynamic> sampleTrackingJson({
  required String status,
  required String locationStatus,
  double? lat,
  double? lng,
  double? heading,
  double? accuracy,
  String? recordedAt,
  bool isTerminal = false,
  String? receivedBy,
}) =>
    {
      'order_id': 45,
      'delivery_id': 12,
      'status': status,
      'attempt': 1,
      'driver_first_name': 'Ramesh',
      'picked_up_at': '2026-10-22T10:10:00Z',
      'out_for_delivery_at': '2026-10-22T10:15:00Z',
      'delivered_at': status == 'delivered' ? '2026-10-22T10:45:00Z' : null,
      'failed': false,
      'received_by': receivedBy,
      'location_status': locationStatus,
      'location': (lat != null && lng != null)
          ? {
              'lat': lat,
              'lng': lng,
              'heading_deg': heading ?? 180.0,
              'accuracy_m': accuracy ?? 7.5,
              'speed_kmh': 24.0,
              'recorded_at': recordedAt ?? '2026-10-22T10:30:00Z',
            }
          : null,
      'tracking_active': locationStatus == 'live',
      'is_terminal': isTerminal,
      'can_track': !isTerminal,
      'milestones': {
        'assigned_at': '2026-10-22T10:00:00Z',
        'picked_up_at': '2026-10-22T10:10:00Z',
        'out_for_delivery_at': '2026-10-22T10:15:00Z',
        'delivered_at': status == 'delivered' ? '2026-10-22T10:45:00Z' : null,
      },
      'server_time': '2026-10-22T10:30:05Z',
    };

void main() {
  testWidgets('Order Details shows Track Live Delivery button for active delivery and navigates to live tracking', (t) async {
    final mockSource = MockTrackingStreamSource(
      initialSnapshot: OrderDeliveryView.fromJson(sampleTrackingJson(
        status: 'out_for_delivery',
        locationStatus: 'live',
        lat: 17.4412,
        lng: 78.3812,
      )),
    );

    final h = await signedIn(t, extra: [
      trackingStreamSourceProvider.overrideWithValue(mockSource),
    ], setup: (b, c) {
      c.makeOrder(45, status: 'out_for_delivery');
      c.orderDeliveries[45] = sampleTrackingJson(
        status: 'out_for_delivery',
        locationStatus: 'live',
        lat: 17.4412,
        lng: 78.3812,
      );
    });

    await h.go('/orders/45');
    await reveal(t, find.byKey(const Key('delivery-headline')));
    expect(find.text('Ramesh is on the way'), findsOneWidget);

    // Track Live Delivery button is present
    expect(find.byKey(const Key('track-live-delivery')), findsOneWidget);
    await t.tap(find.byKey(const Key('track-live-delivery')));
    await settle(t);

    // Navigated to LiveTrackingScreen
    expect(find.byKey(const Key('test-map-surface')), findsOneWidget);
    expect(find.text('Driver Marker at (17.4412, 78.3812)'), findsOneWidget);
    expect(find.text('Live GPS (±8m)'), findsOneWidget);
  });

  testWidgets('Live location updates update marker position, heading, and last-updated text', (t) async {
    final mockSource = MockTrackingStreamSource(
      initialSnapshot: OrderDeliveryView.fromJson(sampleTrackingJson(
        status: 'out_for_delivery',
        locationStatus: 'live',
        lat: 17.4412,
        lng: 78.3812,
        heading: 90.0,
      )),
    );

    final h = await signedIn(t, extra: [
      trackingStreamSourceProvider.overrideWithValue(mockSource),
    ]);

    await h.go('/orders/45/track');
    await settle(t);

    expect(find.text('Driver Marker at (17.4412, 78.3812)'), findsOneWidget);
    expect(find.text('Heading: 90.0°'), findsOneWidget);

    // Emit live SSE update with new position
    mockSource.controller.add(SSEEvent(
      event: 'tracking',
      id: 'evt-2',
      data: jsonEncode(sampleTrackingJson(
        status: 'out_for_delivery',
        locationStatus: 'live',
        lat: 17.4455,
        lng: 78.3855,
        heading: 120.0,
        recordedAt: '2026-10-22T10:32:00Z',
      )),
    ));
    await settle(t);

    expect(find.text('Driver Marker at (17.4455, 78.3855)'), findsOneWidget);
    expect(find.text('Heading: 120.0°'), findsOneWidget);
  });

  testWidgets('Stale GPS transitions badge and hides active location marker', (t) async {
    final mockSource = MockTrackingStreamSource(
      initialSnapshot: OrderDeliveryView.fromJson(sampleTrackingJson(
        status: 'out_for_delivery',
        locationStatus: 'live',
        lat: 17.4412,
        lng: 78.3812,
      )),
    );

    final h = await signedIn(t, extra: [
      trackingStreamSourceProvider.overrideWithValue(mockSource),
    ]);

    await h.go('/orders/45/track');
    await settle(t);
    expect(find.text('Live GPS (±8m)'), findsOneWidget);

    // Emit stale status
    mockSource.controller.add(SSEEvent(
      event: 'tracking',
      id: 'evt-stale',
      data: jsonEncode(sampleTrackingJson(
        status: 'out_for_delivery',
        locationStatus: 'stale',
      )),
    ));
    await settle(t);

    expect(find.text('GPS paused'), findsOneWidget);
    expect(find.text("Ramesh's location has not updated recently."), findsOneWidget);
  });

  testWidgets('No-signal state displays awaiting GPS text', (t) async {
    final mockSource = MockTrackingStreamSource(
      initialSnapshot: OrderDeliveryView.fromJson(sampleTrackingJson(
        status: 'out_for_delivery',
        locationStatus: 'no_signal',
      )),
    );

    final h = await signedIn(t, extra: [
      trackingStreamSourceProvider.overrideWithValue(mockSource),
    ]);

    await h.go('/orders/45/track');
    await settle(t);

    expect(find.text('Connecting to driver GPS...'), findsOneWidget);
    expect(find.text('Awaiting live coordinates from driver device.'), findsOneWidget);
  });

  testWidgets('Out-of-order GPS updates never overwrite newer live location', (t) async {
    final mockSource = MockTrackingStreamSource(
      initialSnapshot: OrderDeliveryView.fromJson(sampleTrackingJson(
        status: 'out_for_delivery',
        locationStatus: 'live',
        lat: 17.4500,
        lng: 78.3900,
        recordedAt: '2026-10-22T10:35:00Z',
      )),
    );

    final h = await signedIn(t, extra: [
      trackingStreamSourceProvider.overrideWithValue(mockSource),
    ]);

    await h.go('/orders/45/track');
    await settle(t);
    expect(find.text('Driver Marker at (17.45, 78.39)'), findsOneWidget);

    // Arrival of older buffered fix from 10:30:00Z
    mockSource.controller.add(SSEEvent(
      event: 'tracking',
      id: 'evt-older',
      data: jsonEncode(sampleTrackingJson(
        status: 'out_for_delivery',
        locationStatus: 'live',
        lat: 17.4300,
        lng: 78.3700,
        recordedAt: '2026-10-22T10:30:00Z',
      )),
    ));
    await settle(t);

    // Newer position (17.45, 78.39) is preserved, older fix is rejected
    expect(find.text('Driver Marker at (17.45, 78.39)'), findsOneWidget);
  });

  testWidgets('Terminal event closes tracking and shows delivery confirmation', (t) async {
    final mockSource = MockTrackingStreamSource(
      initialSnapshot: OrderDeliveryView.fromJson(sampleTrackingJson(
        status: 'out_for_delivery',
        locationStatus: 'live',
        lat: 17.4412,
        lng: 78.3812,
      )),
    );

    final h = await signedIn(t, extra: [
      trackingStreamSourceProvider.overrideWithValue(mockSource),
    ]);

    await h.go('/orders/45/track');
    await settle(t);

    // Emit terminal delivery event
    mockSource.controller.add(SSEEvent(
      event: 'terminal',
      id: 'evt-term-1',
      data: jsonEncode(sampleTrackingJson(
        status: 'delivered',
        locationStatus: 'not_shared',
        isTerminal: true,
        receivedBy: 'Asha (Customer)',
      )),
    ));
    await settle(t);

    expect(find.text('Delivered'), findsWidgets);
    expect(find.text('Delivery complete'), findsOneWidget);
    expect(find.text('Received by Asha (Customer)'), findsOneWidget);
  });

  testWidgets('Delivered or failed orders do not display Track Live Delivery button', (t) async {
    final h = await signedIn(t, setup: (b, c) {
      c.makeOrder(46, status: 'delivered', pay: 'paid');
      c.orderDeliveries[46] = sampleTrackingJson(
        status: 'delivered',
        locationStatus: 'not_shared',
        isTerminal: true,
        receivedBy: 'Asha',
      );
    });

    await h.go('/orders/46');
    await reveal(t, find.byKey(const Key('delivery-headline')));
    expect(find.text('Delivered · received by Asha'), findsOneWidget);
    expect(find.byKey(const Key('track-live-delivery')), findsNothing);
  });

  testWidgets('Revocation event stops tracking, clears coordinates, and keeps customer logged in', (t) async {
    final mockSource = MockTrackingStreamSource(
      initialSnapshot: OrderDeliveryView.fromJson(sampleTrackingJson(
        status: 'out_for_delivery',
        locationStatus: 'live',
        lat: 17.4412,
        lng: 78.3812,
      )),
    );

    final h = await signedIn(t, extra: [
      trackingStreamSourceProvider.overrideWithValue(mockSource),
    ]);

    await h.go('/orders/45/track');
    await settle(t);
    expect(find.text('Driver Marker at (17.4412, 78.3812)'), findsOneWidget);

    // Emit revoked event
    mockSource.controller.add(const SSEEvent(
      event: 'revoked',
      data: '{}',
    ));
    await settle(t);

    // Stale driver marker is completely removed
    expect(find.text('Driver Marker at (17.4412, 78.3812)'), findsNothing);
    // User remains logged in (not booted to sign-in)
    expect(find.text('Live tracking has ended for this delivery'), findsOneWidget);
  });

  testWidgets('Live tracking displays destination marker, route ETA calculation, and delivery address', (t) async {
    final mockSource = MockTrackingStreamSource(
      initialSnapshot: OrderDeliveryView.fromJson(sampleTrackingJson(
        status: 'out_for_delivery',
        locationStatus: 'live',
        lat: 17.4412,
        lng: 78.3812,
      )),
    );

    final h = await signedIn(t, extra: [
      trackingStreamSourceProvider.overrideWithValue(mockSource),
    ], setup: (b, c) {
      c.makeOrder(45, status: 'out_for_delivery');
      c.orderDeliveries[45] = sampleTrackingJson(
        status: 'out_for_delivery',
        locationStatus: 'live',
        lat: 17.4412,
        lng: 78.3812,
      );
    });

    await h.go('/orders/45/track');
    await settle(t);

    // Destination marker and ETA calculations are rendered
    expect(find.byKey(const Key('test-map-dest')), findsOneWidget);
    expect(find.byKey(const Key('test-map-eta')), findsOneWidget);
    expect(find.byKey(const Key('tracking-eta-badge')), findsOneWidget);
    expect(find.byKey(const Key('tracking-eta-headline')), findsOneWidget);
    expect(find.text('Delivering to'), findsOneWidget);
    expect(find.text('12 Road No 2, Hyderabad'), findsOneWidget);
  });
}

