import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';

import '../../core/api.dart';
import '../../core/commerce_models.dart';
import '../../core/providers.dart';
import '../../core/theme.dart';
import '../../core/ui.dart';
import '../../core/widgets.dart';

final productReviewsProvider =
    FutureProvider.autoDispose.family<ReviewSummary, int>((ref, id) => ref.watch(reviewRepoProvider).forProduct(id, limit: 20));
final myReviewsProvider = FutureProvider.autoDispose<List<Review>>((ref) async {
  if (!ref.watch(sessionProvider).signedIn) return const [];
  return ref.watch(reviewRepoProvider).mine();
});

const reportReasons = {'spam': 'Spam', 'offensive': 'Offensive', 'off_topic': 'Off topic', 'fake': 'Looks fake', 'other': 'Other'};

/// Ratings and published reviews on the product page. Only server-published reviews are shown; the average is the server's.
class ProductReviewsSection extends ConsumerWidget {
  const ProductReviewsSection({super.key, required this.productId, required this.productName});
  final int productId;
  final String productName;
  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final v = ref.watch(productReviewsProvider(productId));
    final mine = (ref.watch(myReviewsProvider).valueOrNull ?? const <Review>[]).where((r) => r.productId == productId && r.status != 'removed').firstOrNull;
    final signedIn = ref.watch(sessionProvider).signedIn;
    return Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Row(children: [
        const Expanded(child: Text('Ratings & reviews', style: TextStyle(fontWeight: FontWeight.w800, fontSize: 16))),
        TextButton.icon(
          key: const Key('write-review'),
          onPressed: () async {
            if (!signedIn) {
              context.push('/login?from=${Uri.encodeComponent('/product/$productId')}');
              return;
            }
            final done = await showReviewSheet(context, ref, productId: productId, productName: productName, existing: mine);
            if (done) {
              ref.invalidate(productReviewsProvider(productId));
              ref.invalidate(myReviewsProvider);
            }
          },
          icon: Icon(mine == null ? Icons.rate_review_outlined : Icons.edit_outlined, size: 18),
          label: Text(mine == null ? 'Write a review' : 'Edit your review'),
        ),
      ]),
      if (mine != null && mine.status != 'published')
        Padding(padding: const EdgeInsets.only(bottom: 8), child: StatusPill(mine.status == 'pending' ? 'Your review is awaiting moderation'
            : 'Your review was not published', tone: mine.status == 'pending' ? Tone.warn : Tone.crit)),
      v.when(
        loading: () => const Padding(padding: EdgeInsets.all(12), child: LinearProgressIndicator()),
        error: (e, _) => InlineError(e, () => ref.invalidate(productReviewsProvider(productId))),
        data: (s) => s.ratingCount == 0
            ? const Padding(padding: EdgeInsets.symmetric(vertical: 8), child: Text('No reviews yet.', style: TextStyle(color: DM.ink3)))
            : Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Row(children: [
                  Text(s.ratingAvg!.toStringAsFixed(1), style: const TextStyle(fontSize: 34, fontWeight: FontWeight.w900, color: DM.navy)),
                  const SizedBox(width: 10),
                  Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                    Stars(s.ratingAvg!, size: 18),
                    Text('${s.ratingCount} rating${s.ratingCount == 1 ? '' : 's'}', style: const TextStyle(color: DM.ink3, fontSize: 12)),
                  ]),
                  const SizedBox(width: 16),
                  Expanded(child: Column(children: [
                    for (var star = 5; star >= 1; star--)
                      Row(children: [
                        SizedBox(width: 12, child: Text('$star', style: const TextStyle(fontSize: 11, color: DM.ink3))),
                        const SizedBox(width: 4),
                        Expanded(child: ClipRRect(borderRadius: BorderRadius.circular(9), child: LinearProgressIndicator(
                            minHeight: 6, backgroundColor: DM.line, color: DM.amber,
                            value: s.ratingCount == 0 ? 0 : (s.distribution[star] ?? 0) / s.ratingCount))),
                      ]),
                  ])),
                ]),
                const SizedBox(height: 8),
                for (final r in s.reviews.take(5)) ReviewTile(r, productId: productId, ownId: mine?.id),
              ]),
      ),
    ]);
  }
}

class ReviewTile extends ConsumerWidget {
  const ReviewTile(this.r, {super.key, required this.productId, this.ownId});
  final Review r;
  final int productId;
  final int? ownId;
  @override
  Widget build(BuildContext context, WidgetRef ref) => Padding(
        padding: const EdgeInsets.symmetric(vertical: 10),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Row(children: [
            Stars(r.rating.toDouble(), size: 14),
            const SizedBox(width: 8),
            Expanded(child: Text(r.author, maxLines: 1, overflow: TextOverflow.ellipsis, style: const TextStyle(fontWeight: FontWeight.w700, fontSize: 13))),
            if (r.id != ownId && ref.watch(sessionProvider).signedIn)
              PopupMenuButton<String>(
                tooltip: 'Review options',
                onSelected: (reason) async {
                  try {
                    await ref.read(reviewRepoProvider).report(r.id, reason);
                    if (context.mounted) toast(context, 'Thanks, we will look at this review.');
                  } on ApiError catch (e) {
                    if (context.mounted) toast(context, e.message);
                  }
                },
                itemBuilder: (_) => [for (final e in reportReasons.entries) PopupMenuItem(value: e.key, child: Text('Report: ${e.value}'))],
              ),
          ]),
          if (r.verifiedPurchase)
            const Padding(padding: EdgeInsets.only(top: 2), child: Row(children: [
              Icon(Icons.verified_rounded, size: 14, color: DM.ok), SizedBox(width: 4),
              Text('Verified purchase', style: TextStyle(color: DM.ok, fontSize: 12, fontWeight: FontWeight.w700)),
            ])),
          if (r.title != null) Padding(padding: const EdgeInsets.only(top: 4), child: Text(r.title!, style: const TextStyle(fontWeight: FontWeight.w800))),
          if (r.body != null) Padding(padding: const EdgeInsets.only(top: 2), child: Text(r.body!, style: const TextStyle(color: DM.ink2, height: 1.4))),
          Text(shortDate(r.createdAt), style: const TextStyle(color: DM.ink3, fontSize: 11)),
          if (r.adminResponse != null)
            Container(margin: const EdgeInsets.only(top: 6), padding: const EdgeInsets.all(10),
                decoration: BoxDecoration(color: DM.blueSoft, borderRadius: BorderRadius.circular(12)),
                child: Text('DealsMart: ${r.adminResponse}', style: const TextStyle(fontSize: 13))),
        ]),
      );
}

/// Post or edit a review (one per product; edit limits and moderation are enforced by the server).
Future<bool> showReviewSheet(BuildContext context, WidgetRef ref, {required int productId, required String productName, Review? existing}) async {
  var rating = existing?.rating ?? 0;
  var busy = false;
  final title = TextEditingController(text: existing?.title ?? '');
  final body = TextEditingController(text: existing?.body ?? '');
  final ok = await showModalBottomSheet<bool>(context: context, isScrollControlled: true, showDragHandle: true, builder: (ctx) => StatefulBuilder(
    builder: (ctx, set) => Padding(
      padding: EdgeInsets.fromLTRB(20, 0, 20, MediaQuery.viewInsetsOf(ctx).bottom + 20),
      child: SingleChildScrollView(child: Column(crossAxisAlignment: CrossAxisAlignment.start, mainAxisSize: MainAxisSize.min, children: [
        Text(existing == null ? 'Review $productName' : 'Edit your review', style: Theme.of(ctx).textTheme.titleLarge),
        const SizedBox(height: 8),
        Row(children: [
          for (var i = 1; i <= 5; i++)
            IconButton(key: Key('star-$i'), tooltip: '$i star${i == 1 ? '' : 's'}', onPressed: () => set(() => rating = i),
                icon: Icon(rating >= i ? Icons.star_rounded : Icons.star_outline_rounded, color: DM.amber, size: 36)),
        ]),
        TextField(controller: title, maxLength: 120, decoration: const InputDecoration(labelText: 'Headline (optional)')),
        const SizedBox(height: 8),
        TextField(controller: body, maxLength: 2000, maxLines: 4, decoration: const InputDecoration(labelText: 'Your review (optional)')),
        FilledButton(
          key: const Key('submit-review'),
          onPressed: rating == 0 || busy ? null : () async {
            set(() => busy = true);
            try {
              final repo = ref.read(reviewRepoProvider);
              if (existing == null) {
                await repo.post(productId, rating, title: title.text, body: body.text);
              } else {
                await repo.edit(existing.id, rating: rating, title: title.text, body: body.text);
              }
              if (ctx.mounted) Navigator.pop(ctx, true);
            } on ApiError catch (e) {
              set(() => busy = false);
              if (ctx.mounted) toast(ctx, e.message);
            }
          },
          child: Text(existing == null ? 'Post review' : 'Save changes'),
        ),
      ])),
    ),
  ));
  if (ok == true && context.mounted) toast(context, 'Thanks for your review!');
  return ok == true;
}

class MyReviewsScreen extends ConsumerWidget {
  const MyReviewsScreen({super.key});
  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final v = ref.watch(myReviewsProvider);
    return Scaffold(
      appBar: AppBar(title: const Text('My reviews')),
      body: v.when(
        loading: () => const Center(child: CircularProgressIndicator()),
        error: (e, _) => StateMessage.error(e, () => ref.invalidate(myReviewsProvider)),
        data: (rows) {
          final shown = rows.where((r) => r.status != 'removed').toList();
          return shown.isEmpty
              ? const StateMessage(icon: Icons.rate_review_outlined, title: 'No reviews yet', message: 'Review products from their product page.')
              : ListView(padding: const EdgeInsets.all(16), children: [
                  for (final r in shown)
                    Panel(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                      Row(children: [
                        Expanded(child: InkWell(onTap: () => context.push('/product/${r.productId}'),
                            child: Text(r.productName ?? 'Product', style: const TextStyle(fontWeight: FontWeight.w800, color: DM.blue)))),
                        StatusPill(humanize(r.status), tone: genericTone(r.status)),
                      ]),
                      const SizedBox(height: 4),
                      Stars(r.rating.toDouble()),
                      if (r.title != null) Text(r.title!, style: const TextStyle(fontWeight: FontWeight.w700)),
                      if (r.body != null) Text(r.body!, style: const TextStyle(color: DM.ink2)),
                      Row(children: [
                        TextButton(onPressed: () async {
                          if (await showReviewSheet(context, ref, productId: r.productId, productName: r.productName ?? 'product', existing: r)) {
                            ref.invalidate(myReviewsProvider);
                          }
                        }, child: const Text('Edit')),
                        TextButton(style: TextButton.styleFrom(foregroundColor: DM.crit), onPressed: () async {
                          try {
                            await ref.read(reviewRepoProvider).delete(r.id);
                          } on ApiError catch (e) {
                            if (context.mounted) toast(context, e.message);
                          }
                          ref.invalidate(myReviewsProvider);
                        }, child: const Text('Delete')),
                      ]),
                    ])),
                ]);
        },
      ),
    );
  }
}
