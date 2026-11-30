import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';

import '../../core/api.dart';
import '../../core/commerce_models.dart';
import '../../core/idempotency.dart';
import '../../core/providers.dart';
import '../../core/theme.dart';
import '../../core/ui.dart';
import '../../core/widgets.dart';

const ticketCategories = {'order': 'An order', 'payment': 'A payment', 'delivery': 'Delivery', 'return_refund': 'Return or refund',
  'membership': 'Membership', 'account': 'My account', 'product': 'A product', 'other': 'Something else'};

String ticketStatusLabel(String s) => switch (s) {
      'open' => 'Open',
      'in_progress' => 'In progress',
      'awaiting_customer' => 'Waiting for you',
      'resolved' => 'Resolved',
      'closed' => 'Closed',
      _ => humanize(s),
    };

Tone ticketTone(String s) => switch (s) {
      'awaiting_customer' => Tone.warn,
      'resolved' || 'closed' => Tone.ok,
      _ => Tone.info,
    };

final ticketsProvider = FutureProvider.autoDispose<List<SupportTicket>>((ref) => ref.watch(supportRepoProvider).tickets());
final ticketProvider = FutureProvider.autoDispose.family<SupportTicket, int>((ref, id) => ref.watch(supportRepoProvider).ticket(id));

class SupportListScreen extends ConsumerWidget {
  const SupportListScreen({super.key});
  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final v = ref.watch(ticketsProvider);
    return Scaffold(
      appBar: AppBar(title: const Text('Support requests')),
      floatingActionButton: FloatingActionButton.extended(onPressed: () => context.push('/support/new'), backgroundColor: DM.amber,
          foregroundColor: DM.navy, icon: const Icon(Icons.add_comment_rounded), label: const Text('New request')),
      body: RefreshIndicator(
        onRefresh: () async => ref.invalidate(ticketsProvider),
        child: v.when(
          loading: () => const Center(child: CircularProgressIndicator()),
          error: (e, _) => ListView(children: [SizedBox(height: 420, child: StateMessage.error(e, () => ref.invalidate(ticketsProvider)))]),
          data: (rows) => rows.isEmpty
              ? ListView(children: const [SizedBox(height: 440, child: StateMessage(icon: Icons.support_agent_rounded, title: 'No support requests',
                  message: 'Ask DealsMart support anything about your orders, payments or account.'))])
              : ListView(padding: const EdgeInsets.fromLTRB(16, 16, 16, 96), children: [
                  for (final t in rows)
                    Padding(padding: const EdgeInsets.only(bottom: 12), child: Material(
                      color: Colors.white, borderRadius: BorderRadius.circular(DM.radius),
                      child: ListTile(
                        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(DM.radius)),
                        contentPadding: const EdgeInsets.symmetric(horizontal: 16, vertical: 8),
                        onTap: () => context.push('/support/${t.id}'),
                        title: Text(t.subject, maxLines: 1, overflow: TextOverflow.ellipsis, style: const TextStyle(fontWeight: FontWeight.w800)),
                        subtitle: Text('${t.reference} · ${ticketCategories[t.category] ?? humanize(t.category)}\nUpdated ${dateTime(t.updatedAt)}'),
                        isThreeLine: true,
                        trailing: StatusPill(ticketStatusLabel(t.status), tone: ticketTone(t.status)),
                      ),
                    )),
                ]),
        ),
      ),
    );
  }
}

class NewTicketScreen extends ConsumerStatefulWidget {
  const NewTicketScreen({super.key, this.orderId, this.orderReference});
  final int? orderId;
  final String? orderReference;
  @override
  ConsumerState<NewTicketScreen> createState() => _NewTicketScreenState();
}

class _NewTicketScreenState extends ConsumerState<NewTicketScreen> {
  late String category = widget.orderId != null ? 'order' : 'other';
  final _subject = TextEditingController();
  final _message = TextEditingController();
  final _key = newIdempotencyKey('ticket');      // one request per visit, however often "Send" is tapped
  bool busy = false;

  @override
  void dispose() {
    _subject.dispose();
    _message.dispose();
    super.dispose();
  }

  Future<void> _send() async {
    setState(() => busy = true);
    try {
      final t = await ref.read(supportRepoProvider).create(category: category, subject: _subject.text, message: _message.text,
          orderId: widget.orderId, idempotencyKey: _key);
      ref.invalidate(ticketsProvider);
      if (mounted) context.pushReplacement('/support/${t.id}');
    } on ApiError catch (e) {
      if (mounted) toast(context, e.message);
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final ok = _subject.text.trim().length >= 3 && _message.text.trim().length >= 3;
    return Scaffold(
      appBar: AppBar(title: const Text('Contact support')),
      body: ListView(padding: const EdgeInsets.all(16), children: [
        if (widget.orderReference != null)
          Panel(child: Row(children: [
            const Icon(Icons.receipt_long_rounded, color: DM.blue), const SizedBox(width: 10),
            Expanded(child: Text('About order ${widget.orderReference}', style: const TextStyle(fontWeight: FontWeight.w700))),
          ])),
        Panel(title: 'What is it about?', child: Wrap(spacing: 8, runSpacing: 8, children: [
          for (final e in ticketCategories.entries)
            ChoiceChip(label: Text(e.value), selected: category == e.key, onSelected: (_) => setState(() => category = e.key)),
        ])),
        Panel(child: Column(children: [
          TextField(controller: _subject, maxLength: 200, onChanged: (_) => setState(() {}), decoration: const InputDecoration(labelText: 'Subject')),
          const SizedBox(height: 6),
          TextField(controller: _message, maxLength: 5000, maxLines: 6, onChanged: (_) => setState(() {}),
              decoration: const InputDecoration(labelText: 'Message', alignLabelWithHint: true)),
        ])),
        const Text('A DealsMart team member replies here; you also get a notification.', style: TextStyle(color: DM.ink3, fontSize: 12)),
        const SizedBox(height: 14),
        FilledButton(key: const Key('send-ticket'), onPressed: ok && !busy ? _send : null,
            child: busy ? const SizedBox(width: 22, height: 22, child: CircularProgressIndicator(strokeWidth: 2.5, color: Colors.white))
                : const Text('Send')),
      ]),
    );
  }
}

class TicketScreen extends ConsumerStatefulWidget {
  const TicketScreen({super.key, required this.ticketId});
  final int ticketId;
  @override
  ConsumerState<TicketScreen> createState() => _TicketScreenState();
}

class _TicketScreenState extends ConsumerState<TicketScreen> {
  final _reply = TextEditingController();
  bool busy = false;

  @override
  void dispose() {
    _reply.dispose();
    super.dispose();
  }

  Future<void> _act(Future<SupportTicket> Function() call) async {
    setState(() => busy = true);
    try {
      await call();
      _reply.clear();
      ref.invalidate(ticketProvider(widget.ticketId));
      ref.invalidate(ticketsProvider);
    } on ApiError catch (e) {
      if (mounted) toast(context, e.message);
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final v = ref.watch(ticketProvider(widget.ticketId));
    final repo = ref.read(supportRepoProvider);
    return Scaffold(
      appBar: AppBar(title: Text(v.valueOrNull?.reference ?? 'Support'), actions: [
        if (v.valueOrNull != null && !v.valueOrNull!.closed)
          TextButton(onPressed: busy ? null : () => _act(() => repo.close(widget.ticketId)), child: const Text('Close')),
      ]),
      body: v.when(
        loading: () => const Center(child: CircularProgressIndicator()),
        error: (e, _) => StateMessage.error(e, () => ref.invalidate(ticketProvider(widget.ticketId))),
        data: (t) => Column(children: [
          Expanded(child: RefreshIndicator(
            onRefresh: () async => ref.invalidate(ticketProvider(widget.ticketId)),
            child: ListView(padding: const EdgeInsets.all(16), children: [
              Panel(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Row(children: [
                  Expanded(child: Text(t.subject, style: const TextStyle(fontWeight: FontWeight.w900, fontSize: 17))),
                  StatusPill(ticketStatusLabel(t.status), tone: ticketTone(t.status)),
                ]),
                const SizedBox(height: 4),
                Text('${ticketCategories[t.category] ?? humanize(t.category)} · opened ${dateTime(t.createdAt)}', style: const TextStyle(color: DM.ink3, fontSize: 12)),
                if (t.orderId != null)
                  InkWell(onTap: () => context.push('/orders/${t.orderId}'),
                      child: Text('Order ${t.orderReference}', style: const TextStyle(color: DM.blue, fontWeight: FontWeight.w700))),
              ])),
              for (final m in t.messages)
                Align(
                  alignment: m.mine ? Alignment.centerRight : Alignment.centerLeft,
                  child: Container(
                    constraints: BoxConstraints(maxWidth: MediaQuery.sizeOf(context).width * 0.8),
                    margin: const EdgeInsets.only(bottom: 10),
                    padding: const EdgeInsets.all(12),
                    decoration: BoxDecoration(
                      color: m.mine ? DM.blue : Colors.white,
                      borderRadius: BorderRadius.only(topLeft: const Radius.circular(16), topRight: const Radius.circular(16),
                          bottomLeft: Radius.circular(m.mine ? 16 : 4), bottomRight: Radius.circular(m.mine ? 4 : 16)),
                      border: m.mine ? null : Border.all(color: DM.line),
                    ),
                    child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                      Text(m.mine ? 'You' : m.authorName ?? 'DealsMart support',
                          style: TextStyle(fontSize: 11, fontWeight: FontWeight.w800, color: m.mine ? Colors.white70 : DM.amberInk)),
                      const SizedBox(height: 2),
                      Text(m.body, style: TextStyle(color: m.mine ? Colors.white : DM.navy, height: 1.35)),
                      const SizedBox(height: 4),
                      Text(dateTime(m.createdAt), style: TextStyle(fontSize: 10, color: m.mine ? Colors.white70 : DM.ink3)),
                    ]),
                  ),
                ),
            ]),
          )),
          if (!t.closed)
            SafeArea(top: false, child: Padding(
              padding: const EdgeInsets.fromLTRB(12, 6, 12, 10),
              child: Row(children: [
                Expanded(child: TextField(controller: _reply, minLines: 1, maxLines: 4, maxLength: 5000, onChanged: (_) => setState(() {}),
                    decoration: const InputDecoration(hintText: 'Write a reply', counterText: ''))),
                const SizedBox(width: 8),
                IconButton.filled(tooltip: 'Send reply', onPressed: busy || _reply.text.trim().isEmpty ? null
                    : () => _act(() => repo.reply(widget.ticketId, _reply.text)), icon: const Icon(Icons.send_rounded)),
              ]),
            ))
          else
            const SafeArea(top: false, child: Padding(padding: EdgeInsets.all(14),
                child: Text('This request is closed. Open a new one if you need more help.', style: TextStyle(color: DM.ink3)))),
        ]),
      ),
    );
  }
}
