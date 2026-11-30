import 'package:flutter/material.dart';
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
import '../orders/order_screens.dart' show askText;

final plansProvider = FutureProvider.autoDispose<List<Plan>>((ref) => ref.watch(membershipRepoProvider).plans());
final _historyProvider = FutureProvider.autoDispose<List<Subscription>>((ref) => ref.watch(membershipRepoProvider).history());
final _detailProvider = FutureProvider.autoDispose.family<SubscriptionDetail, int>((ref, id) => ref.watch(membershipRepoProvider).detail(id));

String subStatusLabel(String s) => switch (s) {
      'pending_payment' => 'Awaiting payment',
      'active' => 'Active',
      'past_due' => 'Renewal due',
      'expired' => 'Expired',
      'cancelled' => 'Cancelled',
      'suspended' => 'On hold',
      _ => humanize(s),
    };

IconData benefitIcon(String kind) => switch (kind) {
      'free_delivery' => Icons.local_shipping_rounded,
      'loyalty' => Icons.stars_rounded,
      'discount' => Icons.percent_rounded,
      'priority_support' => Icons.support_agent_rounded,
      _ => Icons.workspace_premium_rounded,
    };

String benefitDetail(Benefit b, String currency) =>
    b.kind == 'free_delivery' && b.minOrder != null ? 'On orders of ${money(b.minOrder, currency)} or more' : '';

class MembershipScreen extends ConsumerStatefulWidget {
  const MembershipScreen({super.key});
  @override
  ConsumerState<MembershipScreen> createState() => _MembershipScreenState();
}

class _MembershipScreenState extends ConsumerState<MembershipScreen> {
  bool busy = false;
  String? message;
  bool messageOk = false;

  void _refresh() {
    ref.invalidate(membershipProvider);
    ref.invalidate(plansProvider);
    ref.invalidate(_historyProvider);
  }

  /// Joins or renews; the server checks eligibility, creates the Razorpay order and activates only after verification.
  Future<void> _checkout(Future<(Subscription, PaymentStart)> Function(String key) start) async {
    if (busy) return;
    setState(() {
      busy = true;
      message = null;
    });
    try {
      final (sub, pay) = await start(newIdempotencyKey('membership'));
      final r = await payMembership(ref.read(membershipRepoProvider), ref.read(paymentRunnerProvider), sub, pay);
      if (!mounted) return;
      setState(() {
        messageOk = r.outcome == PayOutcome.paid;
        message = switch (r.outcome) {
          PayOutcome.paid => 'Payment confirmed. Your membership benefits are active.',
          PayOutcome.pending => r.message,
          PayOutcome.cancelled => 'Payment cancelled. You have not been charged.',
          PayOutcome.failed => r.message,
        };
      });
    } on ApiError catch (e) {
      if (mounted) setState(() => message = e.message);
    } finally {
      _refresh();
      if (mounted) setState(() => busy = false);
    }
  }

  Future<void> _cancel(Subscription s) async {
    final mode = s.isActive
        ? await showModalBottomSheet<String>(context: context, showDragHandle: true, builder: (ctx) => SafeArea(child: Column(mainAxisSize: MainAxisSize.min, children: [
            ListTile(leading: const Icon(Icons.event_busy_rounded), title: const Text('Cancel at the end of this term'),
                subtitle: Text(s.periodEnd == null ? 'Benefits continue until the term ends' : 'Benefits continue until ${shortDate(s.periodEnd!)}'),
                onTap: () => Navigator.pop(ctx, 'end_of_term')),
            ListTile(leading: const Icon(Icons.cancel_outlined, color: DM.crit), title: const Text('Request immediate cancellation'),
                subtitle: const Text('The store reviews the request and any refund under the plan\'s refund window'),
                onTap: () => Navigator.pop(ctx, 'request_immediate')),
          ])))
        : 'request_immediate';
    if (mode == null || !mounted) return;
    final reason = await askText(context, title: 'Cancel membership', hint: 'Tell us why (required)', action: 'Confirm');
    if (reason == null) return;
    try {
      await ref.read(membershipRepoProvider).cancel(s.id, mode: mode, reason: reason);
      if (mounted) toast(context, mode == 'end_of_term' ? 'Your membership ends with this term' : 'Cancellation requested');
    } on ApiError catch (e) {
      if (mounted) toast(context, e.message);
    }
    _refresh();
  }

  @override
  Widget build(BuildContext context) {
    final signedIn = ref.watch(sessionProvider).signedIn;
    final current = ref.watch(membershipProvider);
    final plans = ref.watch(plansProvider);
    final sub = current.valueOrNull?.subscription;
    return Scaffold(
      appBar: AppBar(title: const Text('DealsMart membership'), actions: [
        if (signedIn) IconButton(tooltip: 'Membership history', onPressed: () => context.push('/membership/history'), icon: const Icon(Icons.history_rounded)),
      ]),
      body: RefreshIndicator(
        onRefresh: () async => _refresh(),
        child: ListView(padding: const EdgeInsets.all(16), children: [
          if (message != null)
            Panel(child: Row(children: [
              Icon(messageOk ? Icons.verified_rounded : Icons.info_outline_rounded, color: messageOk ? DM.ok : DM.amberInk),
              const SizedBox(width: 10),
              Expanded(child: Text(message!, key: const Key('membership-message'), style: TextStyle(fontWeight: FontWeight.w700,
                  color: messageOk ? DM.ok : DM.navy))),
            ])),
          if (busy) const Padding(padding: EdgeInsets.only(bottom: 12), child: LinearProgressIndicator()),
          if (sub != null) _CurrentCard(sub: sub, active: current.valueOrNull!.activeBenefits, busy: busy,
              onResume: () => _checkout((k) => ref.read(membershipRepoProvider).resumePayment(sub.id, idempotencyKey: k)),
              onRenew: () => _checkout((k) => ref.read(membershipRepoProvider).renew(sub.id, idempotencyKey: k)),
              onCancel: () => _cancel(sub),
              onDetail: () => context.push('/membership/${sub.id}')),
          SectionHeaderPlain(sub == null ? 'Choose a plan' : 'Plans'),
          plans.when(
            loading: () => const Padding(padding: EdgeInsets.all(24), child: Center(child: CircularProgressIndicator())),
            error: (e, _) => InlineError(e, () => ref.invalidate(plansProvider)),
            data: (rows) {
              final open = rows.where((p) => p.purchasable).toList();
              if (open.isEmpty) {
                return const Panel(child: Text('No membership plans are on sale right now.', style: TextStyle(color: DM.ink2)));
              }
              return Column(children: [
                for (final p in open)
                  _PlanCard(plan: p, highlighted: sub?.planId == p.id, action: sub != null ? null : busy ? null : () {
                    if (!signedIn) {
                      context.push('/login?from=${Uri.encodeComponent('/membership')}');
                      return;
                    }
                    _checkout((k) => ref.read(membershipRepoProvider).subscribe(p.id, idempotencyKey: k));
                  }),
              ]);
            },
          ),
          const SizedBox(height: 8),
          const Text('Prices, tax and benefits are set by DealsMart and confirmed before you pay. Benefits apply automatically at checkout.',
              style: TextStyle(color: DM.ink3, fontSize: 12)),
          const SizedBox(height: 24),
        ]),
      ),
    );
  }
}

class SectionHeaderPlain extends StatelessWidget {
  const SectionHeaderPlain(this.title, {super.key});
  final String title;
  @override
  Widget build(BuildContext context) =>
      Padding(padding: const EdgeInsets.fromLTRB(4, 8, 4, 10), child: Text(title, style: Theme.of(context).textTheme.titleLarge));
}

class _CurrentCard extends StatelessWidget {
  const _CurrentCard({required this.sub, required this.active, required this.busy, required this.onRenew, required this.onCancel, required this.onDetail,
      required this.onResume});
  final Subscription sub;
  final List<Benefit> active;
  final bool busy;
  final VoidCallback onRenew;
  final VoidCallback onCancel;
  final VoidCallback onDetail;
  final VoidCallback onResume;
  @override
  Widget build(BuildContext context) {
    final canRenew = sub.renewalOpen && !sub.cancellationRequested;
    return Container(
      margin: const EdgeInsets.only(bottom: 16),
      padding: const EdgeInsets.all(20),
      decoration: BoxDecoration(
        gradient: sub.isActive ? const LinearGradient(colors: [DM.navy, DM.blue], begin: Alignment.topLeft, end: Alignment.bottomRight) : null,
        color: sub.isActive ? null : Colors.white,
        borderRadius: BorderRadius.circular(24),
        border: sub.isActive ? null : Border.all(color: DM.line),
      ),
      child: DefaultTextStyle.merge(
        style: TextStyle(color: sub.isActive ? Colors.white : DM.navy),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Row(children: [
            Icon(Icons.workspace_premium_rounded, color: sub.isActive ? DM.amber : DM.blue, size: 30),
            const SizedBox(width: 10),
            Expanded(child: Text(sub.planName, style: const TextStyle(fontWeight: FontWeight.w900, fontSize: 20))),
            StatusPill(subStatusLabel(sub.status), tone: genericTone(sub.status)),
          ]),
          const SizedBox(height: 10),
          if (sub.periodEnd != null)
            Text(sub.cancelAtPeriodEnd ? 'Ends on ${shortDate(sub.periodEnd!)}' : 'Current term ends ${shortDate(sub.periodEnd!)}',
                style: const TextStyle(fontWeight: FontWeight.w700)),
          if (sub.awaitingPayment)
            const Text('Payment not completed yet. If you already paid, we check with the bank before asking again: you are never charged twice.'),
          if (sub.cancellationRequested) const Text('Cancellation requested; the store will confirm.'),
          if (active.isNotEmpty) ...[
            const SizedBox(height: 14),
            const Text('Active benefits', style: TextStyle(fontWeight: FontWeight.w800)),
            const SizedBox(height: 6),
            for (final b in active)
              Padding(padding: const EdgeInsets.symmetric(vertical: 3), child: Row(children: [
                Icon(benefitIcon(b.kind), size: 20, color: sub.isActive ? DM.amber : DM.blue), const SizedBox(width: 8),
                Expanded(child: Text([b.title, benefitDetail(b, sub.currency)].where((e) => e.isNotEmpty).join(' · '))),
              ])),
          ],
          const SizedBox(height: 16),
          Wrap(spacing: 10, runSpacing: 10, children: [
            if (sub.awaitingPayment)
              FilledButton.icon(style: FilledButton.styleFrom(minimumSize: const Size(0, 44)), key: const Key('resume-payment'),
                  onPressed: busy ? null : onResume, icon: const Icon(Icons.lock_rounded), label: const Text('Complete payment')),
            if (canRenew)
              FilledButton.icon(style: FilledButton.styleFrom(backgroundColor: DM.amber, foregroundColor: DM.navy, minimumSize: const Size(0, 44)),
                  key: const Key('renew'), onPressed: busy ? null : onRenew, icon: const Icon(Icons.autorenew_rounded),
                  label: Text(sub.renewalDue || sub.status == 'past_due' ? 'Renew now' : 'Renew early')),
            OutlinedButton(style: OutlinedButton.styleFrom(minimumSize: const Size(0, 44), foregroundColor: sub.isActive ? Colors.white : DM.blue,
                side: BorderSide(color: sub.isActive ? Colors.white54 : DM.line)), onPressed: onDetail, child: const Text('Details')),
            if (!sub.cancelAtPeriodEnd && !sub.cancellationRequested)
              TextButton(style: TextButton.styleFrom(foregroundColor: sub.isActive ? Colors.white70 : DM.crit), onPressed: busy ? null : onCancel,
                  child: const Text('Cancel membership')),
          ]),
        ]),
      ),
    );
  }
}

class _PlanCard extends StatelessWidget {
  const _PlanCard({required this.plan, required this.highlighted, required this.action});
  final Plan plan;
  final bool highlighted;
  final VoidCallback? action;
  @override
  Widget build(BuildContext context) => Container(
        margin: const EdgeInsets.only(bottom: 12),
        padding: const EdgeInsets.all(18),
        decoration: BoxDecoration(color: Colors.white, borderRadius: BorderRadius.circular(22),
            border: Border.all(color: highlighted ? DM.amber : DM.line, width: highlighted ? 2 : 1),
            boxShadow: [BoxShadow(color: DM.blue.withValues(alpha: 0.05), blurRadius: 20, offset: const Offset(0, 8))]),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Text(plan.name, style: const TextStyle(fontWeight: FontWeight.w900, fontSize: 18)),
              Text('${plan.durationMonths} month${plan.durationMonths == 1 ? '' : 's'}', style: const TextStyle(color: DM.ink3)),
            ])),
            Column(crossAxisAlignment: CrossAxisAlignment.end, children: [
              Text(money(plan.price, plan.currency), style: const TextStyle(fontWeight: FontWeight.w900, fontSize: 22, color: DM.blue)),
              Text(plan.pricesIncludeTax ? 'incl. ${num.parse(plan.taxRatePct).toStringAsFixed(0)}% tax' : '+ ${num.parse(plan.taxRatePct).toStringAsFixed(0)}% tax',
                  style: const TextStyle(color: DM.ink3, fontSize: 12)),
            ]),
          ]),
          if (plan.description != null) Padding(padding: const EdgeInsets.only(top: 8), child: Text(plan.description!, style: const TextStyle(color: DM.ink2))),
          const SizedBox(height: 10),
          for (final b in plan.benefits)
            Padding(padding: const EdgeInsets.symmetric(vertical: 3), child: Row(children: [
              Icon(benefitIcon(b.kind), color: DM.amberInk, size: 20), const SizedBox(width: 8),
              Expanded(child: Text([b.title, benefitDetail(b, plan.currency)].where((e) => e.isNotEmpty).join(' · '))),
            ])),
          if (plan.refundWindowDays > 0)
            Padding(padding: const EdgeInsets.only(top: 6), child: Text('Cancel within ${plan.refundWindowDays} days for a refund review',
                style: const TextStyle(color: DM.ink3, fontSize: 12))),
          if (action != null) ...[
            const SizedBox(height: 14),
            FilledButton(key: Key('join-${plan.id}'), onPressed: action, child: Text('Join for ${money(plan.price, plan.currency)}')),
          ],
        ]),
      );
}

class MembershipHistoryScreen extends ConsumerWidget {
  const MembershipHistoryScreen({super.key});
  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final v = ref.watch(_historyProvider);
    return Scaffold(
      appBar: AppBar(title: const Text('Membership history')),
      body: v.when(
        loading: () => const Center(child: CircularProgressIndicator()),
        error: (e, _) => StateMessage.error(e, () => ref.invalidate(_historyProvider)),
        data: (rows) => rows.isEmpty
            ? const StateMessage(icon: Icons.workspace_premium_outlined, title: 'No memberships yet')
            : ListView(padding: const EdgeInsets.all(16), children: [
                for (final s in rows)
                  Panel(child: ListTile(contentPadding: EdgeInsets.zero, onTap: () => context.push('/membership/${s.id}'),
                      title: Text(s.planName, style: const TextStyle(fontWeight: FontWeight.w800)),
                      subtitle: Text('Started ${s.startedAt == null ? '—' : shortDate(s.startedAt!)} · ${minorMoney(s.priceMinor, s.currency)}'),
                      trailing: StatusPill(subStatusLabel(s.status), tone: genericTone(s.status)))),
              ]),
      ),
    );
  }
}

class MembershipDetailScreen extends ConsumerWidget {
  const MembershipDetailScreen({super.key, required this.subscriptionId});
  final int subscriptionId;
  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final v = ref.watch(_detailProvider(subscriptionId));
    return Scaffold(
      appBar: AppBar(title: const Text('Membership details')),
      body: v.when(
        loading: () => const Center(child: CircularProgressIndicator()),
        error: (e, _) => StateMessage.error(e, () => ref.invalidate(_detailProvider(subscriptionId))),
        data: (d) {
          final s = d.subscription;
          return ListView(padding: const EdgeInsets.all(16), children: [
            Panel(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Row(children: [
                Expanded(child: Text(s.planName, style: const TextStyle(fontWeight: FontWeight.w900, fontSize: 18))),
                StatusPill(subStatusLabel(s.status), tone: genericTone(s.status)),
              ]),
              const SizedBox(height: 8),
              if (s.periodStart != null && s.periodEnd != null) Text('Term ${shortDate(s.periodStart!)} – ${shortDate(s.periodEnd!)}'),
              if (d.refundEligibility.isNotEmpty) Text('Refund: ${humanize(d.refundEligibility)}', style: const TextStyle(color: DM.ink3, fontSize: 12)),
            ])),
            Panel(title: 'Payments', child: d.payments.isEmpty
                ? const Text('No payments yet', style: TextStyle(color: DM.ink3))
                : Column(children: [
                    for (final p in d.payments)
                      ListTile(contentPadding: EdgeInsets.zero, title: Text(minorMoney(p.amountMinor, p.currency), style: const TextStyle(fontWeight: FontWeight.w800)),
                          subtitle: Text('${humanize(p.kind)} · ${shortDate(p.createdAt)}${p.failureReason != null ? '\n${p.failureReason}' : ''}'),
                          trailing: StatusPill(humanize(p.status), tone: genericTone(p.status))),
                  ])),
            if (d.refunds.isNotEmpty)
              Panel(title: 'Refunds', child: Column(children: [
                for (final r in d.refunds)
                  AmountRow('${shortDate(r.createdAt)} · ${humanize(r.status)}', minorMoney(r.amountMinor, r.currency)),
              ])),
            Panel(title: 'History', child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              for (final e in d.events.reversed)
                Padding(padding: const EdgeInsets.symmetric(vertical: 4), child: Row(children: [
                  const Icon(Icons.circle, size: 8, color: DM.sky), const SizedBox(width: 10),
                  Expanded(child: Text(humanize(e.event))),
                  Text(shortDate(e.createdAt), style: const TextStyle(color: DM.ink3, fontSize: 12)),
                ])),
            ])),
          ]);
        },
      ),
    );
  }
}
