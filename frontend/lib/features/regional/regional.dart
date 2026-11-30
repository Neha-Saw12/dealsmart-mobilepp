// Phase 5 customer experience: price comparison, best-value pack, product origin, delivery availability by PIN and
// regional discovery (browse by state). Every number and claim shown here comes from the server, which decides what
// counts as verified evidence. The app never computes or words a "cheapest" claim itself.
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';

import '../../core/api.dart';
import '../../core/providers.dart';
import '../../core/theme.dart';
import '../../core/widgets.dart';

typedef Json = Map<String, dynamic>;

class RegionalRepository {
  RegionalRepository(this.api);
  final ApiClient api;
  String get _shop => '/shop/${api.org}';

  Future<Json> compare(int skuId, int locationId, {String? postalCode}) =>
      api.get<Json>('$_shop/skus/$skuId/compare', query: {'location_id': locationId, 'postal_code': postalCode});
  Future<Json> bestDeal(int productId, int locationId) => api.get<Json>('$_shop/products/$productId/best-deal', query: {'location_id': locationId});
  Future<Json> deliveryOptions(int skuId, String postalCode, {String? region}) =>
      api.get<Json>('$_shop/skus/$skuId/delivery-options', query: {'postal_code': postalCode, 'region': region});
  Future<Json> origin(int productId, {String? lang}) => api.get<Json>('$_shop/products/$productId/origin', query: {'lang': lang});
  Future<List<Json>> regions() async => (await api.get<List<dynamic>>('$_shop/regions')).cast<Json>();
  Future<List<Json>> regionalProducts(String region, {int? locationId, String? lang}) async =>
      (await api.get<List<dynamic>>('$_shop/regional-products', query: {'region': region, 'location_id': locationId, 'lang': lang})).cast<Json>();
  Future<void> watch(int skuId) => api.send('PUT', '/customer/price-watches/$skuId');
}

final regionalRepoProvider = Provider((ref) => RegionalRepository(ref.watch(apiProvider)));

final comparisonProvider = FutureProvider.autoDispose.family<Json?, int>((ref, skuId) async {
  final store = ref.watch(storeProvider);
  if (store == null) return null;
  return ref.watch(regionalRepoProvider).compare(skuId, store, postalCode: ref.watch(deliveryPinProvider));
});
final bestDealProvider = FutureProvider.autoDispose.family<Json?, int>((ref, productId) async {
  final store = ref.watch(storeProvider);
  return store == null ? null : ref.watch(regionalRepoProvider).bestDeal(productId, store);
});
final originProvider = FutureProvider.autoDispose.family<Json, int>((ref, productId) => ref.watch(regionalRepoProvider).origin(productId));
final regionsProvider = FutureProvider.autoDispose((ref) => ref.watch(regionalRepoProvider).regions());
final regionalProductsProvider = FutureProvider.autoDispose.family<List<Json>, String>(
    (ref, region) => ref.watch(regionalRepoProvider).regionalProducts(region, locationId: ref.watch(storeProvider)));

/// The delivery PIN the shopper is checking (typed in on a product page); null until they enter one.
class DeliveryPin extends Notifier<String?> {
  @override
  String? build() => null;
  void set(String? pin) => state = pin;
}

final deliveryPinProvider = NotifierProvider<DeliveryPin, String?>(DeliveryPin.new);
final deliveryOptionsProvider = FutureProvider.autoDispose.family<Json?, int>((ref, skuId) async {
  final pin = ref.watch(deliveryPinProvider);
  return pin == null ? null : ref.watch(regionalRepoProvider).deliveryOptions(skuId, pin);
});

String _unitLabel(String? basis) => switch (basis) { 'per_kg' => '/kg', 'per_litre' => '/L', 'per_piece' => '/pc', _ => '' };

String _ago(String iso) {
  final d = DateTime.now().toUtc().difference(DateTime.parse(iso).toUtc());
  if (d.inMinutes < 60) return '${d.inMinutes.clamp(1, 59)} min ago';
  if (d.inHours < 48) return '${d.inHours} h ago';
  return '${d.inDays} days ago';
}

const _issueText = {
  'outdated': 'Price is out of date',
  'tax_basis_unknown': 'Tax not stated',
  'unit_price_unavailable': 'Pack size unknown',
  'out_of_stock_at_source': 'Out of stock there',
};

class _Card extends StatelessWidget {
  const _Card({required this.title, required this.icon, required this.child, this.trailing});
  final String title;
  final IconData icon;
  final Widget child;
  final Widget? trailing;
  @override
  Widget build(BuildContext context) => Container(
        margin: const EdgeInsets.only(top: 18),
        padding: const EdgeInsets.all(14),
        decoration: BoxDecoration(color: Colors.white, borderRadius: BorderRadius.circular(DM.radius), border: Border.all(color: DM.line)),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Row(children: [
            Icon(icon, color: DM.blue, size: 20), const SizedBox(width: 8),
            Expanded(child: Text(title, style: const TextStyle(fontWeight: FontWeight.w800, fontSize: 16))),
            if (trailing != null) trailing!,
          ]),
          const SizedBox(height: 10),
          child,
        ]),
      );
}

/// "Compare prices": DealsMart's tax-inclusive price and unit price beside other verified sources, with the server's
/// claim (or the absence of one) and each excluded offer's reason.
class PriceComparisonSection extends ConsumerWidget {
  const PriceComparisonSection({super.key, required this.skuId});
  final int skuId;
  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final v = ref.watch(comparisonProvider(skuId));
    return v.when(
      loading: () => const Padding(padding: EdgeInsets.only(top: 18), child: Skeleton(height: 90)),
      error: (e, _) => const SizedBox.shrink(),   // comparison is optional; the product page stays usable
      data: (c) {
        if (c == null) return const SizedBox.shrink();
        final ours = c['dealsmart'] as Json;
        final offers = (c['offers'] as List).cast<Json>();
        final savings = c['savings'] as Json?;
        final delivered = c['delivered_comparison'] as Json?;
        final verdict = c['verdict'] as String;
        return _Card(
          title: 'Compare prices',
          icon: Icons.compare_arrows_rounded,
          trailing: ours['unit_price'] != null
              ? Text('${money(ours['unit_price'] as String)}${_unitLabel(ours['unit_price_basis'] as String?)}',
                  key: const Key('our-unit-price'), style: const TextStyle(color: DM.ink2, fontWeight: FontWeight.w700))
              : null,
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text('DealsMart ${money(ours['price_incl_tax'] as String)} incl. tax', style: const TextStyle(fontWeight: FontWeight.w700)),
            if (c['claim_text'] != null) ...[
              const SizedBox(height: 6),
              Container(
                key: const Key('price-claim'),
                padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 6),
                decoration: BoxDecoration(
                    color: verdict == 'lowest_among_checked' || verdict == 'equal_lowest_among_checked' ? DM.okSoft : DM.canvas,
                    borderRadius: BorderRadius.circular(10)),
                child: Text(c['claim_text'] as String, style: const TextStyle(fontSize: 13, fontWeight: FontWeight.w600)),
              ),
            ],
            if (savings != null)
              Padding(padding: const EdgeInsets.only(top: 6), child: Text(
                  'You save ${money(savings['amount'] as String)} vs ${savings['versus']} (same quantity, tax included, excluding delivery)',
                  key: const Key('savings'), style: const TextStyle(color: DM.ok, fontWeight: FontWeight.w700, fontSize: 13))),
            for (final o in offers)
              Padding(padding: const EdgeInsets.only(top: 10), child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                  Text(o['source'] as String, style: const TextStyle(fontWeight: FontWeight.w700)),
                  Text('${o['listing_title']} · checked ${_ago(o['observed_at'] as String)}', style: const TextStyle(color: DM.ink3, fontSize: 12)),
                  if ((o['issues'] as List).isNotEmpty)
                    Text('Not compared: ${(o['issues'] as List).map((i) => _issueText[i] ?? i).join(', ')}',
                        style: const TextStyle(color: DM.amberInk, fontSize: 12, fontWeight: FontWeight.w600)),
                ])),
                Column(crossAxisAlignment: CrossAxisAlignment.end, children: [
                  Text(money((o['price_incl_tax'] ?? o['price']) as String), style: const TextStyle(fontWeight: FontWeight.w800)),
                  if (o['unit_price'] != null)
                    Text('${money(o['unit_price'] as String)}${_unitLabel(o['unit_price_basis'] as String?)}', style: const TextStyle(color: DM.ink3, fontSize: 12)),
                ]),
              ])),
            if (delivered != null)
              Padding(padding: const EdgeInsets.only(top: 10), child: Text(
                  'With delivery: DealsMart ${money(delivered['dealsmart_delivered_price'] as String)} · '
                  'lowest elsewhere ${money(delivered['lowest_other_delivered_price'] as String)} (${delivered['lowest_other_source']})',
                  key: const Key('delivered-comparison'), style: const TextStyle(color: DM.ink2, fontSize: 12))),
            if (offers.isEmpty)
              const Text('No verified prices from other sources right now.', style: TextStyle(color: DM.ink3, fontSize: 13)),
            if (ref.watch(sessionProvider).signedIn)
              Align(alignment: Alignment.centerLeft, child: TextButton.icon(
                key: const Key('watch-price'),
                icon: const Icon(Icons.notifications_active_outlined, size: 18),
                label: const Text('Notify me if the DealsMart price drops'),
                onPressed: () async {
                  final messenger = ScaffoldMessenger.of(context);
                  try {
                    await ref.read(regionalRepoProvider).watch(skuId);
                    messenger.showSnackBar(const SnackBar(content: Text("We'll let you know when this price drops")));
                  } on ApiError catch (e) {
                    messenger.showSnackBar(SnackBar(content: Text(e.message)));
                  }
                },
              )),
          ]),
        );
      },
    );
  }
}

/// "Best available DealsMart deal": the pack with the lowest unit price in stock at the selected store.
class BestValueNote extends ConsumerWidget {
  const BestValueNote({super.key, required this.productId, required this.onPick});
  final int productId;
  final ValueChanged<int> onPick;
  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final d = ref.watch(bestDealProvider(productId)).valueOrNull;
    final best = d?['best_value_sku_id'] as int?;
    if (d == null || best == null) return const SizedBox.shrink();
    final sku = (d['skus'] as List).cast<Json>().firstWhere((s) => s['sku_id'] == best);
    return Padding(padding: const EdgeInsets.only(top: 12), child: ActionChip(
      key: const Key('best-value'),
      avatar: const Icon(Icons.local_offer_rounded, size: 18, color: DM.ok),
      label: Text('Best value pack: ${sku['sku_code']} at ${money(sku['unit_price'] as String)}${_unitLabel(sku['unit_price_basis'] as String?)}'),
      onPressed: () => onPick(best),
    ));
  }
}

/// "Product origin details".
class OriginSection extends ConsumerWidget {
  const OriginSection({super.key, required this.productId});
  final int productId;
  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final o = ref.watch(originProvider(productId)).valueOrNull?['origin'] as Json?;
    if (o == null) return const SizedBox.shrink();
    return _Card(title: 'Origin', icon: Icons.place_rounded, child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Text([o['locality'], o['region_name']].whereType<String>().join(', '), key: const Key('origin-place'),
          style: const TextStyle(fontWeight: FontWeight.w700)),
      if (o['specialty'] != null) Text(o['specialty'] as String, style: const TextStyle(color: DM.ink2)),
      if (o['gi_registration'] != null)
        Text('Geographical Indication ${o['gi_registration']}', style: const TextStyle(color: DM.ink3, fontSize: 12)),
      if (o['is_regional_brand'] == true) const Text('Regional brand', style: TextStyle(color: DM.ink3, fontSize: 12)),
    ]));
  }
}

/// "Delivery availability by location": the shopper enters a PIN and sees what the server can actually promise.
class DeliveryAvailabilitySection extends ConsumerStatefulWidget {
  const DeliveryAvailabilitySection({super.key, required this.skuId});
  final int skuId;
  @override
  ConsumerState<DeliveryAvailabilitySection> createState() => _DeliveryAvailabilityState();
}

class _DeliveryAvailabilityState extends ConsumerState<DeliveryAvailabilitySection> {
  final pin = TextEditingController();

  @override
  void dispose() {
    pin.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final v = ref.watch(deliveryOptionsProvider(widget.skuId));
    return _Card(title: 'Delivery to your area', icon: Icons.local_shipping_rounded, child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Row(children: [
        Expanded(child: TextField(controller: pin, key: const Key('delivery-pin'), keyboardType: TextInputType.number, maxLength: 6,
            decoration: const InputDecoration(labelText: 'PIN code', counterText: '', isDense: true))),
        const SizedBox(width: 8),
        OutlinedButton(
          style: OutlinedButton.styleFrom(minimumSize: const Size(64, 44)),
          onPressed: () {
            final p = pin.text.trim();
            if (RegExp(r'^\d{6}$').hasMatch(p)) ref.read(deliveryPinProvider.notifier).set(p);
          },
          child: const Text('Check'),
        ),
      ]),
      v.when(
        loading: () => const Padding(padding: EdgeInsets.only(top: 10), child: LinearProgressIndicator()),
        error: (e, _) => Padding(padding: const EdgeInsets.only(top: 10), child: Text('$e', style: const TextStyle(color: DM.crit))),
        data: (d) => d == null ? const SizedBox.shrink() : Padding(padding: const EdgeInsets.only(top: 10), child: _DeliveryResult(d)),
      ),
    ]));
  }
}

class _DeliveryResult extends StatelessWidget {
  const _DeliveryResult(this.d);
  final Json d;
  @override
  Widget build(BuildContext context) {
    final sel = d['selected_origin'] as Json?;
    final (text, color) = switch (d['status'] as String) {
      'deliverable' => ('Delivers from ${sel!['origin_name']} · fee ${money(sel['fee'] as String?)}', DM.ok),
      'quote_only' => ('Ships from ${sel!['origin_name']} in ${_eta(sel)} · fee ${money(sel['fee'] as String?)}. ${sel['note']}', DM.amberInk),
      'out_of_stock' => ('Out of stock for delivery to this PIN', DM.crit),
      'restricted' => ('Cannot be shipped to your area: ${((d['restricted'] as List).first as Json)['reason']}', DM.crit),
      _ => ('Not available for delivery in your area yet', DM.ink2),
    };
    return Text(text, key: const Key('delivery-status'), style: TextStyle(color: color, fontWeight: FontWeight.w600));
  }

  static String _eta(Json o) {
    final e = (o['eta_days'] as List?)?.cast<int>();
    return e == null ? 'a few days' : '${e[0]}–${e[1]} days';
  }
}

/// "Browse by state or region": only regions with products recorded as originating there.
class RegionsScreen extends ConsumerWidget {
  const RegionsScreen({super.key});
  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final v = ref.watch(regionsProvider);
    return Scaffold(
      appBar: AppBar(title: const Text('Regional specialties')),
      body: v.when(
        loading: () => const Center(child: CircularProgressIndicator()),
        error: (e, _) => StateMessage.error(e, () => ref.invalidate(regionsProvider)),
        data: (rows) => rows.isEmpty
            ? const StateMessage(icon: Icons.map_rounded, title: 'No regional products yet')
            : ListView(padding: const EdgeInsets.all(16), children: [
                const Text('Products by where they come from. Delivery depends on your store and PIN.', style: TextStyle(color: DM.ink3)),
                const SizedBox(height: 8),
                for (final r in rows)
                  ListTile(
                    leading: const Icon(Icons.place_rounded, color: DM.blue),
                    title: Text(r['region_name'] as String? ?? r['region_code'] as String),
                    subtitle: Text('${r['product_count']} product${r['product_count'] == 1 ? '' : 's'}'),
                    trailing: const Icon(Icons.chevron_right_rounded),
                    onTap: () => context.push('/regions/${r['region_code']}'),
                  ),
              ]),
      ),
    );
  }
}

class RegionalProductsScreen extends ConsumerWidget {
  const RegionalProductsScreen({super.key, required this.region});
  final String region;
  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final v = ref.watch(regionalProductsProvider(region));
    return Scaffold(
      appBar: AppBar(title: Text('From ${v.valueOrNull?.firstOrNull?['origin']?['region_name'] ?? region}')),
      body: v.when(
        loading: () => const Center(child: CircularProgressIndicator()),
        error: (e, _) => StateMessage.error(e, () => ref.invalidate(regionalProductsProvider(region))),
        data: (rows) => rows.isEmpty
            ? const StateMessage(icon: Icons.inventory_2_rounded, title: 'Nothing from this region yet')
            : ListView.separated(
                padding: const EdgeInsets.all(16), itemCount: rows.length, separatorBuilder: (_, _) => const Divider(height: 1),
                itemBuilder: (_, i) {
                  final p = rows[i];
                  final o = p['origin'] as Json;
                  final skus = (p['skus'] as List).cast<Json>();
                  final from = skus.isEmpty ? null : skus.map((s) => num.parse(s['price'] as String)).reduce((a, b) => a < b ? a : b);
                  return ListTile(
                    title: Text(p['name'] as String, style: const TextStyle(fontWeight: FontWeight.w700)),
                    subtitle: Text([o['locality'], o['specialty']].whereType<String>().join(' · ')),
                    trailing: from == null ? null : Text('from ${money(from.toString())}'),
                    onTap: () => context.push('/product/${p['product_id']}'),
                  );
                }),
      ),
    );
  }
}

/// Home entry point for regional discovery (hidden when no product has a recorded origin).
class RegionalRail extends ConsumerWidget {
  const RegionalRail({super.key});
  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final rows = ref.watch(regionsProvider).valueOrNull ?? const [];
    if (rows.isEmpty) return const SizedBox.shrink();
    return Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      SectionHeader('Regional specialties', subtitle: 'Browse by state', action: 'View all', onAction: () => context.push('/regions')),
      SizedBox(height: 44, child: ListView.separated(
        scrollDirection: Axis.horizontal, padding: const EdgeInsets.symmetric(horizontal: 16), itemCount: rows.length,
        separatorBuilder: (_, _) => const SizedBox(width: 8),
        itemBuilder: (_, i) => ActionChip(label: Text(rows[i]['region_name'] as String),
            onPressed: () => context.push('/regions/${rows[i]['region_code']}')),
      )),
    ]);
  }
}
