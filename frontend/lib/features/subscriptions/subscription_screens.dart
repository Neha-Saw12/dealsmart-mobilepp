import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';

import '../../core/api.dart';
import '../../core/commerce_models.dart';
import '../../core/providers.dart';
import '../../core/theme.dart';
import '../../core/ui.dart';
import '../../core/widgets.dart';
import '../orders/order_screens.dart' show askText;
import '../profile/account_screens.dart' show addressesProvider;

/// Product Subscriptions listing screen (recurring groceries and household essentials).
class ProductSubscriptionsScreen extends ConsumerStatefulWidget {
  const ProductSubscriptionsScreen({super.key});

  @override
  ConsumerState<ProductSubscriptionsScreen> createState() => _ProductSubscriptionsScreenState();
}

class _ProductSubscriptionsScreenState extends ConsumerState<ProductSubscriptionsScreen> {
  void _refresh() {
    ref.invalidate(productSubscriptionsProvider);
  }

  void _showPlanDetails(BuildContext context, _ShoppingPlanItem plan) {
    showModalBottomSheet(
      context: context,
      isScrollControlled: true,
      backgroundColor: Colors.transparent,
      builder: (ctx) => Container(
        decoration: const BoxDecoration(
          color: Colors.white,
          borderRadius: BorderRadius.vertical(top: Radius.circular(28)),
        ),
        padding: const EdgeInsets.fromLTRB(20, 12, 20, 28),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Center(
              child: Container(
                width: 44,
                height: 4.5,
                decoration: BoxDecoration(
                  color: const Color(0xFFCBD5E1),
                  borderRadius: BorderRadius.circular(3),
                ),
              ),
            ),
            const SizedBox(height: 20),
            Row(
              children: [
                Container(
                  width: 48,
                  height: 48,
                  decoration: BoxDecoration(
                    color: plan.iconBg,
                    borderRadius: BorderRadius.circular(16),
                  ),
                  child: Center(child: Icon(plan.icon, color: Colors.white, size: 26)),
                ),
                const SizedBox(width: 14),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Row(
                        children: [
                          Text(
                            plan.title,
                            style: const TextStyle(
                              fontSize: 20,
                              fontWeight: FontWeight.w900,
                              color: Color(0xFF0F172A),
                            ),
                          ),
                          const SizedBox(width: 8),
                          Container(
                            padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
                            decoration: BoxDecoration(
                              color: plan.badgeBg,
                              borderRadius: BorderRadius.circular(12),
                              border: plan.badgeBorder != null
                                  ? Border.all(color: plan.badgeBorder!)
                                  : null,
                            ),
                            child: Text(
                              plan.badgeText,
                              style: TextStyle(
                                color: plan.badgeTextColor,
                                fontWeight: FontWeight.w800,
                                fontSize: 9.5,
                              ),
                            ),
                          ),
                        ],
                      ),
                      const SizedBox(height: 2),
                      Text(
                        plan.durationDescription,
                        style: const TextStyle(fontSize: 13, color: Color(0xFF64748B), fontWeight: FontWeight.w500),
                      ),
                    ],
                  ),
                ),
              ],
            ),
            const SizedBox(height: 16),
            Container(
              padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
              decoration: BoxDecoration(
                color: plan.isHighlighted ? const Color(0xFFFEF3C7) : const Color(0xFFF1F5F9),
                borderRadius: BorderRadius.circular(14),
              ),
              child: Row(
                children: [
                  Icon(
                    plan.isHighlighted ? Icons.stars_rounded : Icons.verified_rounded,
                    color: plan.isHighlighted ? const Color(0xFFD97706) : const Color(0xFF0284C7),
                    size: 20,
                  ),
                  const SizedBox(width: 10),
                  Expanded(
                    child: Text(
                      plan.savingsTag,
                      style: TextStyle(
                        fontSize: 12.5,
                        fontWeight: FontWeight.w700,
                        color: plan.isHighlighted ? const Color(0xFF78350F) : const Color(0xFF0F172A),
                      ),
                    ),
                  ),
                ],
              ),
            ),
            const SizedBox(height: 18),
            const Text(
              'Included Plan Benefits',
              style: TextStyle(fontSize: 14, fontWeight: FontWeight.w800, color: Color(0xFF0F172A)),
            ),
            const SizedBox(height: 10),
            for (final perk in plan.perks)
              Padding(
                padding: const EdgeInsets.only(bottom: 8),
                child: Row(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    const Icon(Icons.check_circle_rounded, color: Color(0xFF10B981), size: 18),
                    const SizedBox(width: 10),
                    Expanded(
                      child: Text(
                        perk,
                        style: const TextStyle(fontSize: 13, color: Color(0xFF334155), height: 1.35),
                      ),
                    ),
                  ],
                ),
              ),
            const SizedBox(height: 20),
            SizedBox(
              width: double.infinity,
              height: 48,
              child: FilledButton.icon(
                style: FilledButton.styleFrom(
                  backgroundColor: plan.isHighlighted ? const Color(0xFFD97706) : DM.blue,
                  shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16)),
                ),
                icon: const Icon(Icons.arrow_forward_rounded, size: 18),
                label: Text(
                  plan.id == 'free_trial' ? 'Start Free Trial' : 'Set Up ${plan.title} Plan',
                  style: const TextStyle(fontWeight: FontWeight.w800, fontSize: 15),
                ),
                onPressed: () {
                  Navigator.pop(ctx);
                  context.push('/subscriptions/products/new?plan=${Uri.encodeComponent(plan.title)}');
                },
              ),
            ),
            const SizedBox(height: 8),
            SizedBox(
              width: double.infinity,
              height: 44,
              child: OutlinedButton(
                style: OutlinedButton.styleFrom(
                  shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16)),
                  side: const BorderSide(color: Color(0xFFCBD5E1)),
                ),
                onPressed: () {
                  Navigator.pop(ctx);
                  context.go('/home');
                },
                child: const Text('Browse Grocery Catalog', style: TextStyle(fontWeight: FontWeight.w700)),
              ),
            ),
          ],
        ),
      ),
    );
  }

  Widget _buildShoppingPlansSection(BuildContext context) {
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        const Text(
          'Choose Your Shopping Plan',
          style: TextStyle(
            fontSize: 20,
            fontWeight: FontWeight.w900,
            color: Color(0xFF0F172A),
            letterSpacing: -0.3,
          ),
        ),
        const SizedBox(height: 4),
        const Text(
          'Explore flexible grocery subscription options.',
          style: TextStyle(
            fontSize: 13.5,
            color: Color(0xFF64748B),
            fontWeight: FontWeight.w400,
          ),
        ),
        const SizedBox(height: 16),
        // Row 1: Free Trial (INTRO TRIAL) & 3 Months (QUARTERLY)
        IntrinsicHeight(
          child: Row(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Expanded(
                child: _ShoppingPlanCard(
                  plan: _shoppingPlans[0],
                  onTap: () => _showPlanDetails(context, _shoppingPlans[0]),
                ),
              ),
              const SizedBox(width: 12),
              Expanded(
                child: _ShoppingPlanCard(
                  plan: _shoppingPlans[1],
                  onTap: () => _showPlanDetails(context, _shoppingPlans[1]),
                ),
              ),
            ],
          ),
        ),
        const SizedBox(height: 12),
        // Row 2: 6 Months (HALF-YEARLY) & 1 Year (ANNUAL PRIVILEGE)
        IntrinsicHeight(
          child: Row(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Expanded(
                child: _ShoppingPlanCard(
                  plan: _shoppingPlans[2],
                  onTap: () => _showPlanDetails(context, _shoppingPlans[2]),
                ),
              ),
              const SizedBox(width: 12),
              Expanded(
                child: _ShoppingPlanCard(
                  plan: _shoppingPlans[3],
                  onTap: () => _showPlanDetails(context, _shoppingPlans[3]),
                ),
              ),
            ],
          ),
        ),
      ],
    );
  }

  Widget _buildRecurringDeliveriesEmptyCard(BuildContext context) {
    return Container(
      padding: const EdgeInsets.all(20),
      decoration: BoxDecoration(
        color: const Color(0xFFF8FAFC),
        borderRadius: BorderRadius.circular(22),
        border: Border.all(color: const Color(0xFFE2E8F0)),
      ),
      child: Column(
        children: [
          Container(
            padding: const EdgeInsets.all(16),
            decoration: const BoxDecoration(color: DM.blueSoft, shape: BoxShape.circle),
            child: const Icon(Icons.autorenew_rounded, color: DM.blue, size: 36),
          ),
          const SizedBox(height: 14),
          const Text(
            'Recurring Deliveries',
            style: TextStyle(fontWeight: FontWeight.w800, fontSize: 19, color: Color(0xFF0F172A)),
          ),
          const SizedBox(height: 8),
          const Text(
            'Never run out of milk, bread, or household essentials. Schedule daily, weekly, or monthly deliveries with full pause and skip controls.',
            textAlign: TextAlign.center,
            style: TextStyle(color: DM.ink2, fontSize: 13, height: 1.4),
          ),
          const SizedBox(height: 18),
          FilledButton.icon(
            icon: const Icon(Icons.add_rounded),
            label: const Text('Set Up Delivery Plan'),
            onPressed: () => context.push('/subscriptions/products/new'),
          ),
        ],
      ),
    );
  }

  Widget _buildSubscriptionCard(BuildContext context, ProductSubSummary s) {
    return Card(
      elevation: 0,
      color: Colors.white,
      margin: const EdgeInsets.only(bottom: 12),
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(18),
        side: const BorderSide(color: DM.line),
      ),
      child: InkWell(
        borderRadius: BorderRadius.circular(18),
        onTap: () => context.push('/subscriptions/products/${s.id}'),
        child: Padding(
          padding: const EdgeInsets.all(16),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Row(
                mainAxisAlignment: MainAxisAlignment.spaceBetween,
                children: [
                  Row(
                    children: [
                      const Icon(Icons.repeat_rounded, color: DM.blue, size: 20),
                      const SizedBox(width: 6),
                      Text(
                        s.frequency.toUpperCase(),
                        style: const TextStyle(fontWeight: FontWeight.w900, color: DM.blue, letterSpacing: 0.5),
                      ),
                    ],
                  ),
                  StatusPill(
                    s.status.toUpperCase(),
                    tone: s.isActive ? Tone.ok : Tone.warn,
                  ),
                ],
              ),
              const SizedBox(height: 12),
              Row(
                children: [
                  const Icon(Icons.event_available_rounded, size: 16, color: DM.ink3),
                  const SizedBox(width: 6),
                  Text(
                    s.nextDeliveryDate != null
                        ? 'Next: ${shortDate(s.nextDeliveryDate!)}'
                        : 'Delivery paused',
                    style: const TextStyle(fontWeight: FontWeight.w700),
                  ),
                ],
              ),
              const SizedBox(height: 6),
              Row(
                mainAxisAlignment: MainAxisAlignment.spaceBetween,
                children: [
                  Text(
                    '${s.itemCount} items scheduled',
                    style: const TextStyle(color: DM.ink2, fontSize: 13),
                  ),
                  Text(
                    money(s.estimatedTotal, 'INR'),
                    style: const TextStyle(fontWeight: FontWeight.w900, fontSize: 16),
                  ),
                ],
              ),
              if (s.householdId != null) ...[
                const SizedBox(height: 8),
                const StatusPill('Household Plan', tone: Tone.info),
              ],
            ],
          ),
        ),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final subsAsync = ref.watch(productSubscriptionsProvider);

    return Scaffold(
      appBar: AppBar(
        title: const Text('Product Subscriptions'),
        actions: [
          IconButton(
            icon: const Icon(Icons.calendar_month_outlined),
            tooltip: 'Delivery Calendar',
            onPressed: () => context.push('/subscriptions/products/calendar'),
          ),
          IconButton(
            icon: const Icon(Icons.refresh_rounded),
            onPressed: _refresh,
          ),
        ],
      ),
      floatingActionButton: FloatingActionButton.extended(
        backgroundColor: DM.blue,
        icon: const Icon(Icons.add_rounded, color: Colors.white),
        label: const Text('New Plan', style: TextStyle(color: Colors.white)),
        onPressed: () => context.push('/subscriptions/products/new'),
      ),
      body: subsAsync.when(
        loading: () => const Center(child: CircularProgressIndicator()),
        error: (e, _) => StateMessage.error(e, _refresh),
        data: (subs) {
          return RefreshIndicator(
            onRefresh: () async => _refresh(),
            child: ListView(
              padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 14),
              children: [
                _buildShoppingPlansSection(context),
                const SizedBox(height: 24),
                if (subs.isEmpty)
                  _buildRecurringDeliveriesEmptyCard(context)
                else ...[
                  const SectionHeader('Active Subscriptions'),
                  const SizedBox(height: 8),
                  for (final s in subs)
                    _buildSubscriptionCard(context, s),
                ],
                const SizedBox(height: 80),
              ],
            ),
          );
        },
      ),
    );
  }
}

class _ShoppingPlanItem {
  const _ShoppingPlanItem({
    required this.id,
    required this.title,
    required this.subtitle,
    required this.badgeText,
    required this.badgeBg,
    required this.badgeTextColor,
    this.badgeBorder,
    required this.iconBg,
    required this.icon,
    this.iconCornerBadge,
    this.isHighlighted = false,
    required this.durationDescription,
    required this.savingsTag,
    required this.perks,
  });

  final String id;
  final String title;
  final String subtitle;
  final String badgeText;
  final Color badgeBg;
  final Color badgeTextColor;
  final Color? badgeBorder;
  final Color iconBg;
  final IconData icon;
  final Widget? iconCornerBadge;
  final bool isHighlighted;
  final String durationDescription;
  final String savingsTag;
  final List<String> perks;
}

final _shoppingPlans = [
  _ShoppingPlanItem(
    id: 'free_trial',
    title: 'Free Trial',
    subtitle: 'Explore eligible introductory benefits.',
    badgeText: 'INTRO TRIAL',
    badgeBg: const Color(0xFFE0F2FE),
    badgeTextColor: const Color(0xFF0284C7),
    badgeBorder: const Color(0xFFBAE6FD),
    iconBg: const Color(0xFF0284C7),
    icon: Icons.card_giftcard_rounded,
    iconCornerBadge: Container(
      width: 16,
      height: 16,
      decoration: const BoxDecoration(
        color: Color(0xFFF59E0B),
        shape: BoxShape.circle,
      ),
      child: const Center(
        child: Icon(Icons.auto_awesome, color: Colors.white, size: 9),
      ),
    ),
    isHighlighted: false,
    durationDescription: '14 Days Free Experience',
    savingsTag: 'Zero commitment • 100% free delivery',
    perks: [
      'Experience scheduled morning grocery deliveries',
      'Waived delivery fees on all eligible grocery orders',
      'Daily, weekly, or fortnightly scheduling options',
      'Full flexibility to pause, edit, or cancel anytime',
    ],
  ),
  _ShoppingPlanItem(
    id: 'quarterly',
    title: '3 Months',
    subtitle: 'Quarterly grocery plan.',
    badgeText: 'QUARTERLY',
    badgeBg: const Color(0xFFE0F2FE),
    badgeTextColor: const Color(0xFF0284C7),
    badgeBorder: const Color(0xFFBAE6FD),
    iconBg: const Color(0xFF0284C7),
    icon: Icons.calendar_month_rounded,
    isHighlighted: false,
    durationDescription: '3-Month Essential Grocery Plan',
    savingsTag: 'Save 15% on delivery fees + scheduled restocks',
    perks: [
      'Guaranteed early morning slot (7:00 AM - 9:00 AM)',
      'Free express deliveries on staples and fresh milk',
      'Smart substitutions with prior push notification',
      'Household sharing: manage with family members',
    ],
  ),
  _ShoppingPlanItem(
    id: 'half_yearly',
    title: '6 Months',
    subtitle: 'Half-year grocery plan.',
    badgeText: 'HALF-YEARLY',
    badgeBg: const Color(0xFFFEF3C7),
    badgeTextColor: const Color(0xFFB45309),
    badgeBorder: const Color(0xFFFDE68A),
    iconBg: const Color(0xFFD97706),
    icon: Icons.calendar_month_rounded,
    isHighlighted: false,
    durationDescription: '6-Month Value Grocery Plan',
    savingsTag: 'Save 25% + zero surge fees on peak slots',
    perks: [
      'Priority delivery routing for maximum freshness',
      'Zero delivery charge on scheduled recurring orders',
      'Exclusive subscriber deals across daily essentials',
      'Extended pause buffer up to 45 consecutive days',
    ],
  ),
  _ShoppingPlanItem(
    id: 'annual',
    title: '1 Year',
    subtitle: 'Annual grocery plan.',
    badgeText: '★ ANNUAL PRIVILEGE',
    badgeBg: const Color(0xFFFDE047),
    badgeTextColor: const Color(0xFF78350F),
    badgeBorder: null,
    iconBg: const Color(0xFFD97706),
    icon: Icons.workspace_premium_rounded,
    iconCornerBadge: Container(
      width: 16,
      height: 16,
      decoration: const BoxDecoration(
        color: Color(0xFF0284C7),
        shape: BoxShape.circle,
      ),
      child: const Center(
        child: Icon(Icons.star_rounded, color: Colors.white, size: 11),
      ),
    ),
    isHighlighted: true,
    durationDescription: 'Annual Privilege Membership & Groceries',
    savingsTag: 'VIP Privilege • Maximum savings & zero delivery charges',
    perks: [
      'VIP Priority: zero delivery fees on all scheduled orders',
      'Guaranteed inventory reservation during festive peaks',
      'Dedicated Customer Care VIP assistance channel',
      'Free seasonal sample baskets with every monthly renewal',
    ],
  ),
];

class _ShoppingPlanCard extends StatelessWidget {
  const _ShoppingPlanCard({
    required this.plan,
    required this.onTap,
  });

  final _ShoppingPlanItem plan;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    return Material(
      color: Colors.transparent,
      child: InkWell(
        onTap: onTap,
        borderRadius: BorderRadius.circular(22),
        child: Container(
          decoration: BoxDecoration(
            color: Colors.white,
            borderRadius: BorderRadius.circular(22),
            border: Border.all(
              color: plan.isHighlighted ? const Color(0xFFF59E0B) : const Color(0xFFE2E8F0),
              width: plan.isHighlighted ? 1.8 : 1.2,
            ),
            boxShadow: [
              BoxShadow(
                color: plan.isHighlighted
                    ? const Color(0xFFF59E0B).withValues(alpha: 0.12)
                    : Colors.black.withValues(alpha: 0.025),
                blurRadius: 12,
                offset: const Offset(0, 4),
              ),
            ],
          ),
          padding: const EdgeInsets.all(14),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              // Top Row: Icon Container & Badge
              Row(
                mainAxisAlignment: MainAxisAlignment.spaceBetween,
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  SizedBox(
                    width: 44,
                    height: 44,
                    child: Stack(
                      clipBehavior: Clip.none,
                      children: [
                        Container(
                          width: 44,
                          height: 44,
                          decoration: BoxDecoration(
                            color: plan.iconBg,
                            borderRadius: BorderRadius.circular(14),
                          ),
                          child: Center(
                            child: Icon(plan.icon, color: Colors.white, size: 22),
                          ),
                        ),
                        if (plan.iconCornerBadge != null)
                          Positioned(
                            top: -3,
                            right: -3,
                            child: plan.iconCornerBadge!,
                          ),
                      ],
                    ),
                  ),
                  const SizedBox(width: 6),
                  Flexible(
                    child: Container(
                      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3.5),
                      decoration: BoxDecoration(
                        color: plan.badgeBg,
                        borderRadius: BorderRadius.circular(14),
                        border: plan.badgeBorder != null
                            ? Border.all(color: plan.badgeBorder!, width: 1)
                            : null,
                      ),
                      child: FittedBox(
                        fit: BoxFit.scaleDown,
                        child: Text(
                          plan.badgeText,
                          style: TextStyle(
                            color: plan.badgeTextColor,
                            fontWeight: FontWeight.w800,
                            fontSize: 9.5,
                            letterSpacing: 0.2,
                          ),
                        ),
                      ),
                    ),
                  ),
                ],
              ),
              const SizedBox(height: 12),
              // Middle Row: Title + Arrow
              Row(
                children: [
                  Expanded(
                    child: Text(
                      plan.title,
                      style: const TextStyle(
                        fontSize: 16.5,
                        fontWeight: FontWeight.w800,
                        color: Color(0xFF0F172A),
                        letterSpacing: -0.2,
                      ),
                    ),
                  ),
                  const Icon(
                    Icons.arrow_forward_rounded,
                    size: 16,
                    color: Color(0xFF94A3B8),
                  ),
                ],
              ),
              const SizedBox(height: 4),
              // Bottom: Subtitle
              Text(
                plan.subtitle,
                maxLines: 2,
                overflow: TextOverflow.ellipsis,
                style: const TextStyle(
                  fontSize: 12,
                  color: Color(0xFF64748B),
                  height: 1.3,
                  fontWeight: FontWeight.w400,
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

/// Detailed view of a product subscription plan with pause, skip, and delivery history.
class SubscriptionDetailScreen extends ConsumerStatefulWidget {
  const SubscriptionDetailScreen({super.key, required this.subscriptionId});
  final int subscriptionId;

  @override
  ConsumerState<SubscriptionDetailScreen> createState() => _SubscriptionDetailScreenState();
}

class _SubscriptionDetailScreenState extends ConsumerState<SubscriptionDetailScreen> {
  bool _busy = false;

  void _refresh() {
    ref.invalidate(productSubscriptionDetailProvider(widget.subscriptionId));
    ref.invalidate(productSubscriptionsProvider);
  }

  Future<void> _pauseSubscription() async {
    final choice = await showModalBottomSheet<String>(
      context: context,
      showDragHandle: true,
      builder: (ctx) => SafeArea(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            ListTile(
              leading: const Icon(Icons.pause_circle_outline_rounded),
              title: const Text('Pause indefinitely'),
              subtitle: const Text('You can resume deliveries anytime manually'),
              onTap: () => Navigator.pop(ctx, 'indefinite'),
            ),
            ListTile(
              leading: const Icon(Icons.date_range_rounded),
              title: const Text('Pause until a specific date'),
              subtitle: const Text('Automatically resumes deliveries after this date'),
              onTap: () => Navigator.pop(ctx, 'date'),
            ),
          ],
        ),
      ),
    );

    if (choice == null) return;
    DateTime? resumeDate;

    if (choice == 'date') {
      if (!mounted) return;
      final now = DateTime.now();
      resumeDate = await showDatePicker(
        context: context,
        initialDate: now.add(const Duration(days: 7)),
        firstDate: now.add(const Duration(days: 1)),
        lastDate: now.add(const Duration(days: 90)),
      );
      if (resumeDate == null) return;
    }

    setState(() => _busy = true);
    try {
      await ref.read(productSubscriptionRepoProvider).pause(
            widget.subscriptionId,
            pausedUntil: resumeDate,
          );
      if (mounted) toast(context, 'Subscription paused');
      _refresh();
    } on ApiError catch (e) {
      if (mounted) toast(context, e.message);
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _resumeSubscription() async {
    setState(() => _busy = true);
    try {
      await ref.read(productSubscriptionRepoProvider).resume(widget.subscriptionId);
      if (mounted) toast(context, 'Subscription resumed!');
      _refresh();
    } on ApiError catch (e) {
      if (mounted) toast(context, e.message);
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _skipNextDelivery(DateTime nextDate) async {
    final reason = await askText(
      context,
      title: 'Skip Next Delivery',
      hint: 'Reason (e.g. Traveling / Have enough stock)',
      action: 'Confirm Skip',
    );
    if (reason == null) return;

    setState(() => _busy = true);
    try {
      await ref.read(productSubscriptionRepoProvider).skip(
            widget.subscriptionId,
            deliveryDate: nextDate,
            reason: reason.trim().isNotEmpty ? reason.trim() : null,
          );
      if (mounted) toast(context, 'Delivery skipped');
      _refresh();
    } on ApiError catch (e) {
      if (mounted) toast(context, e.message);
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _cancelSubscription() async {
    final ok = await _confirmSub(
      context,
      'Cancel subscription?',
      'Scheduled recurring deliveries will stop. No penalties or fees apply.',
      'Cancel Subscription',
    );
    if (!ok) return;

    setState(() => _busy = true);
    try {
      await ref.read(productSubscriptionRepoProvider).cancel(widget.subscriptionId);
      if (mounted) {
        toast(context, 'Subscription cancelled');
        context.pop();
      }
    } on ApiError catch (e) {
      if (mounted) toast(context, e.message);
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final subAsync = ref.watch(productSubscriptionDetailProvider(widget.subscriptionId));

    return Scaffold(
      appBar: AppBar(
        title: Text('Plan #${widget.subscriptionId}'),
        actions: [
          IconButton(icon: const Icon(Icons.refresh_rounded), onPressed: _refresh),
        ],
      ),
      body: subAsync.when(
        loading: () => const Center(child: CircularProgressIndicator()),
        error: (e, _) => StateMessage.error(e, _refresh),
        data: (s) {
          return RefreshIndicator(
            onRefresh: () async => _refresh(),
            child: ListView(
              padding: const EdgeInsets.all(16),
              children: [
                // Header status card
                Container(
                  padding: const EdgeInsets.all(20),
                  decoration: BoxDecoration(gradient: DM.heroGradient, borderRadius: BorderRadius.circular(22)),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Row(
                        mainAxisAlignment: MainAxisAlignment.spaceBetween,
                        children: [
                          Text(
                            '${s.frequency.toUpperCase()} PLAN',
                            style: const TextStyle(color: Colors.white, fontSize: 18, fontWeight: FontWeight.w900),
                          ),
                          StatusPill(s.status.toUpperCase(), tone: s.isActive ? Tone.ok : Tone.warn),
                        ],
                      ),
                      const SizedBox(height: 8),
                      Text(
                        'Delivery Window: ${s.preferredTimeWindow}',
                        style: const TextStyle(color: Colors.white, fontSize: 13),
                      ),
                      Text(
                        'Store: ${s.locationName}',
                        style: const TextStyle(color: Colors.white70, fontSize: 13),
                      ),
                      const SizedBox(height: 12),
                      Row(
                        mainAxisAlignment: MainAxisAlignment.spaceBetween,
                        children: [
                          const Text('Next Scheduled Delivery:', style: TextStyle(color: Colors.white, fontSize: 13)),
                          Text(
                            s.nextDeliveryDate != null ? shortDate(s.nextDeliveryDate!) : 'Paused',
                            style: const TextStyle(color: Colors.white, fontWeight: FontWeight.w800),
                          ),
                        ],
                      ),
                      if (s.pausedUntil != null)
                        Padding(
                          padding: const EdgeInsets.only(top: 4),
                          child: Text(
                            'Paused until: ${shortDate(s.pausedUntil!)}',
                            style: const TextStyle(color: Colors.white70, fontSize: 12),
                          ),
                        ),
                    ],
                  ),
                ),
                const SizedBox(height: 16),

                // Controls: Pause / Resume / Skip
                Row(
                  children: [
                    if (s.isActive) ...[
                      Expanded(
                        child: OutlinedButton.icon(
                          icon: const Icon(Icons.pause_circle_outline_rounded),
                          label: const Text('Pause Plan'),
                          onPressed: _busy ? null : _pauseSubscription,
                        ),
                      ),
                      const SizedBox(width: 8),
                      if (s.nextDeliveryDate != null)
                        Expanded(
                          child: OutlinedButton.icon(
                            icon: const Icon(Icons.skip_next_rounded),
                            label: const Text('Skip Next'),
                            onPressed: _busy ? null : () => _skipNextDelivery(s.nextDeliveryDate!),
                          ),
                        ),
                    ] else if (s.isPaused) ...[
                      Expanded(
                        child: FilledButton.icon(
                          icon: const Icon(Icons.play_arrow_rounded),
                          label: const Text('Resume Plan'),
                          onPressed: _busy ? null : _resumeSubscription,
                        ),
                      ),
                    ],
                  ],
                ),
                const SizedBox(height: 16),

                // Subscribed Items
                Panel(
                  title: 'Subscribed Items (${s.items.length})',
                  child: Column(
                    children: [
                      for (final item in s.items)
                        Padding(
                          padding: const EdgeInsets.symmetric(vertical: 6),
                          child: Row(
                            mainAxisAlignment: MainAxisAlignment.spaceBetween,
                            children: [
                              Expanded(
                                child: Column(
                                  crossAxisAlignment: CrossAxisAlignment.start,
                                  children: [
                                    Text(item.productName, style: const TextStyle(fontWeight: FontWeight.w700)),
                                    Text('Qty: ${item.quantity} · ${money(item.estimatedUnitPrice, 'INR')} each',
                                        style: const TextStyle(color: DM.ink3, fontSize: 12)),
                                  ],
                                ),
                              ),
                              Text(money(item.estimatedLineTotal, 'INR'), style: const TextStyle(fontWeight: FontWeight.w800)),
                            ],
                          ),
                        ),
                      const Divider(height: 20),
                      AmountRow('Estimated Items Total', money(s.estimatedSubtotal, 'INR')),
                      AmountRow('Estimated Delivery Fee', money(s.estimatedDeliveryFee, 'INR')),
                      AmountRow('Estimated Grand Total', money(s.estimatedGrandTotal, 'INR'), strong: true),
                      const SizedBox(height: 6),
                      const Text(
                        'Prices reflect current store catalog. In accordance with policy, future deliveries are charged at server-authoritative live prices at generation time.',
                        style: TextStyle(color: DM.ink3, fontSize: 11),
                      ),
                    ],
                  ),
                ),

                // Upcoming Deliveries Schedule
                Panel(
                  title: 'Upcoming Deliveries',
                  child: s.upcomingDeliveries.isEmpty
                      ? const Text('No upcoming deliveries scheduled.', style: TextStyle(color: DM.ink3))
                      : Column(
                          children: [
                            for (final d in s.upcomingDeliveries)
                              ListTile(
                                contentPadding: EdgeInsets.zero,
                                leading: Icon(
                                  d.isSkipped
                                      ? Icons.block_rounded
                                      : d.isCompleted
                                          ? Icons.check_circle_rounded
                                          : Icons.schedule_rounded,
                                  color: d.isSkipped
                                      ? DM.ink3
                                      : d.isCompleted
                                          ? DM.ok
                                          : DM.blue,
                                ),
                                title: Text(shortDate(d.scheduledDate), style: const TextStyle(fontWeight: FontWeight.w700)),
                                subtitle: Text(
                                  d.isSkipped
                                      ? 'Skipped: ${d.skipReason ?? "Customer skipped"}'
                                      : d.isCompleted
                                          ? 'Order Placed (${d.orderReference ?? "#${d.orderId}"})'
                                          : 'Scheduled',
                                ),
                                trailing: (s.isActive && d.isPending && !d.isSkipped)
                                    ? TextButton(
                                        onPressed: _busy ? null : () => _skipNextDelivery(d.scheduledDate),
                                        child: const Text('Skip'),
                                      )
                                    : null,
                              ),
                          ],
                        ),
                ),

                // Preferences Panel
                Panel(
                  title: 'Plan Preferences',
                  child: Column(
                    children: [
                      AmountRow('Substitutions', s.allowSubstitutions ? 'Allowed on approval' : 'Do not substitute'),
                      AmountRow('Payment Method', s.paymentMethod == 'cash_on_delivery' ? 'Cash on Delivery' : 'Mandate Authorization'),
                      if (s.householdName != null) AmountRow('Household', s.householdName!),
                    ],
                  ),
                ),

                // Danger zone: Cancel
                if (s.isActive || s.isPaused) ...[
                  const SizedBox(height: 12),
                  OutlinedButton.icon(
                    icon: const Icon(Icons.cancel_outlined, color: DM.crit),
                    label: const Text('Cancel Subscription', style: TextStyle(color: DM.crit)),
                    onPressed: _busy ? null : _cancelSubscription,
                  ),
                  const SizedBox(height: 24),
                ],
              ],
            ),
          );
        },
      ),
    );
  }
}

/// New Product Subscription setup form.
class SubscriptionSetupScreen extends ConsumerStatefulWidget {
  const SubscriptionSetupScreen({super.key, this.initialPlan});

  final String? initialPlan;

  @override
  ConsumerState<SubscriptionSetupScreen> createState() => _SubscriptionSetupScreenState();
}

class _SubscriptionSetupScreenState extends ConsumerState<SubscriptionSetupScreen> {
  String _frequency = 'weekly';
  String _window = '07:00-09:00';
  bool _allowSubs = true;
  bool _busy = false;

  @override
  void initState() {
    super.initState();
    if (widget.initialPlan != null) {
      final p = widget.initialPlan!.toLowerCase();
      if (p.contains('trial') || p.contains('free')) {
        _frequency = 'daily';
      } else if (p.contains('3') || p.contains('quarterly')) {
        _frequency = 'weekly';
      } else if (p.contains('6') || p.contains('half')) {
        _frequency = 'weekly';
      } else if (p.contains('year') || p.contains('annual')) {
        _frequency = 'monthly';
      }
    }
  }

  Future<void> _submit() async {
    final cart = ref.read(cartProvider).valueOrNull;
    final storeId = ref.read(storeProvider);
    final addresses = ref.read(addressesProvider).valueOrNull ?? [];
    final hh = ref.read(currentHouseholdProvider).valueOrNull;

    if (cart == null || cart.items.isEmpty) {
      toast(context, 'Please add items to your cart first to subscribe.');
      return;
    }
    if (storeId == null) {
      toast(context, 'Please choose a store first.');
      return;
    }

    final items = [
      for (final i in cart.items)
        {'sku_id': i.skuId, 'quantity': i.quantity}
    ];

    setState(() => _busy = true);
    try {
      final sub = await ref.read(productSubscriptionRepoProvider).create(
            locationId: storeId,
            householdId: hh?.id,
            deliveryAddressId: addresses.isNotEmpty ? addresses.first.id : null,
            frequency: _frequency,
            preferredTimeWindow: _window,
            allowSubstitutions: _allowSubs,
            paymentMethod: 'cash_on_delivery',
            items: items,
          );
      ref.invalidate(productSubscriptionsProvider);
      if (mounted) {
        toast(context, 'Product subscription created!');
        context.go('/subscriptions/products/${sub.id}');
      }
    } on ApiError catch (e) {
      if (mounted) toast(context, e.message);
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final cart = ref.watch(cartProvider).valueOrNull;
    final hh = ref.watch(currentHouseholdProvider).valueOrNull;

    return Scaffold(
      appBar: AppBar(title: const Text('New Subscription Plan')),
      body: ListView(
        padding: const EdgeInsets.all(16),
        children: [
          if (widget.initialPlan != null)
            Container(
              margin: const EdgeInsets.only(bottom: 16),
              padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 12),
              decoration: BoxDecoration(
                color: DM.blueSoft,
                borderRadius: BorderRadius.circular(16),
                border: Border.all(color: DM.blue.withValues(alpha: 0.2)),
              ),
              child: Row(
                children: [
                  const Icon(Icons.workspace_premium_rounded, color: DM.blue, size: 24),
                  const SizedBox(width: 12),
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        const Text(
                          'Selected Shopping Plan',
                          style: TextStyle(fontSize: 11, fontWeight: FontWeight.w700, color: DM.blue),
                        ),
                        Text(
                          widget.initialPlan!,
                          style: const TextStyle(fontSize: 15, fontWeight: FontWeight.w800, color: DM.navy),
                        ),
                      ],
                    ),
                  ),
                ],
              ),
            ),
          Panel(
            title: 'Delivery Schedule',
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                const Text('How often would you like deliveries?', style: TextStyle(fontWeight: FontWeight.w600)),
                const SizedBox(height: 8),
                DropdownButtonFormField<String>(
                  initialValue: _frequency,
                  decoration: const InputDecoration(labelText: 'Frequency'),
                  items: const [
                    DropdownMenuItem(value: 'daily', child: Text('Daily (Every morning)')),
                    DropdownMenuItem(value: 'weekly', child: Text('Weekly (Recommended for staples)')),
                    DropdownMenuItem(value: 'fortnightly', child: Text('Fortnightly (Every 2 weeks)')),
                    DropdownMenuItem(value: 'monthly', child: Text('Monthly (Once a month)')),
                  ],
                  onChanged: (v) => setState(() => _frequency = v ?? 'weekly'),
                ),
                const SizedBox(height: 14),
                DropdownButtonFormField<String>(
                  initialValue: _window,
                  decoration: const InputDecoration(labelText: 'Preferred Time Window'),
                  items: const [
                    DropdownMenuItem(value: '07:00-09:00', child: Text('Early Morning (7:00 AM - 9:00 AM)')),
                    DropdownMenuItem(value: '10:00-12:00', child: Text('Mid Morning (10:00 AM - 12:00 PM)')),
                    DropdownMenuItem(value: '14:00-16:00', child: Text('Afternoon (2:00 PM - 4:00 PM)')),
                    DropdownMenuItem(value: '18:00-20:00', child: Text('Evening (6:00 PM - 8:00 PM)')),
                  ],
                  onChanged: (v) => setState(() => _window = v ?? '07:00-09:00'),
                ),
              ],
            ),
          ),
          Panel(
            title: 'Items from Cart',
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                if (cart == null || cart.items.isEmpty)
                  const Text('No items in cart. Add items to cart to subscribe.', style: TextStyle(color: DM.crit))
                else
                  for (final item in cart.items)
                    ListTile(
                      contentPadding: EdgeInsets.zero,
                      title: Text(item.productName ?? 'Item', style: const TextStyle(fontWeight: FontWeight.w700)),
                      subtitle: Text('Qty: ${item.quantity}'),
                      trailing: Text(money(item.lineTotal, 'INR'), style: const TextStyle(fontWeight: FontWeight.w800)),
                    ),
                const SizedBox(height: 8),
                CheckboxListTile(
                  contentPadding: EdgeInsets.zero,
                  value: _allowSubs,
                  title: const Text('Smart Substitutions', style: TextStyle(fontWeight: FontWeight.w700, fontSize: 14)),
                  subtitle: const Text('Replace out-of-stock items with comparable brands with prior notification',
                      style: TextStyle(fontSize: 12)),
                  onChanged: (v) => setState(() => _allowSubs = v ?? true),
                ),
              ],
            ),
          ),
          if (hh != null)
            Panel(
              title: 'Family Sharing',
              child: ListTile(
                contentPadding: EdgeInsets.zero,
                leading: const Icon(Icons.group_rounded, color: DM.blue),
                title: Text(hh.name, style: const TextStyle(fontWeight: FontWeight.w700)),
                subtitle: const Text('This subscription will be visible to your household members.'),
              ),
            ),
          Panel(
            title: 'Payment Policy',
            child: const Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  '• Deliveries are fulfilled as Cash on Delivery or via mandate authorized separately.',
                  style: TextStyle(fontSize: 13, color: DM.ink2),
                ),
                SizedBox(height: 4),
                Text(
                  '• DealsMart does NOT silently activate recurring Razorpay card deductions without separate mandate signoff.',
                  style: TextStyle(fontSize: 13, color: DM.ink2),
                ),
                SizedBox(height: 4),
                Text(
                  '• Prepaid DealsMart Plus membership benefits (free delivery) automatically apply to eligible scheduled deliveries.',
                  style: TextStyle(fontSize: 13, color: DM.ink2),
                ),
              ],
            ),
          ),
          const SizedBox(height: 12),
          FilledButton(
            onPressed: _busy || cart == null || cart.items.isEmpty ? null : _submit,
            child: const Text('Start Recurring Subscription'),
          ),
        ],
      ),
    );
  }
}

/// 30-day chronological upcoming delivery calendar.
class DeliveryCalendarScreen extends ConsumerWidget {
  const DeliveryCalendarScreen({super.key});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final calendarAsync = ref.watch(subscriptionCalendarProvider(30));

    return Scaffold(
      appBar: AppBar(
        title: const Text('Delivery Calendar'),
        actions: [
          IconButton(
            icon: const Icon(Icons.refresh_rounded),
            onPressed: () => ref.invalidate(subscriptionCalendarProvider(30)),
          ),
        ],
      ),
      body: calendarAsync.when(
        loading: () => const Center(child: CircularProgressIndicator()),
        error: (e, _) => StateMessage.error(e, () => ref.invalidate(subscriptionCalendarProvider(30))),
        data: (entries) {
          if (entries.isEmpty) {
            return const StateMessage(
              icon: Icons.calendar_today_outlined,
              title: 'No scheduled deliveries',
              message: 'Upcoming scheduled deliveries for your product subscriptions will appear here.',
            );
          }

          return ListView.builder(
            padding: const EdgeInsets.all(16),
            itemCount: entries.length,
            itemBuilder: (ctx, i) {
              final e = entries[i];
              return Panel(
                child: Row(
                  children: [
                    Container(
                      padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
                      decoration: BoxDecoration(color: DM.blueSoft, borderRadius: BorderRadius.circular(12)),
                      child: Column(
                        children: [
                          Text('${e.date.day}', style: const TextStyle(fontWeight: FontWeight.w900, fontSize: 20, color: DM.blue)),
                          Text(shortDate(e.date).split(' ')[1].toUpperCase(),
                              style: const TextStyle(fontWeight: FontWeight.w700, fontSize: 12, color: DM.blue)),
                        ],
                      ),
                    ),
                    const SizedBox(width: 14),
                    Expanded(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text('Plan #${e.subscriptionId} · ${e.frequency.toUpperCase()}',
                              style: const TextStyle(fontWeight: FontWeight.w800, fontSize: 14)),
                          Text('${e.preferredTimeWindow} · ${e.itemCount} items',
                              style: const TextStyle(color: DM.ink3, fontSize: 12)),
                          Text(money(e.estimatedTotal, 'INR'),
                              style: const TextStyle(fontWeight: FontWeight.w700, color: DM.navy, fontSize: 13)),
                        ],
                      ),
                    ),
                    StatusPill(
                      e.status.toUpperCase(),
                      tone: e.status == 'active' ? Tone.ok : Tone.warn,
                    ),
                  ],
                ),
              );
            },
          );
        },
      ),
    );
  }
}

Future<bool> _confirmSub(BuildContext context, String title, String message, String action) async =>
    await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: Text(title, style: const TextStyle(fontWeight: FontWeight.w800)),
        content: Text(message),
        actions: [
          TextButton(onPressed: () => Navigator.pop(ctx, false), child: const Text('Cancel')),
          FilledButton(
            style: FilledButton.styleFrom(backgroundColor: DM.crit),
            onPressed: () => Navigator.pop(ctx, true),
            child: Text(action),
          ),
        ],
      ),
    ) ??
    false;
