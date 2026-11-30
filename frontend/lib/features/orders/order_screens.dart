import 'dart:ui';
import 'package:flutter/material.dart';
import 'package:intl/intl.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';

import '../../core/api.dart';
import '../../core/commerce_models.dart';
import '../../core/idempotency.dart';
import '../../core/payments.dart';
import '../../core/providers.dart';
import '../../core/theme.dart';
import '../../core/ui.dart';
import '../../core/widgets.dart';
import '../../core/iridescent_background.dart';
import '../checkout/cart_checkout_screens.dart' show branchById, paymentLabels;

String orderStatusLabel(String s, {bool pickup = false}) => switch (s) {
      'placed' => 'Placed',
      'confirmed' => 'Confirmed',
      'picking' || 'packed' => 'Being packed',
      'ready_for_dispatch' => pickup ? 'Ready for pickup' : 'Packed, awaiting dispatch',
      'dispatched' => 'Dispatched',
      'out_for_delivery' => 'Out for delivery',
      'delivered' => pickup ? 'Collected' : 'Delivered',
      'cancelled' => 'Cancelled',
      'exception' => 'Needs attention',
      _ => humanize(s),
    };

String paymentStatusLabel(String s) => switch (s) {
      'pending' => 'Payment pending',
      'authorized' => 'Payment authorised',
      'paid' => 'Paid',
      'failed' => 'Payment failed',
      'refund_pending' => 'Refund in progress',
      'refunded' => 'Refunded',
      'partially_refunded' => 'Partly refunded',
      'cancelled' => 'Payment cancelled',
      _ => humanize(s),
    };

/// Tracking steps from the order's current status, dated from the recorded status history (GET .../history) where it
/// exists. No ETA or live location is shown: the API records neither for customer deliveries.
(List<(String, String?)>, int) trackingSteps(Order o, [List<OrderHistoryEntry> history = const []]) {
  final pickup = o.fulfillment == 'pickup';
  String? at(List<String> statuses) {
    final hits = history.where((h) => statuses.contains(h.status)).toList();
    return hits.isEmpty ? null : dateTime(hits.first.at);
  }
  final steps = <(String, String?)>[
    ('Order placed', at(['placed']) ?? dateTime(o.createdAt)),
    ('Confirmed by the store', at(['confirmed'])),
    ('Being packed', at(['picking', 'packed'])),
    if (pickup) ('Ready for pickup', at(['ready_for_dispatch']) ?? 'Collect from the store') else ('Dispatched', at(['dispatched'])),
    if (!pickup) ('Out for delivery', at(['out_for_delivery'])),
    (pickup ? 'Collected' : 'Delivered', at(['delivered']) ?? (o.status == 'delivered' ? dateTime(o.updatedAt) : null)),
  ];
  final index = switch (o.status) {
    'placed' => 0,
    'confirmed' => 1,
    'picking' || 'packed' => 2,
    'ready_for_dispatch' => pickup ? 3 : 2,
    'dispatched' => 3,
    'out_for_delivery' => 4,
    'delivered' => steps.length - 1,
    _ => 0,
  };
  return (steps, index);
}

class OrdersScreen extends ConsumerWidget {
  const OrdersScreen({super.key});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final session = ref.watch(sessionProvider);
    if (!session.signedIn) {
      return Scaffold(
        backgroundColor: const Color(0xFFF8FAFC),
        body: Stack(
          children: [
            const Positioned.fill(child: _OrdersIridescentBackground()),
            SafeArea(
              bottom: false,
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  _buildHeader(context),
                  Expanded(
                    child: Center(
                      child: Padding(
                        padding: const EdgeInsets.symmetric(horizontal: 20),
                        child: Container(
                          padding: const EdgeInsets.all(28),
                          decoration: BoxDecoration(
                            color: Colors.white.withValues(alpha: 0.75),
                            borderRadius: BorderRadius.circular(24),
                            border: Border.all(
                              color: Colors.white.withValues(alpha: 0.90),
                              width: 1.2,
                            ),
                            boxShadow: [
                              BoxShadow(
                                color: const Color(0xFF0F172A).withValues(alpha: 0.06),
                                blurRadius: 20,
                                offset: const Offset(0, 10),
                              ),
                            ],
                          ),
                          child: Column(
                            mainAxisSize: MainAxisSize.min,
                            children: [
                              Container(
                                width: 72,
                                height: 72,
                                decoration: BoxDecoration(
                                  color: const Color(0xFFE0F2FE).withValues(alpha: 0.85),
                                  borderRadius: BorderRadius.circular(22),
                                  border: Border.all(
                                    color: Colors.white.withValues(alpha: 0.95),
                                    width: 1.5,
                                  ),
                                ),
                                child: const Icon(
                                  Icons.receipt_long_rounded,
                                  size: 36,
                                  color: Color(0xFF0284C7),
                                ),
                              ),
                              const SizedBox(height: 18),
                              const Text(
                                'Your orders appear here',
                                style: TextStyle(
                                  fontSize: 20,
                                  fontWeight: FontWeight.w800,
                                  color: Color(0xFF0F172A),
                                  letterSpacing: -0.3,
                                ),
                              ),
                              const SizedBox(height: 8),
                              const Text(
                                'Sign in to view live delivery tracking, invoices, and reorder your past purchases.',
                                textAlign: TextAlign.center,
                                style: TextStyle(
                                  fontSize: 13.5,
                                  color: Color(0xFF64748B),
                                  height: 1.4,
                                ),
                              ),
                              const SizedBox(height: 22),
                              Container(
                                decoration: BoxDecoration(
                                  borderRadius: BorderRadius.circular(16),
                                  gradient: const LinearGradient(
                                    colors: [Color(0xFF2563EB), Color(0xFF1D4ED8)],
                                  ),
                                  boxShadow: [
                                    BoxShadow(
                                      color: const Color(0xFF2563EB).withValues(alpha: 0.25),
                                      blurRadius: 12,
                                      offset: const Offset(0, 4),
                                    ),
                                  ],
                                ),
                                child: Material(
                                  color: Colors.transparent,
                                  child: InkWell(
                                    borderRadius: BorderRadius.circular(16),
                                    onTap: () => context.push('/sign-in?from=/orders'),
                                    child: const Padding(
                                      padding: EdgeInsets.symmetric(horizontal: 28, vertical: 12),
                                      child: Text(
                                        'Sign in',
                                        style: TextStyle(
                                          color: Colors.white,
                                          fontWeight: FontWeight.w700,
                                          fontSize: 14,
                                        ),
                                      ),
                                    ),
                                  ),
                                ),
                              ),
                            ],
                          ),
                        ),
                      ),
                    ),
                  ),
                ],
              ),
            ),
          ],
        ),
      );
    }

    final orders = ref.watch(ordersProvider);

    return Scaffold(
      backgroundColor: const Color(0xFFF8FAFC),
      body: Stack(
        children: [
          const Positioned.fill(child: _OrdersIridescentBackground()),
          SafeArea(
            bottom: false,
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                _buildHeader(context),
                Expanded(
                  child: RefreshIndicator(
                    color: const Color(0xFF0284C7),
                    onRefresh: () async => ref.invalidate(ordersProvider),
                    child: orders.when(
                      loading: () => ListView(
                        physics: const AlwaysScrollableScrollPhysics(),
                        padding: const EdgeInsets.fromLTRB(16, 4, 16, 24),
                        children: List.generate(
                          4,
                          (_) => Padding(
                            padding: const EdgeInsets.only(bottom: 14),
                            child: ClipRRect(
                              borderRadius: BorderRadius.circular(22),
                              child: Container(
                                height: 110,
                                decoration: BoxDecoration(
                                  color: Colors.white.withValues(alpha: 0.65),
                                  borderRadius: BorderRadius.circular(22),
                                  border: Border.all(
                                    color: Colors.white.withValues(alpha: 0.85),
                                    width: 1.2,
                                  ),
                                ),
                              ),
                            ),
                          ),
                        ),
                      ),
                      error: (e, _) => ListView(
                        physics: const AlwaysScrollableScrollPhysics(),
                        children: [
                          SizedBox(
                            height: 420,
                            child: StateMessage.error(e, () => ref.invalidate(ordersProvider)),
                          ),
                        ],
                      ),
                      data: (rows) => rows.isEmpty
                          ? ListView(
                              physics: const AlwaysScrollableScrollPhysics(),
                              children: [
                                SizedBox(
                                  height: 460,
                                  child: Center(
                                    child: Padding(
                                      padding: const EdgeInsets.symmetric(horizontal: 20),
                                      child: Container(
                                        padding: const EdgeInsets.all(28),
                                        decoration: BoxDecoration(
                                          color: Colors.white.withValues(alpha: 0.75),
                                          borderRadius: BorderRadius.circular(24),
                                          border: Border.all(
                                            color: Colors.white.withValues(alpha: 0.90),
                                            width: 1.2,
                                          ),
                                          boxShadow: [
                                            BoxShadow(
                                              color: const Color(0xFF0F172A).withValues(alpha: 0.06),
                                              blurRadius: 20,
                                              offset: const Offset(0, 10),
                                            ),
                                          ],
                                        ),
                                        child: Column(
                                          mainAxisSize: MainAxisSize.min,
                                          children: [
                                            Container(
                                              width: 72,
                                              height: 72,
                                              decoration: BoxDecoration(
                                                color: const Color(0xFFE0F2FE).withValues(alpha: 0.85),
                                                borderRadius: BorderRadius.circular(22),
                                                border: Border.all(
                                                  color: Colors.white.withValues(alpha: 0.95),
                                                  width: 1.5,
                                                ),
                                              ),
                                              child: const Icon(
                                                Icons.receipt_long_rounded,
                                                size: 36,
                                                color: Color(0xFF0284C7),
                                              ),
                                            ),
                                            const SizedBox(height: 18),
                                            const Text(
                                              'No orders yet',
                                              style: TextStyle(
                                                fontSize: 20,
                                                fontWeight: FontWeight.w800,
                                                color: Color(0xFF0F172A),
                                                letterSpacing: -0.3,
                                              ),
                                            ),
                                            const SizedBox(height: 8),
                                            const Text(
                                              'When you place an order it shows up here with live status.',
                                              textAlign: TextAlign.center,
                                              style: TextStyle(
                                                fontSize: 13.5,
                                                color: Color(0xFF64748B),
                                                height: 1.4,
                                              ),
                                            ),
                                            const SizedBox(height: 22),
                                            Container(
                                              decoration: BoxDecoration(
                                                borderRadius: BorderRadius.circular(16),
                                                gradient: const LinearGradient(
                                                  colors: [Color(0xFF2563EB), Color(0xFF1D4ED8)],
                                                ),
                                                boxShadow: [
                                                  BoxShadow(
                                                    color: const Color(0xFF2563EB).withValues(alpha: 0.25),
                                                    blurRadius: 12,
                                                    offset: const Offset(0, 4),
                                                  ),
                                                ],
                                              ),
                                              child: Material(
                                                color: Colors.transparent,
                                                child: InkWell(
                                                  borderRadius: BorderRadius.circular(16),
                                                  onTap: () => context.go('/home'),
                                                  child: const Padding(
                                                    padding: EdgeInsets.symmetric(horizontal: 24, vertical: 12),
                                                    child: Text(
                                                      'Start shopping',
                                                      style: TextStyle(
                                                        color: Colors.white,
                                                        fontWeight: FontWeight.w700,
                                                        fontSize: 14,
                                                      ),
                                                    ),
                                                  ),
                                                ),
                                              ),
                                            ),
                                          ],
                                        ),
                                      ),
                                    ),
                                  ),
                                ),
                              ],
                            )
                          : ListView.builder(
                              physics: const AlwaysScrollableScrollPhysics(),
                              padding: const EdgeInsets.fromLTRB(16, 4, 16, 24),
                              itemCount: rows.length,
                              itemBuilder: (_, i) => _OrderCard(rows[i]),
                            ),
                    ),
                  ),
                ),
              ],
            ),
          ),
        ],
      ),
    );
  }

  Widget _buildHeader(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.fromLTRB(20, 10, 20, 14),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: const [
                Text(
                  'Orders',
                  style: TextStyle(
                    fontFamily: 'serif',
                    fontSize: 32,
                    fontWeight: FontWeight.w900,
                    color: Color(0xFF0F172A),
                    letterSpacing: -0.6,
                    height: 1.1,
                  ),
                ),
                SizedBox(height: 4),
                Text(
                  'Track, manage and reorder your purchases',
                  style: TextStyle(
                    fontSize: 13,
                    color: Color(0xFF475569),
                    fontWeight: FontWeight.w400,
                    letterSpacing: -0.1,
                  ),
                ),
              ],
            ),
          ),
          const SizedBox(width: 8),
          ClipRRect(
            borderRadius: BorderRadius.circular(24),
            child: BackdropFilter(
              filter: ImageFilter.blur(sigmaX: 12, sigmaY: 12),
              child: Material(
                color: Colors.transparent,
                child: InkWell(
                  onTap: () => context.push('/returns'),
                  borderRadius: BorderRadius.circular(24),
                  child: Container(
                    padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 8),
                    decoration: BoxDecoration(
                      color: Colors.white.withValues(alpha: 0.65),
                      borderRadius: BorderRadius.circular(24),
                      border: Border.all(
                        color: Colors.white.withValues(alpha: 0.90),
                        width: 1.2,
                      ),
                      boxShadow: [
                        BoxShadow(
                          color: const Color(0xFF0284C7).withValues(alpha: 0.08),
                          blurRadius: 10,
                          offset: const Offset(0, 3),
                        ),
                      ],
                    ),
                    child: Row(
                      mainAxisSize: MainAxisSize.min,
                      children: const [
                        Icon(
                          Icons.assignment_return_outlined,
                          size: 16,
                          color: Color(0xFF0284C7),
                        ),
                        SizedBox(width: 6),
                        Text(
                          'Returns',
                          style: TextStyle(
                            color: Color(0xFF0284C7),
                            fontWeight: FontWeight.w700,
                            fontSize: 13,
                            letterSpacing: -0.1,
                          ),
                        ),
                        SizedBox(width: 2),
                        Icon(
                          Icons.chevron_right_rounded,
                          size: 16,
                          color: Color(0xFF0284C7),
                        ),
                      ],
                    ),
                  ),
                ),
              ),
            ),
          ),
        ],
      ),
    );
  }
}

class _OrdersIridescentBackground extends StatelessWidget {
  const _OrdersIridescentBackground();

  @override
  Widget build(BuildContext context) => const IridescentBackground();
}



class _OrderStatusCardStyle {
  const _OrderStatusCardStyle({
    required this.gradient,
    required this.borderColor,
    required this.shadowColor,
  });

  final Gradient gradient;
  final Color borderColor;
  final Color shadowColor;
}

_OrderStatusCardStyle _orderCardStyleForStatus(String status) {
  switch (status) {
    case 'delivered':
      return _OrderStatusCardStyle(
        gradient: LinearGradient(
          begin: Alignment.topLeft,
          end: Alignment.bottomRight,
          colors: [
            Colors.white.withValues(alpha: 0.78),
            const Color(0xFFF0FDF4).withValues(alpha: 0.55),
            Colors.white.withValues(alpha: 0.42),
          ],
          stops: const [0.0, 0.50, 1.0],
        ),
        borderColor: const Color(0xFF4ADE80).withValues(alpha: 0.90),
        shadowColor: const Color(0xFF22C55E).withValues(alpha: 0.16),
      );
    case 'out_for_delivery':
    case 'dispatched':
      return _OrderStatusCardStyle(
        gradient: LinearGradient(
          begin: Alignment.topLeft,
          end: Alignment.bottomRight,
          colors: [
            Colors.white.withValues(alpha: 0.78),
            const Color(0xFFF0F9FF).withValues(alpha: 0.55),
            Colors.white.withValues(alpha: 0.42),
          ],
          stops: const [0.0, 0.50, 1.0],
        ),
        borderColor: const Color(0xFF38BDF8).withValues(alpha: 0.90),
        shadowColor: const Color(0xFF0284C7).withValues(alpha: 0.16),
      );
    case 'picking':
    case 'packed':
    case 'ready_for_dispatch':
      return _OrderStatusCardStyle(
        gradient: LinearGradient(
          begin: Alignment.topLeft,
          end: Alignment.bottomRight,
          colors: [
            Colors.white.withValues(alpha: 0.78),
            const Color(0xFFFAF5FF).withValues(alpha: 0.55),
            Colors.white.withValues(alpha: 0.42),
          ],
          stops: const [0.0, 0.50, 1.0],
        ),
        borderColor: const Color(0xFFC084FC).withValues(alpha: 0.90),
        shadowColor: const Color(0xFFA855F7).withValues(alpha: 0.16),
      );
    case 'placed':
      return _OrderStatusCardStyle(
        gradient: LinearGradient(
          begin: Alignment.topLeft,
          end: Alignment.bottomRight,
          colors: [
            Colors.white.withValues(alpha: 0.80),
            const Color(0xFFFFFBEB).withValues(alpha: 0.55),
            Colors.white.withValues(alpha: 0.42),
          ],
          stops: const [0.0, 0.50, 1.0],
        ),
        borderColor: const Color(0xFFFDE68A).withValues(alpha: 0.90),
        shadowColor: const Color(0xFFF59E0B).withValues(alpha: 0.14),
      );
    case 'cancelled':
      return _OrderStatusCardStyle(
        gradient: LinearGradient(
          begin: Alignment.topLeft,
          end: Alignment.bottomRight,
          colors: [
            Colors.white.withValues(alpha: 0.78),
            const Color(0xFFFFF1F2).withValues(alpha: 0.55),
            Colors.white.withValues(alpha: 0.42),
          ],
          stops: const [0.0, 0.50, 1.0],
        ),
        borderColor: const Color(0xFFFB7185).withValues(alpha: 0.90),
        shadowColor: const Color(0xFFF43F5E).withValues(alpha: 0.18),
      );
    default:
      return _OrderStatusCardStyle(
        gradient: LinearGradient(
          begin: Alignment.topLeft,
          end: Alignment.bottomRight,
          colors: [
            Colors.white.withValues(alpha: 0.78),
            const Color(0xFFF0F9FF).withValues(alpha: 0.55),
            Colors.white.withValues(alpha: 0.42),
          ],
          stops: const [0.0, 0.50, 1.0],
        ),
        borderColor: const Color(0xFFBAE6FD).withValues(alpha: 0.85),
        shadowColor: const Color(0xFF0284C7).withValues(alpha: 0.14),
      );
  }
}

class _OrderCard extends ConsumerWidget {
  const _OrderCard(this.o);
  final Order o;

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final branch = branchById(ref, o.locationId);
    final pickup = o.fulfillment == 'pickup';
    final cardStyle = _orderCardStyleForStatus(o.status);

    return Container(
      margin: const EdgeInsets.only(bottom: 14),
      decoration: BoxDecoration(
        borderRadius: BorderRadius.circular(22),
        border: Border.all(
          color: cardStyle.borderColor,
          width: 1.5,
        ),
        boxShadow: [
          BoxShadow(
            color: cardStyle.shadowColor,
            blurRadius: 18,
            offset: const Offset(0, 8),
          ),
          BoxShadow(
            color: Colors.white.withValues(alpha: 0.65),
            blurRadius: 2,
            offset: const Offset(0, -1),
          ),
        ],
      ),
      child: ClipRRect(
        borderRadius: BorderRadius.circular(22),
        child: BackdropFilter(
          filter: ImageFilter.blur(sigmaX: 14, sigmaY: 14),
          child: Container(
            decoration: BoxDecoration(
              gradient: cardStyle.gradient,
            ),
            child: Material(
              color: Colors.transparent,
              child: InkWell(
                onTap: () => context.push('/orders/${o.id}'),
                child: Padding(
                  padding: const EdgeInsets.fromLTRB(14, 14, 14, 14),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Row(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          // Left squircle with scooter / storefront icon
                          Container(
                            width: 44,
                            height: 44,
                            decoration: BoxDecoration(
                              borderRadius: BorderRadius.circular(14),
                              gradient: const LinearGradient(
                                begin: Alignment.topLeft,
                                end: Alignment.bottomRight,
                                colors: [Color(0xFFE0F2FE), Color(0xFFBAE6FD)],
                              ),
                              border: Border.all(
                                color: Colors.white,
                                width: 1.4,
                              ),
                              boxShadow: [
                                BoxShadow(
                                  color: const Color(0xFF0284C7).withValues(alpha: 0.18),
                                  blurRadius: 8,
                                  offset: const Offset(0, 3),
                                ),
                              ],
                            ),
                            alignment: Alignment.center,
                            child: Icon(
                              pickup ? Icons.storefront_rounded : Icons.moped_rounded,
                              color: const Color(0xFF0284C7),
                              size: 23,
                            ),
                          ),
                          const SizedBox(width: 12),
                          // Order reference & details
                          Expanded(
                            child: Column(
                              crossAxisAlignment: CrossAxisAlignment.start,
                              children: [
                                Text(
                                  o.reference,
                                  style: const TextStyle(
                                    fontWeight: FontWeight.w800,
                                    fontSize: 14.5,
                                    color: Color(0xFF0F172A),
                                    letterSpacing: -0.2,
                                  ),
                                ),
                                const SizedBox(height: 3),
                                Text(
                                  '${shortDate(o.createdAt)} · ${o.itemCount} item${o.itemCount == 1 ? '' : 's'}${branch == null ? '' : ' · ${branch.name}'}',
                                  maxLines: 1,
                                  overflow: TextOverflow.ellipsis,
                                  style: const TextStyle(
                                    color: Color(0xFF64748B),
                                    fontSize: 12,
                                    fontWeight: FontWeight.w500,
                                  ),
                                ),
                              ],
                            ),
                          ),
                          const SizedBox(width: 8),
                          // Total price
                          Text(
                            money(o.grandTotal, o.currency),
                            style: const TextStyle(
                              fontWeight: FontWeight.w900,
                              fontSize: 15.5,
                              color: Color(0xFF0F172A),
                              letterSpacing: -0.3,
                            ),
                          ),
                        ],
                      ),
                      const SizedBox(height: 12),
                      // Bottom row: Status pill + Buy Again (if delivered) + Circular right arrow button
                      Row(
                        children: [
                          Expanded(
                            child: Wrap(
                              spacing: 8,
                              runSpacing: 6,
                              crossAxisAlignment: WrapCrossAlignment.center,
                              children: [
                                _buildStatusBadge(o.status, pickup),
                                if (o.status == 'delivered')
                                  _buildBuyAgainButton(context, ref),
                                if (o.isOnline || o.paymentStatus != 'pending')
                                  _buildPaymentBadge(o.paymentStatus),
                              ],
                            ),
                          ),
                          const SizedBox(width: 8),
                          // Circular chevron button on right
                          Container(
                            width: 32,
                            height: 32,
                            decoration: BoxDecoration(
                              shape: BoxShape.circle,
                              color: Colors.white.withValues(alpha: 0.95),
                              border: Border.all(
                                color: Colors.white,
                                width: 1.2,
                              ),
                              boxShadow: [
                                BoxShadow(
                                  color: const Color(0xFF0F172A).withValues(alpha: 0.08),
                                  blurRadius: 8,
                                  offset: const Offset(0, 2),
                                ),
                              ],
                            ),
                            alignment: Alignment.center,
                            child: const Icon(
                              Icons.chevron_right_rounded,
                              size: 20,
                              color: Color(0xFF2563EB),
                            ),
                          ),
                        ],
                      ),
                    ],
                  ),
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }

  Widget _buildStatusBadge(String status, bool pickup) {
    switch (status) {
      case 'placed':
        return _buildPill(
          icon: Icons.access_time_rounded,
          label: 'Placed',
          bg: const Color(0xFFFEF3C7),
          border: const Color(0xFFFDE68A),
          textCol: const Color(0xFFB45309),
          iconCol: const Color(0xFFD97706),
        );
      case 'confirmed':
        return _buildPill(
          icon: Icons.check_circle_outline_rounded,
          label: 'Confirmed',
          bg: const Color(0xFFE0F2FE),
          border: const Color(0xFFBAE6FD),
          textCol: const Color(0xFF0369A1),
          iconCol: const Color(0xFF0284C7),
        );
      case 'picking':
      case 'packed':
        return _buildPill(
          icon: Icons.inventory_2_rounded,
          label: 'Being packed',
          bg: const Color(0xFFF3E8FF),
          border: const Color(0xFFE9D5FF),
          textCol: const Color(0xFF7E22CE),
          iconCol: const Color(0xFF9333EA),
        );
      case 'ready_for_dispatch':
        return _buildPill(
          icon: Icons.inventory_2_rounded,
          label: pickup ? 'Ready for pickup' : 'Packed, awaiting dispatch',
          bg: const Color(0xFFF3E8FF),
          border: const Color(0xFFE9D5FF),
          textCol: const Color(0xFF7E22CE),
          iconCol: const Color(0xFF9333EA),
        );
      case 'dispatched':
        return _buildPill(
          icon: Icons.local_shipping_rounded,
          label: 'Dispatched',
          bg: const Color(0xFFE0E7FF),
          border: const Color(0xFFC7D2FE),
          textCol: const Color(0xFF3730A3),
          iconCol: const Color(0xFF4F46E5),
        );
      case 'out_for_delivery':
        return _buildPill(
          icon: Icons.local_shipping_rounded,
          label: 'Out for delivery',
          bg: const Color(0xFFDBEAFE),
          border: const Color(0xFFBFDBFE),
          textCol: const Color(0xFF1D4ED8),
          iconCol: const Color(0xFF2563EB),
        );
      case 'delivered':
        return _buildPill(
          icon: Icons.check_circle_rounded,
          label: pickup ? 'Collected' : 'Delivered',
          bg: const Color(0xFFDCFCE7),
          border: const Color(0xFFBBF7D0),
          textCol: const Color(0xFF15803D),
          iconCol: const Color(0xFF16A34A),
        );
      case 'cancelled':
        return _buildPill(
          icon: Icons.cancel_rounded,
          label: 'Cancelled',
          bg: const Color(0xFFFEE2E2),
          border: const Color(0xFFFECACA),
          textCol: const Color(0xFFB91C1C),
          iconCol: const Color(0xFFDC2626),
        );
      case 'exception':
        return _buildPill(
          icon: Icons.warning_amber_rounded,
          label: 'Needs attention',
          bg: const Color(0xFFFFEDD5),
          border: const Color(0xFFFED7AA),
          textCol: const Color(0xFFC2410C),
          iconCol: const Color(0xFFEA580C),
        );
      default:
        return _buildPill(
          icon: Icons.info_outline_rounded,
          label: orderStatusLabel(status, pickup: pickup),
          bg: const Color(0xFFF1F5F9),
          border: const Color(0xFFE2E8F0),
          textCol: const Color(0xFF334155),
          iconCol: const Color(0xFF64748B),
        );
    }
  }

  Widget _buildPill({
    required IconData icon,
    required String label,
    required Color bg,
    required Color border,
    required Color textCol,
    required Color iconCol,
  }) {
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 5),
      decoration: BoxDecoration(
        color: bg.withValues(alpha: 0.90),
        borderRadius: BorderRadius.circular(20),
        border: Border.all(color: border, width: 1.0),
      ),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          Icon(icon, size: 14, color: iconCol),
          const SizedBox(width: 5),
          Text(
            label,
            style: TextStyle(
              color: textCol,
              fontWeight: FontWeight.w700,
              fontSize: 12,
            ),
          ),
        ],
      ),
    );
  }

  Widget _buildBuyAgainButton(BuildContext context, WidgetRef ref) {
    return Material(
      key: Key('reorder-card-${o.id}'),
      color: Colors.transparent,
      child: InkWell(
        onTap: () async {
          try {
            final res = await ref.read(orderRepoProvider).reorder(o.id);
            ref.invalidate(cartProvider);
            if (context.mounted) {
              final added = res['reorder_summary']?['added_count'] ?? res['items']?.length ?? 0;
              toast(context, 'Added $added item${added == 1 ? "" : "s"} to your cart');
              context.push('/cart');
            }
          } catch (_) {
            if (context.mounted) toast(context, 'Could not add items to cart');
          }
        },
        borderRadius: BorderRadius.circular(20),
        child: Container(
          padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 5),
          decoration: BoxDecoration(
            color: const Color(0xFFE0F2FE).withValues(alpha: 0.90),
            borderRadius: BorderRadius.circular(20),
            border: Border.all(
              color: const Color(0xFFBAE6FD),
              width: 1.0,
            ),
          ),
          child: Row(
            mainAxisSize: MainAxisSize.min,
            children: const [
              Icon(Icons.replay_rounded, size: 14, color: Color(0xFF0284C7)),
              SizedBox(width: 5),
              Text(
                'Buy Again',
                style: TextStyle(
                  color: Color(0xFF0284C7),
                  fontWeight: FontWeight.w700,
                  fontSize: 12,
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }

  Widget _buildPaymentBadge(String paymentStatus) {
    final (bg, border, textCol, icon) = switch (paymentStatus) {
      'paid' => (
          const Color(0xFFDCFCE7),
          const Color(0xFFBBF7D0),
          const Color(0xFF15803D),
          Icons.check_rounded,
        ),
      'pending' => (
          const Color(0xFFFEF3C7),
          const Color(0xFFFDE68A),
          const Color(0xFFB45309),
          Icons.access_time_rounded,
        ),
      'failed' => (
          const Color(0xFFFEE2E2),
          const Color(0xFFFECACA),
          const Color(0xFFB91C1C),
          Icons.error_outline_rounded,
        ),
      _ => (
          const Color(0xFFF1F5F9),
          const Color(0xFFE2E8F0),
          const Color(0xFF334155),
          Icons.credit_card_rounded,
        ),
    };

    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 5),
      decoration: BoxDecoration(
        color: bg.withValues(alpha: 0.90),
        borderRadius: BorderRadius.circular(20),
        border: Border.all(color: border, width: 1.0),
      ),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          Icon(icon, size: 13, color: textCol),
          const SizedBox(width: 4),
          Text(
            paymentStatusLabel(paymentStatus),
            style: TextStyle(
              color: textCol,
              fontWeight: FontWeight.w700,
              fontSize: 11.5,
            ),
          ),
        ],
      ),
    );
  }
}


final _historyProvider = FutureProvider.autoDispose.family<List<OrderHistoryEntry>, int>((ref, id) => ref.watch(orderRepoProvider).history(id));
final _deliveryProvider = FutureProvider.autoDispose.family<OrderDeliveryView?, int>((ref, id) => ref.watch(orderRepoProvider).delivery(id));
final _paymentViewProvider = FutureProvider.autoDispose.family<PaymentStatusView, int>((ref, id) => ref.watch(orderRepoProvider).payment(id));
final _invoicesProvider = FutureProvider.autoDispose<List<InvoiceBrief>>((ref) => ref.watch(orderRepoProvider).invoices());
final orderFeedbackProvider =
    FutureProvider.autoDispose.family<List<OrderFeedback>, int>((ref, id) => ref.watch(aftersalesRepoProvider).feedback(id));

class OrderDetailScreen extends ConsumerStatefulWidget {
  const OrderDetailScreen({super.key, required this.orderId, this.justPlaced = false, this.payNow = false});
  final int orderId;
  final bool justPlaced;
  final bool payNow;
  @override
  ConsumerState<OrderDetailScreen> createState() => _OrderDetailScreenState();
}

class _OrderDetailScreenState extends ConsumerState<OrderDetailScreen> {
  bool paying = false;
  bool _autoPayDone = false;
  bool _reordering = false;
  PayResult? lastResult;

  Future<void> _reorder(Order o) async {
    if (_reordering) return;
    setState(() => _reordering = true);
    try {
      final res = await ref.read(orderRepoProvider).reorder(o.id);
      ref.invalidate(cartProvider);
      if (!mounted) return;
      final added = res['reorder_summary']?['added_count'] ?? res['items']?.length ?? 0;
      final skipped = res['reorder_summary']?['skipped_count'] ?? 0;
      if (skipped > 0) {
        toast(context, 'Added $added item${added == 1 ? "" : "s"} to cart ($skipped out of stock)');
      } else {
        toast(context, 'Added $added item${added == 1 ? "" : "s"} to your cart');
      }
      context.push('/cart');
    } on ApiError catch (e) {
      if (mounted) toast(context, e.message);
    } catch (_) {
      if (mounted) toast(context, 'Could not add items to cart');
    } finally {
      if (mounted) setState(() => _reordering = false);
    }
  }

  void _refresh() {
    ref.invalidate(orderProvider(widget.orderId));
    ref.invalidate(_paymentViewProvider(widget.orderId));
    ref.invalidate(_historyProvider(widget.orderId));
    ref.invalidate(_deliveryProvider(widget.orderId));
    ref.invalidate(ordersProvider);
  }

  Future<void> _pay(Order o) async {
    if (paying) return;
    setState(() {
      paying = true;
      lastResult = null;
    });
    try {
      final r = await payOrder(ref.read(orderRepoProvider), ref.read(paymentRunnerProvider), o, idempotencyKey: newIdempotencyKey('pay'));
      if (!mounted) return;
      setState(() => lastResult = r);
      if (r.outcome == PayOutcome.paid) toast(context, 'Payment received. Thank you!');
    } on ApiError catch (e) {
      if (mounted) setState(() => lastResult = PayResult(PayOutcome.failed, e.message));
    } finally {
      _refresh();
      if (mounted) setState(() => paying = false);
    }
  }

  Future<void> _cancel(Order o, {required bool request}) async {
    final reason = await askText(context, title: request ? 'Request cancellation' : 'Cancel this order?',
        hint: 'Tell us why (required)', action: request ? 'Send request' : 'Cancel order');
    if (reason == null) return;
    try {
      if (request) {
        await ref.read(orderRepoProvider).requestCancellation(o.id, reason);
        if (mounted) toast(context, 'Cancellation requested. The store will review it.');
      } else {
        await ref.read(orderRepoProvider).cancel(o.id, reason);
        if (mounted) toast(context, 'Order cancelled');
      }
    } on ApiError catch (e) {
      if (mounted) toast(context, e.message);
    }
    _refresh();
  }

  @override
  Widget build(BuildContext context) {
    final v = ref.watch(orderProvider(widget.orderId));
    return Scaffold(
      appBar: AppBar(title: Text(v.valueOrNull?.reference ?? 'Order')),
      body: v.when(
        loading: () => const Center(child: CircularProgressIndicator()),
        error: (e, _) => StateMessage.error(e, () => ref.invalidate(orderProvider(widget.orderId))),
        data: (o) {
          if (widget.payNow && !_autoPayDone && o.awaitingPayment) {
            _autoPayDone = true;
            Future.microtask(() => _pay(o));
          }
          return RefreshIndicator(onRefresh: () async => _refresh(), child: _body(o));
        },
      ),
    );
  }

  Widget _body(Order o) {
    final pickup = o.fulfillment == 'pickup';
    final branch = branchById(ref, o.locationId);
    final (steps, current) = trackingSteps(o, ref.watch(_historyProvider(o.id)).valueOrNull ?? const []);
    final pay = ref.watch(_paymentViewProvider(o.id)).valueOrNull;
    final invoices = (ref.watch(_invoicesProvider).valueOrNull ?? const <InvoiceBrief>[]).where((i) => i.orderId == o.id).toList();
    final feedback = ref.watch(orderFeedbackProvider(o.id)).valueOrNull ?? const <OrderFeedback>[];
    final cancellable = o.status == 'placed' || o.status == 'confirmed';
    // after confirmation, before the order leaves the store: the customer can only ask (server rule PRE_DISPATCH)
    final requestable = const ['picking', 'packed', 'ready_for_dispatch'].contains(o.status);
    return ListView(padding: const EdgeInsets.all(16), children: [
      if (widget.justPlaced)
        Container(
          margin: const EdgeInsets.only(bottom: 12),
          padding: const EdgeInsets.all(16),
          decoration: BoxDecoration(gradient: DM.heroGradient, borderRadius: BorderRadius.circular(DM.radius)),
          child: Row(children: [
            const Icon(Icons.check_circle_rounded, color: Colors.white, size: 32), const SizedBox(width: 12),
            Expanded(child: Text(o.awaitingPayment ? 'Order placed. Complete the payment to confirm it.'
                : 'Order placed! ${pickup ? 'We will tell you when it is ready for pickup.' : 'We will deliver it to you soon.'}',
                style: const TextStyle(color: Colors.white, fontWeight: FontWeight.w800))),
          ]),
        ),
      Panel(child: Row(children: [
        Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text(o.reference, style: const TextStyle(fontWeight: FontWeight.w900, fontSize: 18)),
          Text('Placed ${dateTime(o.createdAt)}', style: const TextStyle(color: DM.ink3, fontSize: 12)),
          if (branch != null) Text('${pickup ? 'Pickup at' : 'From'} ${branch.name}, ${branch.city}', style: const TextStyle(color: DM.ink2, fontSize: 13)),
        ])),
        StatusPill(orderStatusLabel(o.status, pickup: pickup), tone: orderTone(o.status)),
      ])),
      if (o.awaitingPayment || paying || lastResult != null) _PaymentPanel(order: o, paying: paying, result: lastResult, onPay: () => _pay(o)),
      Panel(title: o.status == 'cancelled' ? 'Cancelled' : 'Tracking', child: o.status == 'cancelled'
          ? Text(o.cancelReason == null ? 'This order was cancelled.' : 'Reason: ${o.cancelReason}', style: const TextStyle(color: DM.ink2))
          : Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              if (o.status == 'exception')
                const Padding(padding: EdgeInsets.only(bottom: 10), child: StatusPill('The store is resolving an issue with this order', tone: Tone.warn)),
              StepTimeline(steps: steps, current: current),
              Text('Last update ${dateTime(o.updatedAt)}. Pull down to refresh.', style: const TextStyle(color: DM.ink3, fontSize: 12)),
            ])),
      if (!pickup && o.status != 'cancelled')
        if (ref.watch(_deliveryProvider(o.id)).valueOrNull case final d?) _DeliveryPanel(d, orderId: o.id),
      Panel(title: 'Items', child: Column(children: [
        for (final i in o.items)
          Padding(padding: const EdgeInsets.symmetric(vertical: 5), child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Text('${i.quantity} × ${i.productName}', style: const TextStyle(fontWeight: FontWeight.w600)),
              Text('${i.skuCode} · ${money(i.unitPrice, o.currency)} each', style: const TextStyle(color: DM.ink3, fontSize: 12)),
            ])),
            Text(money(i.lineTotal, o.currency), style: const TextStyle(fontWeight: FontWeight.w700)),
          ])),
        const Divider(height: 22),
        AmountRow('Subtotal', money(o.subtotal, o.currency)),
        AmountRow(o.pricesIncludeTax ? 'Tax (included)' : 'Tax', money(o.taxTotal, o.currency)),
        if (num.tryParse(o.discountTotal) != 0) AmountRow('Discount', '− ${money(o.discountTotal, o.currency)}', color: DM.ok),
        if (!pickup) AmountRow('Delivery', o.membershipBenefit != null ? 'Free (membership)' : money(o.deliveryFee, o.currency),
            color: o.membershipBenefit != null ? DM.ok : null),
        AmountRow('Total', money(o.grandTotal, o.currency), strong: true),
        const SizedBox(height: 6),
        Row(children: [
          Expanded(child: Text(paymentLabels[o.paymentMethod] ?? humanize(o.paymentMethod), style: const TextStyle(color: DM.ink2, fontSize: 13))),
          StatusPill(paymentStatusLabel(o.paymentStatus), tone: paymentTone(o.paymentStatus)),
        ]),
      ])),
      if (o.deliveryAddress != null)
        Panel(title: 'Delivery address', child: Text([
          o.deliveryAddress!['recipient_name'], o.deliveryAddress!['line1'], o.deliveryAddress!['line2'], o.deliveryAddress!['city'],
          o.deliveryAddress!['postal_code'], o.deliveryAddress!['phone'],
        ].where((e) => e != null && '$e'.isNotEmpty).join('\n'), style: const TextStyle(color: DM.ink2, height: 1.4))),
      if (pay != null && pay.refunds.isNotEmpty)
        Panel(title: 'Refunds', child: Column(children: [
          for (final r in pay.refunds)
            ListTile(contentPadding: EdgeInsets.zero, title: Text(minorMoney(r.amountMinor, r.currency), style: const TextStyle(fontWeight: FontWeight.w800)),
                subtitle: Text('${humanize(r.reason)} · ${shortDate(r.createdAt)}${r.processedAt != null ? ' · processed ${shortDate(r.processedAt!)}' : ''}'),
                trailing: StatusPill(humanize(r.status), tone: genericTone(r.status))),
        ])),
      if (invoices.isNotEmpty)
        Panel(title: 'Invoices', child: Column(children: [
          for (final i in invoices)
            ListTile(contentPadding: EdgeInsets.zero, leading: const Icon(Icons.description_outlined, color: DM.blue),
                title: Text(i.number, style: const TextStyle(fontWeight: FontWeight.w700)),
                subtitle: Text('${i.kind == 'credit_note' ? 'Credit note' : 'Tax invoice'} · ${shortDate(i.issuedAt)}'),
                trailing: Text(money(i.grandTotal, i.currency), style: const TextStyle(fontWeight: FontWeight.w800))),
        ])),
      if (feedback.isNotEmpty)
        Panel(title: 'Your feedback', child: Column(children: [
          for (final f in feedback)
            ListTile(contentPadding: EdgeInsets.zero,
                leading: Icon(f.kind == 'complaint' ? Icons.report_problem_outlined : Icons.rate_review_outlined, color: DM.blue),
                title: Text('${humanize(f.kind)} · ${humanize(f.category)}', style: const TextStyle(fontWeight: FontWeight.w700)),
                subtitle: Text([f.comment, if (f.adminResponse != null) 'Store reply: ${f.adminResponse}'].join('\n')),
                trailing: StatusPill(humanize(f.status), tone: genericTone(f.status))),
        ])),
      const SizedBox(height: 4),
      Wrap(spacing: 10, runSpacing: 10, children: [
        if (o.status == 'delivered' || o.status == 'confirmed' || o.status == 'cancelled')
          FilledButton.icon(
            key: const Key('reorder-button'),
            style: FilledButton.styleFrom(
              minimumSize: const Size(0, 44),
              backgroundColor: DM.blue,
              shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(DM.radius)),
            ),
            onPressed: _reordering ? null : () => _reorder(o),
            icon: _reordering
                ? const SizedBox(width: 16, height: 16, child: CircularProgressIndicator(strokeWidth: 2, color: Colors.white))
                : const Icon(Icons.replay_rounded, size: 18),
            label: Text(_reordering ? 'Adding to cart...' : 'Buy Again', style: const TextStyle(fontWeight: FontWeight.w700)),
          ),
        if (o.status == 'delivered')
          OutlinedButton.icon(style: OutlinedButton.styleFrom(minimumSize: const Size(0, 44)), onPressed: () => context.push('/orders/${o.id}/return'),
              icon: const Icon(Icons.assignment_return_outlined), label: const Text('Return items')),
        // server rules: complaints once the store has the order (not while just placed), feedback after delivery
        if (o.status != 'cancelled' && o.status != 'placed')
          OutlinedButton.icon(style: OutlinedButton.styleFrom(minimumSize: const Size(0, 44)), onPressed: () async {
            final posted = await showFeedbackSheet(context, ref, o);
            if (posted) ref.invalidate(orderFeedbackProvider(o.id));
          }, icon: const Icon(Icons.support_agent_rounded), label: Text(o.status == 'delivered' ? 'Feedback or complaint' : 'Report a problem')),
        OutlinedButton.icon(style: OutlinedButton.styleFrom(minimumSize: const Size(0, 44)),
            onPressed: () => context.push('/support/new?order=${o.id}&ref=${Uri.encodeComponent(o.reference)}'),
            icon: const Icon(Icons.help_outline_rounded), label: const Text('Get help')),
        if (cancellable)
          OutlinedButton.icon(style: OutlinedButton.styleFrom(minimumSize: const Size(0, 44), foregroundColor: DM.crit),
              onPressed: () => _cancel(o, request: false), icon: const Icon(Icons.cancel_outlined), label: const Text('Cancel order')),
        if (requestable)
          OutlinedButton.icon(style: OutlinedButton.styleFrom(minimumSize: const Size(0, 44), foregroundColor: DM.crit),
              onPressed: () => _cancel(o, request: true), icon: const Icon(Icons.cancel_outlined), label: const Text('Request cancellation')),
      ]),
      const SizedBox(height: 24),
    ]);
  }
}

class _PaymentPanel extends StatelessWidget {
  const _PaymentPanel({required this.order, required this.paying, required this.result, required this.onPay});
  final Order order;
  final bool paying;
  final PayResult? result;
  final VoidCallback onPay;
  @override
  Widget build(BuildContext context) {
    final r = result;
    final (icon, color, text) = paying
        ? (Icons.lock_rounded, DM.blue, 'Secure payment in progress. Do not close the app.')
        : r == null
            ? (Icons.payments_rounded, DM.amberInk, order.paymentStatus == 'failed' ? 'The last payment did not go through.' : 'This order is waiting for payment.')
            : switch (r.outcome) {
                PayOutcome.paid => (Icons.verified_rounded, DM.ok, 'Payment received and confirmed by DealsMart.'),
                PayOutcome.pending => (Icons.hourglass_top_rounded, DM.amberInk, r.message),
                PayOutcome.cancelled => (Icons.info_outline_rounded, DM.ink2, 'Payment cancelled. You have not been charged.'),
                PayOutcome.failed => (Icons.error_outline_rounded, DM.crit, r.message),
              };
    final showPay = !paying && order.awaitingPayment && r?.outcome != PayOutcome.paid && r?.outcome != PayOutcome.pending;
    return Panel(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Row(children: [
        paying ? const SizedBox(width: 24, height: 24, child: CircularProgressIndicator(strokeWidth: 2.5)) : Icon(icon, color: color),
        const SizedBox(width: 12),
        Expanded(child: Text(text, key: const Key('payment-message'), style: TextStyle(color: color, fontWeight: FontWeight.w700))),
      ]),
      if (order.reservationExpiresAt != null && order.awaitingPayment)
        Padding(padding: const EdgeInsets.only(top: 6), child: Text('Items are held for you until ${dateTime(order.reservationExpiresAt!)}.',
            style: const TextStyle(color: DM.ink3, fontSize: 12))),
      if (showPay) ...[
        const SizedBox(height: 12),
        FilledButton.icon(key: const Key('pay-now'), onPressed: onPay, icon: const Icon(Icons.lock_rounded),
            label: Text('Pay ${money(order.grandTotal, order.currency)}')),
      ],
    ]));
  }
}

Future<String?> askText(BuildContext context, {required String title, required String hint, required String action, int min = 3}) {
  final c = TextEditingController();
  return showDialog<String>(context: context, builder: (ctx) => StatefulBuilder(builder: (ctx, set) => AlertDialog(
    title: Text(title),
    content: TextField(controller: c, autofocus: true, maxLength: 500, maxLines: 3, onChanged: (_) => set(() {}),
        decoration: InputDecoration(hintText: hint)),
    actions: [
      TextButton(onPressed: () => Navigator.pop(ctx), child: const Text('Back')),
      FilledButton(style: FilledButton.styleFrom(minimumSize: const Size(0, 44)),
          onPressed: c.text.trim().length >= min ? () => Navigator.pop(ctx, c.text.trim()) : null, child: Text(action)),
    ],
  )));
}

const feedbackCategories = {'delivery': 'Delivery', 'product_quality': 'Product quality', 'packaging': 'Packaging', 'staff': 'Staff',
  'billing': 'Billing', 'other': 'Other'};

/// Order feedback (with a rating) or a complaint (tracked by the store until resolved). One feedback per order and one
/// open complaint at a time are enforced by the server.
Future<bool> showFeedbackSheet(BuildContext context, WidgetRef ref, Order o) async {
  final delivered = o.status == 'delivered';
  var kind = delivered ? 'feedback' : 'complaint';
  var category = 'delivery';
  int? rating;
  var busy = false;
  final comment = TextEditingController();
  final posted = await showModalBottomSheet<bool>(context: context, isScrollControlled: true, showDragHandle: true, builder: (ctx) => StatefulBuilder(
    builder: (ctx, set) => Padding(
      padding: EdgeInsets.fromLTRB(20, 0, 20, MediaQuery.viewInsetsOf(ctx).bottom + 20),
      child: SingleChildScrollView(child: Column(crossAxisAlignment: CrossAxisAlignment.start, mainAxisSize: MainAxisSize.min, children: [
        Text('About order ${o.reference}', style: Theme.of(ctx).textTheme.titleLarge),
        const SizedBox(height: 12),
        if (delivered) SegmentedButton<String>(segments: const [
          ButtonSegment(value: 'feedback', label: Text('Feedback'), icon: Icon(Icons.rate_review_outlined)),
          ButtonSegment(value: 'complaint', label: Text('Complaint'), icon: Icon(Icons.report_problem_outlined)),
        ], selected: {kind}, onSelectionChanged: (s) => set(() => kind = s.first)),
        const SizedBox(height: 12),
        DropdownButtonFormField<String>(initialValue: category, decoration: const InputDecoration(labelText: 'Topic'),
            items: [for (final e in feedbackCategories.entries) DropdownMenuItem(value: e.key, child: Text(e.value))],
            onChanged: (v) => set(() => category = v!)),
        if (kind == 'feedback') ...[
          const SizedBox(height: 12),
          const Text('Rating', style: TextStyle(fontWeight: FontWeight.w700)),
          Row(children: [
            for (var i = 1; i <= 5; i++)
              IconButton(tooltip: '$i star${i == 1 ? '' : 's'}', onPressed: () => set(() => rating = i),
                  icon: Icon(rating != null && rating! >= i ? Icons.star_rounded : Icons.star_outline_rounded, color: DM.amber, size: 32)),
          ]),
        ],
        const SizedBox(height: 8),
        TextField(controller: comment, maxLines: 4, maxLength: 2000, onChanged: (_) => set(() {}),
            decoration: InputDecoration(labelText: kind == 'complaint' ? 'What went wrong?' : 'Your comments')),
        FilledButton(
          onPressed: busy || comment.text.trim().length < 3 || (kind == 'feedback' && rating == null) ? null : () async {
            set(() => busy = true);
            try {
              await ref.read(aftersalesRepoProvider).postFeedback(o.id, kind: kind, category: category, rating: kind == 'feedback' ? rating : null,
                  comment: comment.text);
              if (ctx.mounted) Navigator.pop(ctx, true);
            } on ApiError catch (e) {
              set(() => busy = false);
              if (ctx.mounted) toast(ctx, e.message);
            }
          },
          child: Text(kind == 'complaint' ? 'Send complaint' : 'Send feedback'),
        ),
      ])),
    ),
  ));
  if (posted == true && context.mounted) toast(context, kind == 'complaint' ? 'Complaint sent. The store will respond here.' : 'Thanks for your feedback!');
  return posted == true;
}


/// The driver bringing a home-delivery order: recorded times only, and the driver's last shared position only while the
/// order is out for delivery and the position is fresh. No route, arrival estimate or driver phone number is shown.
class _DeliveryPanel extends ConsumerWidget {
  const _DeliveryPanel(this.d, {this.orderId});
  final OrderDeliveryView d;
  final int? orderId;

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final name = d.driverFirstName ?? 'Your driver';
    Widget line(String text, [Color color = DM.ink2]) => Padding(padding: const EdgeInsets.only(top: 4), child: Text(text, style: TextStyle(color: color)));
    final isEligible = !d.failed && d.status != 'delivered' && d.status != 'failed' &&
        (d.status == 'assigned' || d.status == 'picked_up' || d.status == 'out_for_delivery');
    final effectiveOrderId = orderId ?? d.orderId;

    return Panel(title: 'Delivery', child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Row(children: [
        const Icon(Icons.delivery_dining_rounded, color: DM.blue),
        const SizedBox(width: 8),
        Expanded(child: Text(switch (d.status) {
          'assigned' => '$name will collect your order from the store',
          'picked_up' => '$name has your order',
          'out_for_delivery' => '$name is on the way',
          'delivered' => 'Delivered${d.receivedBy != null ? ' · received by ${d.receivedBy}' : ''}',
          'failed' => 'The delivery attempt was not completed. The store will contact you.',
          _ => name,
        }, key: const Key('delivery-headline'), style: const TextStyle(fontWeight: FontWeight.w800))),
      ]),
      if (d.attempt > 1) line('Delivery attempt ${d.attempt}'),
      if (d.pickedUpAt != null) line('Collected from the store ${dateTime(d.pickedUpAt!)}'),
      if (d.outForDeliveryAt != null) line('Out for delivery ${dateTime(d.outForDeliveryAt!)}'),
      if (d.deliveredAt != null) line('Delivered ${dateTime(d.deliveredAt!)}'),
      if (d.cashCollected != null) line('Cash paid to the driver: ${money(d.cashCollected!)}'),
      if (isEligible && effectiveOrderId != null) ...[
        const SizedBox(height: 10),
        FilledButton.icon(
          key: const Key('track-live-delivery'),
          onPressed: () => context.push('/orders/$effectiveOrderId/track'),
          icon: const Icon(Icons.navigation_rounded),
          label: const Text('Track Live Delivery'),
        ),
      ],
      if (d.status == 'out_for_delivery') ...[
        const SizedBox(height: 8),
        if (d.liveLocation)
          OutlinedButton.icon(
            key: const Key('driver-location'),
            onPressed: () => ref.read(mapLinkOpenerProvider)(Uri.https('www.google.com', '/maps/search/', {'api': '1', 'query': '${d.lat},${d.lng}'})),
            icon: const Icon(Icons.location_on_rounded),
            label: Text('See $name on the map (updated ${DateFormat('h:mm a').format(d.locationAt!)})'),
          )
        else
          line(d.locationStatus == 'stale' ? "$name's location has not updated recently." : "$name's location is not available yet.", DM.ink3),
      ],
    ]));
  }
}
