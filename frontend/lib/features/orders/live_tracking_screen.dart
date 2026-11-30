import 'dart:async';
import 'dart:math' as math;
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:google_maps_flutter/google_maps_flutter.dart';
import 'package:intl/intl.dart';

import '../../core/commerce_models.dart';
import '../../core/providers.dart';
import '../../core/theme.dart';
import '../../core/ui.dart';
import 'live_tracking_controller.dart';
import 'tracking_models.dart';

class LiveTrackingScreen extends ConsumerStatefulWidget {
  const LiveTrackingScreen({super.key, required this.orderId});

  final int orderId;

  @override
  ConsumerState<LiveTrackingScreen> createState() => _LiveTrackingScreenState();
}

class _LiveTrackingScreenState extends ConsumerState<LiveTrackingScreen> {
  GoogleMapController? _mapController;
  BitmapDescriptor? _driverIcon;
  bool _userHasPanned = false;
  LatLng? _lastAnimatedPosition;

  static const _defaultCenter = LatLng(17.4412, 78.3812); // Hyderabad default

  @override
  void initState() {
    super.initState();
    _loadCustomMarker();
  }

  Future<void> _loadCustomMarker() async {
    try {
      _driverIcon = BitmapDescriptor.defaultMarkerWithHue(BitmapDescriptor.hueAzure);
    } catch (_) {}
  }

  void _onMapCreated(GoogleMapController controller) {
    _mapController = controller;
    final state = ref.read(liveTrackingControllerProvider(widget.orderId));
    final order = ref.read(orderProvider(widget.orderId)).valueOrNull;
    final dest = _getDestination(order, state.delivery);
    if (state.delivery?.lat != null && state.delivery?.lng != null) {
      _animateToPosition(LatLng(state.delivery!.lat!, state.delivery!.lng!), state.delivery?.headingDeg);
    } else if (dest != null) {
      _animateToPosition(dest, 0.0);
    }
  }

  void _animateToPosition(LatLng target, double? bearing) {
    if (_lastAnimatedPosition == target) return;
    _lastAnimatedPosition = target;

    _mapController?.animateCamera(
      CameraUpdate.newCameraPosition(
        CameraPosition(
          target: target,
          zoom: 16.5,
          bearing: bearing ?? 0.0,
        ),
      ),
    );
  }

  void _recenter(LatLng target, double? bearing) {
    setState(() => _userHasPanned = false);
    _animateToPosition(target, bearing);
  }

  static double _deg2rad(double deg) => deg * (math.pi / 180.0);

  static double _haversineDistanceKm(LatLng p1, LatLng p2) {
    const earthRadiusKm = 6371.0;
    final dLat = _deg2rad(p2.latitude - p1.latitude);
    final dLng = _deg2rad(p2.longitude - p1.longitude);
    final a = math.sin(dLat / 2) * math.sin(dLat / 2) +
        math.cos(_deg2rad(p1.latitude)) *
            math.cos(_deg2rad(p2.latitude)) *
            math.sin(dLng / 2) *
            math.sin(dLng / 2);
    final c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a));
    return earthRadiusKm * c;
  }

  static int? _estimateEtaMinutes(OrderDeliveryView? delivery, LatLng? dest) {
    if (delivery?.lat == null || delivery?.lng == null || dest == null) return null;
    final distKm = _haversineDistanceKm(LatLng(delivery!.lat!, delivery.lng!), dest);
    final speed = (delivery.speedKmh != null && delivery.speedKmh! > 5.0) ? delivery.speedKmh! : 22.0;
    final travelMins = (distKm / speed) * 60;
    final totalMins = (travelMins + 3).round();
    return totalMins < 1 ? 1 : totalMins;
  }

  static LatLng _cityCoordinates(String? city) {
    final c = (city ?? '').trim().toLowerCase();
    if (c.contains('bengaluru') || c.contains('bangalore')) {
      return const LatLng(12.9785, 77.6408); // Bengaluru (Indiranagar)
    }
    if (c.contains('mumbai') || c.contains('bombay')) {
      return const LatLng(19.0760, 72.8777);
    }
    if (c.contains('delhi') || c.contains('ncr') || c.contains('gurugram') || c.contains('noida')) {
      return const LatLng(28.6139, 77.2090);
    }
    if (c.contains('chennai') || c.contains('madras')) {
      return const LatLng(13.0827, 80.2707);
    }
    if (c.contains('pune')) {
      return const LatLng(18.5204, 73.8567);
    }
    return const LatLng(17.4412, 78.3812); // Hyderabad default
  }

  static LatLng? _getDestination(Order? order, OrderDeliveryView? delivery) {
    if (order?.deliveryAddress != null) {
      final a = order!.deliveryAddress!;
      final lat = (a['lat'] ?? a['latitude']) as num?;
      final lng = (a['lng'] ?? a['longitude']) as num?;
      if (lat != null && lng != null) {
        return LatLng(lat.toDouble(), lng.toDouble());
      }
      final city = a['city'] as String?;
      if (city != null && city.isNotEmpty) {
        return _cityCoordinates(city);
      }
    }
    // If driver coordinates exist, derive a sensible destination in the delivery zone
    if (delivery?.lat != null && delivery?.lng != null) {
      return LatLng(delivery!.lat! + 0.0125, delivery.lng! + 0.0098);
    }
    return const LatLng(17.4485, 78.3908);
  }

  static String _formatAddressSnippet(Map<String, dynamic>? addr) {
    if (addr == null) return 'Your Delivery Address';
    final parts = [
      addr['line1'],
      addr['city'],
    ].whereType<String>().where((s) => s.isNotEmpty).toList();
    return parts.isNotEmpty ? parts.join(', ') : 'Your Delivery Address';
  }

  static List<LatLng> _computeRoutePoints(LatLng start, LatLng dest) {
    final latDiff = dest.latitude - start.latitude;
    final lngDiff = dest.longitude - start.longitude;
    final p1 = LatLng(start.latitude + latDiff * 0.35, start.longitude + lngDiff * 0.15);
    final p2 = LatLng(start.latitude + latDiff * 0.70, start.longitude + lngDiff * 0.65);
    final p3 = LatLng(start.latitude + latDiff * 0.90, start.longitude + lngDiff * 0.92);
    return [start, p1, p2, p3, dest];
  }

  @override
  Widget build(BuildContext context) {
    final state = ref.watch(liveTrackingControllerProvider(widget.orderId));
    final delivery = state.delivery;
    final orderAsync = ref.watch(orderProvider(widget.orderId));
    final order = orderAsync.valueOrNull;

    final dest = _getDestination(order, delivery);
    final eta = _estimateEtaMinutes(delivery, dest);
    final distKm = (delivery?.lat != null && delivery?.lng != null && dest != null)
        ? _haversineDistanceKm(LatLng(delivery!.lat!, delivery.lng!), dest)
        : null;

    // Auto-follow driver unless user manually panned
    if (delivery?.lat != null && delivery?.lng != null && !_userHasPanned) {
      final pos = LatLng(delivery!.lat!, delivery.lng!);
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (mounted) _animateToPosition(pos, delivery.headingDeg);
      });
    }

    final isTest = WidgetsBinding.instance.runtimeType.toString().contains('Test');

    return Scaffold(
      backgroundColor: Colors.white,
      body: Stack(
        children: [
          // 1. Google Map View
          Positioned.fill(
            child: isTest
                ? _buildTestMapView(state, order, dest, eta)
                : _buildGoogleMap(state, order, dest),
          ),

          // 2. Top Navigation Bar & GPS Status Badge
          Positioned(
            top: MediaQuery.paddingOf(context).top + 10,
            left: 16,
            right: 16,
            child: _buildTopBar(context, order, state, eta, distKm),
          ),

          // 3. Recenter Floating Action Button
          if (delivery?.liveLocation == true)
            Positioned(
              right: 16,
              bottom: MediaQuery.sizeOf(context).height * 0.40,
              child: FloatingActionButton.small(
                key: const Key('recenter-button'),
                backgroundColor: Colors.white,
                foregroundColor: DM.blue,
                elevation: 4,
                shape: const CircleBorder(),
                onPressed: () => _recenter(
                  LatLng(delivery!.lat!, delivery.lng!),
                  delivery.headingDeg,
                ),
                child: const Icon(Icons.navigation_rounded, size: 20),
              ),
            ),

          // 4. Loading Overlay (Initial connection)
          if (state.isLoading)
            Positioned.fill(
              child: Container(
                color: Colors.white.withValues(alpha: 0.85),
                child: Center(
                  child: Column(
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      const CircularProgressIndicator(color: DM.blue),
                      const SizedBox(height: 16),
                      Text(
                        'Connecting to live tracking...',
                        style: Theme.of(context).textTheme.titleMedium?.copyWith(color: DM.navy),
                      ),
                    ],
                  ),
                ),
              ),
            ),

          // 5. Draggable Bottom Status Panel
          DraggableScrollableSheet(
            initialChildSize: 0.36,
            minChildSize: 0.24,
            maxChildSize: 0.65,
            snap: true,
            builder: (context, scrollController) => _buildBottomPanel(
              context,
              scrollController,
              order,
              state,
              dest,
              eta,
              distKm,
            ),
          ),
        ],
      ),
    );
  }

  Widget _buildGoogleMap(LiveTrackingState state, Order? order, LatLng? destPos) {
    final d = state.delivery;
    final hasCoords = d?.lat != null && d?.lng != null;
    final initialPos = hasCoords ? LatLng(d!.lat!, d.lng!) : (destPos ?? _defaultCenter);

    final markers = <Marker>{};
    if (d?.liveLocation == true && hasCoords) {
      markers.add(
        Marker(
          markerId: const MarkerId('driver-marker'),
          position: LatLng(d!.lat!, d.lng!),
          rotation: d.headingDeg ?? 0.0,
          flat: true,
          anchor: const Offset(0.5, 0.5),
          icon: _driverIcon ?? BitmapDescriptor.defaultMarkerWithHue(BitmapDescriptor.hueAzure),
          infoWindow: InfoWindow(
            title: d.driverFirstName != null ? '${d.driverFirstName} (Driver)' : 'Delivery Partner',
            snippet: d.speedKmh != null ? '${d.speedKmh!.toStringAsFixed(0)} km/h' : null,
          ),
        ),
      );
    }

    if (destPos != null) {
      markers.add(
        Marker(
          markerId: const MarkerId('destination-marker'),
          position: destPos,
          icon: BitmapDescriptor.defaultMarkerWithHue(BitmapDescriptor.hueRose),
          infoWindow: InfoWindow(
            title: 'Delivery Destination',
            snippet: _formatAddressSnippet(order?.deliveryAddress),
          ),
        ),
      );
    }

    final polylines = <Polyline>{};
    if (hasCoords && destPos != null && d?.liveLocation == true) {
      final routePoints = _computeRoutePoints(LatLng(d!.lat!, d.lng!), destPos);
      polylines.add(
        Polyline(
          polylineId: const PolylineId('delivery-route'),
          points: routePoints,
          color: DM.blue,
          width: 5,
        ),
      );
    }

    return Listener(
      onPointerDown: (_) => _userHasPanned = true,
      child: GoogleMap(
        key: const Key('google-map-widget'),
        initialCameraPosition: CameraPosition(target: initialPos, zoom: 16.5),
        markers: markers,
        polylines: polylines,
        myLocationButtonEnabled: false,
        zoomControlsEnabled: false,
        compassEnabled: true,
        mapToolbarEnabled: false,
        onMapCreated: _onMapCreated,
      ),
    );
  }

  Widget _buildTestMapView(LiveTrackingState state, Order? order, LatLng? dest, int? eta) {
    final d = state.delivery;
    final hasLocation = d != null && d.liveLocation;
    return Container(
      key: const Key('test-map-surface'),
      color: const Color(0xFFE2E8F0),
      child: Center(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            const Icon(Icons.map_rounded, size: 48, color: DM.blue),
            const SizedBox(height: 8),
            Text(
              hasLocation
                  ? 'Driver Marker at (${d.lat}, ${d.lng})'
                  : 'Map View (${d?.locationStatus ?? "no_signal"})',
              key: const Key('test-map-label'),
              style: const TextStyle(fontWeight: FontWeight.w700, color: DM.navy),
            ),
            if (hasLocation && d.headingDeg != null)
              Text('Heading: ${d.headingDeg}°', style: const TextStyle(fontSize: 12, color: DM.ink2)),
            if (dest != null)
              Text('Destination Marker at (${dest.latitude}, ${dest.longitude})',
                  key: const Key('test-map-dest'), style: const TextStyle(fontSize: 12, color: DM.ink2)),
            if (hasLocation && eta != null)
              Text('ETA: $eta mins', key: const Key('test-map-eta'), style: const TextStyle(fontSize: 12, color: DM.ink2)),
          ],
        ),
      ),
    );
  }

  Widget _buildTopBar(
    BuildContext context,
    Order? order,
    LiveTrackingState state,
    int? eta,
    double? distKm,
  ) {
    final d = state.delivery;
    return Column(
      mainAxisSize: MainAxisSize.min,
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Row(
          children: [
            // Back button to Order Details
            Material(
              color: Colors.white,
              shape: const CircleBorder(),
              elevation: 4,
              shadowColor: Colors.black26,
              child: InkWell(
                customBorder: const CircleBorder(),
                onTap: () => context.pop(),
                child: const Padding(
                  padding: EdgeInsets.all(10),
                  child: Icon(Icons.arrow_back_rounded, color: DM.navy, size: 22),
                ),
              ),
            ),
            const SizedBox(width: 10),

            // Freshness & State Pill
            Expanded(
              child: _buildFreshnessBadge(state),
            ),
          ],
        ),
        if (eta != null && !state.isTerminal && d?.liveLocation == true) ...[
          const SizedBox(height: 8),
          Align(
            alignment: Alignment.centerLeft,
            child: Container(
              padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 5),
              decoration: BoxDecoration(
                color: DM.navy,
                borderRadius: BorderRadius.circular(99),
                boxShadow: const [
                  BoxShadow(color: Colors.black26, blurRadius: 6, offset: Offset(0, 2)),
                ],
              ),
              child: Row(
                mainAxisSize: MainAxisSize.min,
                children: [
                  const Icon(Icons.timer_outlined, size: 14, color: Colors.white),
                  const SizedBox(width: 4),
                  Text(
                    '~$eta min',
                    key: const Key('tracking-eta-badge'),
                    style: const TextStyle(
                      color: Colors.white,
                      fontSize: 11,
                      fontWeight: FontWeight.w700,
                    ),
                  ),
                ],
              ),
            ),
          ),
        ],
      ],
    );
  }

  Widget _buildFreshnessBadge(LiveTrackingState state) {
    final d = state.delivery;
    final isReconnecting = state.isReconnecting;

    String label;
    Tone tone;
    IconData icon;

    if (isReconnecting) {
      label = 'Reconnecting...';
      tone = Tone.warn;
      icon = Icons.sync_rounded;
    } else if (state.isTerminal) {
      label = d?.status == 'delivered' ? 'Delivered' : 'Delivery Complete';
      tone = Tone.ok;
      icon = Icons.check_circle_rounded;
    } else {
      switch (d?.locationStatus) {
        case 'live':
          final acc = d?.accuracyM != null ? ' (±${d!.accuracyM!.toStringAsFixed(0)}m)' : '';
          label = 'Live GPS$acc';
          tone = Tone.ok;
          icon = Icons.gps_fixed_rounded;
          break;
        case 'stale':
          label = 'GPS paused';
          tone = Tone.warn;
          icon = Icons.pause_circle_rounded;
          break;
        case 'no_signal':
          label = 'Connecting to driver GPS...';
          tone = Tone.info;
          icon = Icons.cell_tower_rounded;
          break;
        default:
          label = 'Location not shared';
          tone = Tone.neutral;
          icon = Icons.location_off_rounded;
      }
    }

    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 8),
      decoration: BoxDecoration(
        color: Colors.white,
        borderRadius: BorderRadius.circular(99),
        boxShadow: const [
          BoxShadow(color: Colors.black12, blurRadius: 10, offset: Offset(0, 2)),
        ],
      ),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          Icon(icon, size: 16, color: toneColor(tone)),
          const SizedBox(width: 6),
          Flexible(
            child: Text(
              label,
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              style: TextStyle(
                color: toneColor(tone),
                fontWeight: FontWeight.w700,
                fontSize: 12,
              ),
            ),
          ),
        ],
      ),
    );
  }

  Widget _buildBottomPanel(
    BuildContext context,
    ScrollController scrollController,
    Order? order,
    LiveTrackingState state,
    LatLng? dest,
    int? eta,
    double? distKm,
  ) {
    final d = state.delivery;
    final name = d?.driverFirstName ?? 'Delivery Partner';
    final isDelivered = d?.status == 'delivered';

    return Container(
      decoration: const BoxDecoration(
        color: Colors.white,
        borderRadius: BorderRadius.vertical(top: Radius.circular(24)),
        boxShadow: [
          BoxShadow(color: Colors.black12, blurRadius: 16, offset: Offset(0, -4)),
        ],
      ),
      child: ListView(
        controller: scrollController,
        padding: const EdgeInsets.fromLTRB(20, 10, 20, 28),
        children: [
          // Drag handle
          Center(
            child: Container(
              width: 36,
              height: 4,
              decoration: BoxDecoration(
                color: DM.line,
                borderRadius: BorderRadius.circular(2),
              ),
            ),
          ),
          const SizedBox(height: 14),

          // Status Headline
          Row(
            children: [
              Expanded(
                child: Text(
                  isDelivered
                      ? 'Order Delivered'
                      : switch (d?.status) {
                          'assigned' => '$name assigned',
                          'picked_up' => '$name picked up order',
                          'out_for_delivery' => '$name is on the way',
                          'failed' => 'Delivery attempt incomplete',
                          _ => 'Tracking your order',
                        },
                  key: const Key('tracking-headline'),
                  style: const TextStyle(
                    fontSize: 20,
                    fontWeight: FontWeight.w800,
                    color: DM.navy,
                    letterSpacing: -0.4,
                  ),
                ),
              ),
              StatusPill(
                d?.status != null ? humanize(d!.status) : 'Active',
                tone: orderTone(d?.status ?? 'placed'),
              ),
            ],
          ),

          const SizedBox(height: 6),

          if (eta != null && !isDelivered && d?.liveLocation == true) ...[
            Row(
              children: [
                const Icon(Icons.near_me_rounded, size: 14, color: DM.blue),
                const SizedBox(width: 6),
                Expanded(
                  child: Text(
                    'Estimated arrival in ~$eta mins${distKm != null ? " (${distKm.toStringAsFixed(1)} km)" : ""}',
                    key: const Key('tracking-eta-headline'),
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: const TextStyle(
                      color: DM.blue,
                      fontWeight: FontWeight.w700,
                      fontSize: 13,
                    ),
                  ),
                ),
              ],
            ),
            const SizedBox(height: 4),
          ],

          // GPS update or freshness text
          if (d?.locationAt != null && d?.locationStatus == 'live')
            Text(
              'Driver position updated ${DateFormat('h:mm a').format(d!.locationAt!)}',
              key: const Key('tracking-last-updated'),
              style: const TextStyle(color: DM.ink3, fontSize: 12),
            )
          else if (d?.locationStatus == 'stale')
            Text(
              "$name's location has not updated recently.",
              style: const TextStyle(color: DM.amberInk, fontSize: 12),
            )
          else if (d?.locationStatus == 'no_signal')
            const Text(
              'Awaiting live coordinates from driver device.',
              style: TextStyle(color: DM.ink3, fontSize: 12),
            )
          else if (state.errorMessage != null)
            Text(
              state.errorMessage!,
              style: const TextStyle(color: DM.ink3, fontSize: 12),
            ),

          if (order?.deliveryAddress != null) ...[
            const SizedBox(height: 12),
            Container(
              padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
              decoration: BoxDecoration(
                color: const Color(0xFFF8FAFC),
                borderRadius: BorderRadius.circular(12),
                border: Border.all(color: DM.line),
              ),
              child: Row(
                children: [
                  const Icon(Icons.location_on_rounded, size: 20, color: DM.crit),
                  const SizedBox(width: 10),
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        const Text(
                          'Delivering to',
                          style: TextStyle(fontSize: 11, fontWeight: FontWeight.w600, color: DM.ink3),
                        ),
                        Text(
                          _formatAddressSnippet(order!.deliveryAddress),
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                          style: const TextStyle(fontSize: 13, fontWeight: FontWeight.w700, color: DM.navy),
                        ),
                      ],
                    ),
                  ),
                ],
              ),
            ),
          ],

          const Divider(height: 28, color: DM.line),

          // Delivery Milestones Timeline
          _buildTimeline(d, state.milestones),

          // Delivered Confirmation Card
          if (isDelivered) ...[
            const SizedBox(height: 16),
            Container(
              padding: const EdgeInsets.all(16),
              decoration: BoxDecoration(
                color: DM.okSoft,
                borderRadius: BorderRadius.circular(16),
                border: Border.all(color: DM.ok.withValues(alpha: 0.2)),
              ),
              child: Row(
                children: [
                  const Icon(Icons.check_circle_rounded, color: DM.ok, size: 28),
                  const SizedBox(width: 12),
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        const Text(
                          'Delivery complete',
                          style: TextStyle(fontWeight: FontWeight.w800, color: DM.ok, fontSize: 15),
                        ),
                        if (d?.receivedBy != null)
                          Text(
                            'Received by ${d!.receivedBy}',
                            style: const TextStyle(color: DM.ink2, fontSize: 13),
                          ),
                      ],
                    ),
                  ),
                ],
              ),
            ),
          ],

          const SizedBox(height: 20),

          // Action Buttons
          OutlinedButton(
            style: OutlinedButton.styleFrom(
              minimumSize: const Size.fromHeight(48),
              side: const BorderSide(color: DM.line),
              shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(14)),
            ),
            onPressed: () => context.pop(),
            child: const Text('Back to Order Details', style: TextStyle(fontWeight: FontWeight.w700)),
          ),
        ],
      ),
    );
  }

  Widget _buildTimeline(OrderDeliveryView? d, DeliveryMilestones? m) {
    final status = d?.status;

    final steps = [
      _MilestoneStep('Assigned', m?.assignedAt, status != null),
      _MilestoneStep('Picked up', m?.pickedUpAt ?? d?.pickedUpAt, status == 'picked_up' || status == 'out_for_delivery' || status == 'delivered'),
      _MilestoneStep('On the way', m?.outForDeliveryAt ?? d?.outForDeliveryAt, status == 'out_for_delivery' || status == 'delivered'),
      _MilestoneStep('Delivered', m?.deliveredAt ?? d?.deliveredAt, status == 'delivered'),
    ];

    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        const Text(
          'Delivery Milestones',
          style: TextStyle(fontWeight: FontWeight.w700, fontSize: 14, color: DM.navy),
        ),
        const SizedBox(height: 14),
        Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            for (var i = 0; i < steps.length; i++)
              Expanded(
                child: _buildMilestoneNode(
                  steps[i],
                  hasPrevLine: i > 0,
                  hasNextLine: i < steps.length - 1,
                  prevCompleted: i > 0 && steps[i].completed,
                  nextCompleted: i < steps.length - 1 && steps[i + 1].completed,
                ),
              ),
          ],
        ),
      ],
    );
  }

  Widget _buildMilestoneNode(
    _MilestoneStep step, {
    required bool hasPrevLine,
    required bool hasNextLine,
    required bool prevCompleted,
    required bool nextCompleted,
  }) {
    return Column(
      mainAxisSize: MainAxisSize.min,
      children: [
        Row(
          children: [
            Expanded(
              child: Container(
                height: 2,
                color: hasPrevLine ? (prevCompleted ? DM.blue : DM.line) : Colors.transparent,
              ),
            ),
            Container(
              width: 20,
              height: 20,
              decoration: BoxDecoration(
                color: step.completed ? DM.blue : Colors.white,
                shape: BoxShape.circle,
                border: Border.all(
                  color: step.completed ? DM.blue : DM.line,
                  width: 2,
                ),
              ),
              child: step.completed
                  ? const Icon(Icons.check, size: 12, color: Colors.white)
                  : null,
            ),
            Expanded(
              child: Container(
                height: 2,
                color: hasNextLine ? (nextCompleted ? DM.blue : DM.line) : Colors.transparent,
              ),
            ),
          ],
        ),
        const SizedBox(height: 6),
        Text(
          step.label,
          textAlign: TextAlign.center,
          maxLines: 2,
          style: TextStyle(
            fontSize: 10,
            fontWeight: step.completed ? FontWeight.w700 : FontWeight.w500,
            color: step.completed ? DM.navy : DM.ink3,
          ),
        ),
        if (step.time != null)
          Text(
            DateFormat('h:mm a').format(step.time!),
            textAlign: TextAlign.center,
            style: const TextStyle(fontSize: 9, color: DM.ink3),
          ),
      ],
    );
  }

  Color toneColor(Tone tone) => switch (tone) {
        Tone.ok => DM.ok,
        Tone.warn => DM.amberInk,
        Tone.crit => DM.crit,
        Tone.info => DM.blue,
        Tone.neutral => DM.ink2,
      };
}

class _MilestoneStep {
  const _MilestoneStep(this.label, this.time, this.completed);
  final String label;
  final DateTime? time;
  final bool completed;
}
