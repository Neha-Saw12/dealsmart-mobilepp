import 'dart:convert';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:image_picker/image_picker.dart';

import '../../core/api.dart';
import '../../core/commerce_models.dart';
import '../../core/idempotency.dart';
import '../../core/providers.dart';
import '../../core/theme.dart';
import '../../core/ui.dart';
import '../../core/widgets.dart';
import '../checkout/cart_checkout_screens.dart' show QtyStepper;

const returnReasons = {'damaged': 'Damaged', 'defective': 'Defective / not working', 'wrong_item': 'Wrong item delivered',
  'not_as_described': 'Not as described', 'expired': 'Expired', 'other': 'Other'};
const maxReturnPhotos = 5;   // server: MAX_RETURN_IMAGES

String returnStatusLabel(String s) => switch (s) {
      'requested' => 'Requested',
      'approved' => 'Approved',
      'rejected' => 'Not approved',
      'pickup_scheduled' => 'Pickup scheduled',
      'in_transit' => 'On its way back',
      'received' => 'Received by the store',
      'inspected' => 'Inspected',
      'refund_pending' => 'Refund in progress',
      'refunded' => 'Refunded',
      'closed' => 'Closed',
      'cancelled' => 'Withdrawn',
      _ => humanize(s),
    };

/// Abstraction over the photo picker so widget tests can supply bytes without platform channels.
abstract class PhotoSource {
  Future<Uint8List?> pick({required bool camera});
}

class DevicePhotoSource implements PhotoSource {
  @override
  Future<Uint8List?> pick({required bool camera}) async {
    final f = await ImagePicker().pickImage(source: camera ? ImageSource.camera : ImageSource.gallery, maxWidth: 1600, imageQuality: 82);
    return f == null ? null : await f.readAsBytes();
  }
}

final photoSourceProvider = Provider<PhotoSource>((_) => DevicePhotoSource());

final _eligibilityProvider = FutureProvider.autoDispose.family<List<ReturnEligibility>, int>((ref, id) => ref.watch(aftersalesRepoProvider).eligibility(id));
final returnsProvider = FutureProvider.autoDispose<List<ReturnRequest>>((ref) => ref.watch(aftersalesRepoProvider).returns());
final _returnProvider = FutureProvider.autoDispose.family<ReturnRequest, int>((ref, id) => ref.watch(aftersalesRepoProvider).returnDetail(id));

class ReturnRequestScreen extends ConsumerStatefulWidget {
  const ReturnRequestScreen({super.key, required this.orderId});
  final int orderId;
  @override
  ConsumerState<ReturnRequestScreen> createState() => _ReturnRequestScreenState();
}

class _ReturnRequestScreenState extends ConsumerState<ReturnRequestScreen> {
  final qty = <int, int>{};
  String reason = 'damaged';
  final _comment = TextEditingController();
  final photos = <Uint8List>[];
  bool busy = false;
  final _key = newIdempotencyKey('return');   // one return request per visit to this screen, however often "Submit" is tapped

  @override
  void dispose() {
    _comment.dispose();
    super.dispose();
  }

  Future<void> _addPhoto(bool camera) async {
    final bytes = await ref.read(photoSourceProvider).pick(camera: camera);
    if (bytes != null && mounted) setState(() => photos.add(bytes));
  }

  Future<void> _submit() async {
    setState(() => busy = true);
    try {
      final r = await ref.read(aftersalesRepoProvider).requestReturn(widget.orderId, quantities: qty, reason: reason, comment: _comment.text,
          imagesBase64: [for (final p in photos) base64Encode(p)], idempotencyKey: _key);
      ref.invalidate(returnsProvider);
      if (!mounted) return;
      toast(context, 'Return requested');
      context.pushReplacement('/returns/${r.id}');
    } on ApiError catch (e) {
      if (mounted) toast(context, e.message);
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final v = ref.watch(_eligibilityProvider(widget.orderId));
    return Scaffold(
      appBar: AppBar(title: const Text('Return items')),
      body: v.when(
        loading: () => const Center(child: CircularProgressIndicator()),
        error: (e, _) => StateMessage.error(e, () => ref.invalidate(_eligibilityProvider(widget.orderId))),
        data: (rows) {
          final eligible = rows.where((r) => r.eligible && r.returnableQuantity > 0).toList();
          final chosen = qty.values.fold(0, (a, b) => a + b);
          final needsPhotos = rows.any((r) => r.requiresImages && (qty[r.orderItemId] ?? 0) > 0);
          final canSubmit = chosen > 0 && !busy && (!needsPhotos || photos.isNotEmpty);
          return ListView(padding: const EdgeInsets.all(16), children: [
            if (eligible.isEmpty)
              const Panel(child: Text('Nothing in this order can be returned right now.', style: TextStyle(color: DM.ink2))),
            Panel(title: 'What are you returning?', child: Column(children: [
              for (final r in rows)
                Padding(padding: const EdgeInsets.symmetric(vertical: 6), child: Row(children: [
                  Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                    Text(r.productName, style: TextStyle(fontWeight: FontWeight.w700, color: r.eligible ? DM.navy : DM.ink3)),
                    Text(r.eligible
                        ? 'Up to ${r.returnableQuantity} of ${r.quantity}${r.deadline != null ? ' · until ${shortDate(r.deadline!)}' : ''}'
                        : r.reason ?? 'Not returnable', style: TextStyle(color: r.eligible ? DM.ink3 : DM.crit, fontSize: 12)),
                    if (r.eligible && r.requiresImages)
                      const Text('Photo required', style: TextStyle(color: DM.amberInk, fontSize: 12, fontWeight: FontWeight.w700)),
                  ])),
                  if (r.eligible && r.returnableQuantity > 0)
                    (qty[r.orderItemId] ?? 0) == 0
                        ? OutlinedButton(style: OutlinedButton.styleFrom(minimumSize: const Size(0, 40)),
                            onPressed: () => setState(() => qty[r.orderItemId] = 1), child: const Text('Select'))
                        : QtyStepper(qty: qty[r.orderItemId]!, max: r.returnableQuantity, label: r.productName,
                            onChanged: (q) => setState(() => qty[r.orderItemId] = q)),
                ])),
            ])),
            Panel(title: 'Reason', child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Wrap(spacing: 8, runSpacing: 8, children: [
                for (final e in returnReasons.entries)
                  ChoiceChip(label: Text(e.value), selected: reason == e.key, onSelected: (_) => setState(() => reason = e.key)),
              ]),
              const SizedBox(height: 12),
              TextField(controller: _comment, maxLines: 3, maxLength: 2000, decoration: const InputDecoration(labelText: 'Details (optional)')),
            ])),
            Panel(title: 'Photos', trailing: Text('${photos.length}/$maxReturnPhotos', style: const TextStyle(color: DM.ink3)), child: Column(
              crossAxisAlignment: CrossAxisAlignment.start, children: [
                if (needsPhotos && photos.isEmpty)
                  const Padding(padding: EdgeInsets.only(bottom: 8), child: Text('Add at least one photo of the item.', style: TextStyle(color: DM.amberInk))),
                Wrap(spacing: 8, runSpacing: 8, children: [
                  for (var i = 0; i < photos.length; i++)
                    Stack(children: [
                      ClipRRect(borderRadius: BorderRadius.circular(12), child: Image.memory(photos[i], width: 76, height: 76, fit: BoxFit.cover,
                          errorBuilder: (_, _, _) => Container(width: 76, height: 76, color: DM.line, child: const Icon(Icons.broken_image_outlined)))),
                      Positioned(right: 0, top: 0, child: InkWell(onTap: () => setState(() => photos.removeAt(i)),
                          child: const CircleAvatar(radius: 11, backgroundColor: Colors.black54, child: Icon(Icons.close, size: 14, color: Colors.white)))),
                    ]),
                  if (photos.length < maxReturnPhotos) ...[
                    _PhotoButton(icon: Icons.photo_camera_outlined, label: 'Camera', onTap: () => _addPhoto(true)),
                    _PhotoButton(icon: Icons.photo_library_outlined, label: 'Gallery', onTap: () => _addPhoto(false)),
                  ],
                ]),
              ])),
            const Text('The store reviews every request. Refunds go back to your original payment method, or as agreed for cash orders.',
                style: TextStyle(color: DM.ink3, fontSize: 12)),
            const SizedBox(height: 14),
            FilledButton(key: const Key('submit-return'), onPressed: canSubmit ? _submit : null,
                child: busy ? const SizedBox(width: 22, height: 22, child: CircularProgressIndicator(strokeWidth: 2.5, color: Colors.white))
                    : Text(chosen == 0 ? 'Select items to return' : 'Request return of $chosen item${chosen == 1 ? '' : 's'}')),
            const SizedBox(height: 24),
          ]);
        },
      ),
    );
  }
}

class _PhotoButton extends StatelessWidget {
  const _PhotoButton({required this.icon, required this.label, required this.onTap});
  final IconData icon;
  final String label;
  final VoidCallback onTap;
  @override
  Widget build(BuildContext context) => InkWell(
        onTap: onTap,
        borderRadius: BorderRadius.circular(12),
        child: Container(width: 76, height: 76, decoration: BoxDecoration(color: DM.canvas, borderRadius: BorderRadius.circular(12),
            border: Border.all(color: DM.line)),
            child: Column(mainAxisAlignment: MainAxisAlignment.center, children: [
              Icon(icon, color: DM.blue), Text(label, style: const TextStyle(fontSize: 11, fontWeight: FontWeight.w600)),
            ])),
      );
}

class ReturnsScreen extends ConsumerWidget {
  const ReturnsScreen({super.key});
  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final v = ref.watch(returnsProvider);
    return Scaffold(
      appBar: AppBar(title: const Text('Returns & refunds')),
      body: RefreshIndicator(
        onRefresh: () async => ref.invalidate(returnsProvider),
        child: v.when(
          loading: () => const Center(child: CircularProgressIndicator()),
          error: (e, _) => ListView(children: [SizedBox(height: 420, child: StateMessage.error(e, () => ref.invalidate(returnsProvider)))]),
          data: (rows) => rows.isEmpty
              ? ListView(children: const [SizedBox(height: 440, child: StateMessage(icon: Icons.assignment_return_outlined,
                  title: 'No returns', message: 'Start a return from a delivered order.'))])
              : ListView(padding: const EdgeInsets.all(16), children: [
                  for (final r in rows)
                    Padding(padding: const EdgeInsets.only(bottom: 12), child: Material(
                      color: Colors.white, borderRadius: BorderRadius.circular(DM.radius),
                      child: ListTile(
                        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(DM.radius)),
                        contentPadding: const EdgeInsets.symmetric(horizontal: 16, vertical: 8),
                        onTap: () => context.push('/returns/${r.id}'),
                        title: Text(r.reference, style: const TextStyle(fontWeight: FontWeight.w800)),
                        subtitle: Text('Order ${r.orderNumber} · ${shortDate(r.createdAt)}\n${r.items.map((i) => '${i.quantity} × ${i.productName}').join(', ')}',
                            maxLines: 3, overflow: TextOverflow.ellipsis),
                        isThreeLine: true,
                        trailing: StatusPill(returnStatusLabel(r.status), tone: genericTone(r.status)),
                      ),
                    )),
                ]),
        ),
      ),
    );
  }
}

class ReturnDetailScreen extends ConsumerWidget {
  const ReturnDetailScreen({super.key, required this.returnId});
  final int returnId;

  (List<(String, String?)>, int, bool) _steps(ReturnRequest r) {
    final at = {for (final e in r.events) if (e.toStatus != null) e.toStatus!: shortDate(e.createdAt)};
    final steps = <(String, String?)>[
      ('Requested', shortDate(r.createdAt)),
      ('Approved', at['approved']),
      ('Collected / received', at['received'] ?? at['in_transit'] ?? at['pickup_scheduled']),
      ('Inspected', at['inspected']),
      ('Refunded', at['refunded'] ?? at['closed']),
    ];
    final idx = switch (r.status) {
      'requested' => 0,
      'approved' || 'rejected' || 'cancelled' => 1,
      'pickup_scheduled' || 'in_transit' || 'received' => 2,
      'inspected' || 'refund_pending' => 3,
      _ => 4,
    };
    return (steps, idx, r.status == 'rejected' || r.status == 'cancelled');
  }

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final v = ref.watch(_returnProvider(returnId));
    return Scaffold(
      appBar: AppBar(title: Text(v.valueOrNull?.reference ?? 'Return')),
      body: v.when(
        loading: () => const Center(child: CircularProgressIndicator()),
        error: (e, _) => StateMessage.error(e, () => ref.invalidate(_returnProvider(returnId))),
        data: (r) {
          final (steps, idx, failed) = _steps(r);
          return RefreshIndicator(
            onRefresh: () async => ref.invalidate(_returnProvider(returnId)),
            child: ListView(padding: const EdgeInsets.all(16), children: [
              Panel(child: Row(children: [
                Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                  Text(r.reference, style: const TextStyle(fontWeight: FontWeight.w900, fontSize: 18)),
                  InkWell(onTap: () => context.push('/orders/${r.orderId}'),
                      child: Text('Order ${r.orderNumber}', style: const TextStyle(color: DM.blue, fontWeight: FontWeight.w700))),
                  Text('${returnReasons[r.reason] ?? humanize(r.reason)}${r.imageCount > 0 ? ' · ${r.imageCount} photo${r.imageCount == 1 ? '' : 's'}' : ''}',
                      style: const TextStyle(color: DM.ink3, fontSize: 12)),
                ])),
                StatusPill(returnStatusLabel(r.status), tone: genericTone(r.status)),
              ])),
              Panel(title: 'Progress', child: StepTimeline(steps: steps, current: idx, failed: failed)),
              if (r.imageIds.isNotEmpty)
                Panel(title: 'Your photos', child: Wrap(spacing: 8, runSpacing: 8, children: [
                  for (final id in r.imageIds) ReturnPhoto(returnId: r.id, imageId: id),
                ])),
              if (r.decisionNote != null) Panel(title: 'Store note', child: Text(r.decisionNote!, style: const TextStyle(color: DM.ink2))),
              if (r.pickupCarrier != null || r.pickupDate != null)
                Panel(title: 'Pickup', child: Text([
                  if (r.pickupDate != null) 'On ${shortDate(r.pickupDate!)}',
                  if (r.pickupCarrier != null) 'By ${r.pickupCarrier}',
                  if (r.pickupTrackingRef != null) 'Tracking ${r.pickupTrackingRef}',
                ].join('\n'), style: const TextStyle(color: DM.ink2, height: 1.4))),
              Panel(title: 'Items', child: Column(children: [
                for (final i in r.items)
                  AmountRow('${i.quantity} × ${i.productName}', i.acceptedQuantity > 0 ? '${i.acceptedQuantity} accepted' : i.skuCode),
              ])),
              Panel(title: 'Refund', child: Column(children: [
                AmountRow('Items', minorMoney(r.itemsRefundMinor, r.currency)),
                if (r.shippingRefundMinor > 0) AmountRow('Delivery fee', minorMoney(r.shippingRefundMinor, r.currency)),
                AmountRow('Refund total', minorMoney(r.refundTotalMinor, r.currency), strong: true),
                if (r.refundStatus != null)
                  Padding(padding: const EdgeInsets.only(top: 6), child: Row(children: [
                    Expanded(child: Text(r.refundMethod == null ? 'Refund' : 'Refund to ${humanize(r.refundMethod!)}', style: const TextStyle(color: DM.ink2))),
                    StatusPill(humanize(r.refundStatus!), tone: genericTone(r.refundStatus!)),
                  ])),
                const SizedBox(height: 4),
                const Text('Amounts are final once the store has inspected the items.', style: TextStyle(color: DM.ink3, fontSize: 12)),
              ])),
              if (r.cancellable)
                OutlinedButton.icon(style: OutlinedButton.styleFrom(foregroundColor: DM.crit), icon: const Icon(Icons.undo_rounded),
                    label: const Text('Withdraw return request'), onPressed: () async {
                      try {
                        await ref.read(aftersalesRepoProvider).cancelReturn(r.id);
                        ref.invalidate(_returnProvider(returnId));
                        ref.invalidate(returnsProvider);
                      } on ApiError catch (e) {
                        if (context.mounted) toast(context, e.message);
                      }
                    }),
              const SizedBox(height: 24),
            ]),
          );
        },
      ),
    );
  }
}

final _tokenProvider = FutureProvider.autoDispose<String?>((ref) => ref.watch(tokenStoreProvider).read());

/// Return evidence photo, fetched from the authenticated customer route (no public URL exists for it).
class ReturnPhoto extends ConsumerWidget {
  const ReturnPhoto({super.key, required this.returnId, required this.imageId});
  final int returnId;
  final int imageId;
  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final token = ref.watch(_tokenProvider).valueOrNull;
    final api = ref.watch(apiProvider);
    final box = Container(width: 88, height: 88, decoration: BoxDecoration(color: DM.line, borderRadius: BorderRadius.circular(12)));
    if (token == null) return box;
    return ClipRRect(
      borderRadius: BorderRadius.circular(12),
      child: Image.network('${api.config.apiBaseUrl}/api/v1/customer/returns/$returnId/images/$imageId?thumb=true', width: 88, height: 88,
          fit: BoxFit.cover, headers: {'Authorization': 'Bearer $token'}, semanticLabel: 'Return photo',
          errorBuilder: (_, _, _) => Container(width: 88, height: 88, color: DM.line, child: const Icon(Icons.broken_image_outlined))),
    );
  }
}
