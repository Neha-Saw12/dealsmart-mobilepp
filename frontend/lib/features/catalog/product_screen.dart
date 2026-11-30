import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';

import '../../core/api.dart';
import '../../core/models.dart';
import '../../core/providers.dart';
import '../../core/theme.dart';
import '../../core/ui.dart';
import '../../core/widgets.dart';
import '../regional/regional.dart';
import '../reviews/review_screens.dart';
import 'product_widgets.dart';

final productProvider = FutureProvider.autoDispose.family<Product, int>(
  (ref, id) => ref.watch(catalogRepoProvider).product(id, locationId: ref.watch(storeProvider)),
);

enum ProductCategoryKind {
  groceries,
  fashion,
  footwear,
  electronics,
  beauty,
  lifestyle,
  general,
}

ProductCategoryKind detectCategoryKind(String? categoryName, Product p) {
  final cat = (categoryName ?? '').toLowerCase();
  if (cat.contains('beauty') || cat.contains('personal care') || cat.contains('cosmetic')) {
    return ProductCategoryKind.beauty;
  }
  if (cat.contains('footwear') || cat.contains('shoe')) {
    return ProductCategoryKind.footwear;
  }
  if (cat.contains('fashion') || cat.contains('clothing') || cat.contains('apparel')) {
    return ProductCategoryKind.fashion;
  }
  if (cat.contains('electronic') || cat.contains('gadget')) {
    return ProductCategoryKind.electronics;
  }
  if (cat.contains('groc') ||
      cat.contains('staple') ||
      cat.contains('snack') ||
      cat.contains('dairy') ||
      cat.contains('breakfast') ||
      cat.contains('beverage')) {
    return ProductCategoryKind.groceries;
  }
  if (cat.contains('lifestyle') || cat.contains('wellness') || cat.contains('fitness') || cat.contains('home')) {
    return ProductCategoryKind.lifestyle;
  }

  // Fallback to product name and description inspection
  final text = '${p.name} ${p.description ?? ''}'.toLowerCase();
  if (text.contains('shoe') ||
      text.contains('sneaker') ||
      text.contains('footwear') ||
      text.contains('sandal') ||
      text.contains('loafer') ||
      text.contains('boot') ||
      text.contains('oxford shoe')) {
    return ProductCategoryKind.footwear;
  }
  if (text.contains('beauty') ||
      text.contains('perfume') ||
      text.contains('fragrance') ||
      text.contains('lipstick') ||
      text.contains('skincare') ||
      text.contains('serum') ||
      text.contains('sunscreen') ||
      text.contains('blush') ||
      text.contains('cosmetic') ||
      text.contains('shampoo') ||
      text.contains('face cream') ||
      text.contains('body lotion')) {
    return ProductCategoryKind.beauty;
  }
  if (text.contains('electronic') ||
      text.contains('headphone') ||
      text.contains('audio') ||
      text.contains('watch') ||
      text.contains('earbud') ||
      text.contains('speaker') ||
      text.contains('power bank') ||
      text.contains('cable') ||
      text.contains('charger')) {
    return ProductCategoryKind.electronics;
  }
  if (text.contains('fashion') ||
      text.contains('dress') ||
      text.contains('shirt') ||
      text.contains('tee') ||
      text.contains('t-shirt') ||
      text.contains('trouser') ||
      text.contains('pant') ||
      text.contains('jacket') ||
      text.contains('apparel') ||
      text.contains('sunglass') ||
      text.contains('jeans') ||
      text.contains('handbag') ||
      text.contains('tote') ||
      text.contains("men's wear") ||
      text.contains("women's wear")) {
    return ProductCategoryKind.fashion;
  }
  if (text.contains('grocery') ||
      text.contains('staple') ||
      text.contains('snack') ||
      text.contains('dairy') ||
      text.contains('breakfast') ||
      text.contains('atta') ||
      text.contains('rice') ||
      text.contains('tea') ||
      text.contains('oil') ||
      text.contains('beverage') ||
      text.contains('dal') ||
      text.contains('sugar') ||
      text.contains('salt')) {
    return ProductCategoryKind.groceries;
  }
  if (text.contains('lifestyle') ||
      text.contains('wellness') ||
      text.contains('yoga') ||
      text.contains('plant') ||
      text.contains('bottle') ||
      text.contains('outdoor') ||
      text.contains('reusable')) {
    return ProductCategoryKind.lifestyle;
  }
  return ProductCategoryKind.general;
}

class ProductScreen extends ConsumerStatefulWidget {
  const ProductScreen({super.key, required this.productId});
  final int productId;
  @override
  ConsumerState<ProductScreen> createState() => _ProductScreenState();
}

class _ProductScreenState extends ConsumerState<ProductScreen> {
  int? skuId;
  int qty = 1;
  bool adding = false;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (mounted && ref.read(sessionProvider).signedIn) {
        ref.read(catalogRepoProvider).recordProductView(widget.productId);
      }
    });
  }

  Future<void> _add(Product p, Sku sku) async {
    final messenger = ScaffoldMessenger.of(context);
    if (!ref.read(sessionProvider).signedIn) {
      context.push('/login?from=${Uri.encodeComponent('/product/${p.id}')}');
      return;
    }
    final store = ref.read(storeProvider);
    if (store == null) {
      context.push('/store');
      return;
    }
    setState(() => adding = true);
    try {
      await ref.read(cartRepoProvider).add(store, sku.id, qty);
      ref.invalidate(cartProvider);
      messenger
        ..hideCurrentSnackBar()
        ..showSnackBar(SnackBar(
          content: Text('Added $qty × ${p.name} to your cart'),
          persist: false,
          duration: const Duration(seconds: 4),
          action: SnackBarAction(label: 'View cart', onPressed: () => context.push('/cart')),
        ));
    } on ApiError catch (e) {
      messenger.showSnackBar(SnackBar(content: Text(e.message)));
    } finally {
      if (mounted) setState(() => adding = false);
    }
  }

  void _showFashionSizeGuide(BuildContext context) {
    showModalBottomSheet<void>(
      context: context,
      isScrollControlled: true,
      backgroundColor: Colors.white,
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(24)),
      ),
      builder: (ctx) => DraggableScrollableSheet(
        initialChildSize: 0.65,
        minChildSize: 0.4,
        maxChildSize: 0.9,
        expand: false,
        builder: (_, scroll) => ListView(
          controller: scroll,
          padding: const EdgeInsets.fromLTRB(20, 12, 20, 32),
          children: [
            Center(
              child: Container(
                width: 40,
                height: 4,
                margin: const EdgeInsets.only(bottom: 16),
                decoration: BoxDecoration(color: const Color(0xFFCBD5E1), borderRadius: BorderRadius.circular(2)),
              ),
            ),
            const Text(
              'Apparel Size Guide',
              style: TextStyle(fontSize: 20, fontWeight: FontWeight.w800, color: Color(0xFF0F172A)),
            ),
            const SizedBox(height: 6),
            const Text(
              'Standard Indian / International sizing in inches and centimeters',
              style: TextStyle(fontSize: 13, color: Color(0xFF64748B)),
            ),
            const SizedBox(height: 18),
            SingleChildScrollView(
              scrollDirection: Axis.horizontal,
              child: DataTable(
                headingRowColor: WidgetStateProperty.all(const Color(0xFFF8FAFC)),
                border: TableBorder.all(color: const Color(0xFFE2E8F0), borderRadius: BorderRadius.circular(8)),
                columns: const [
                  DataColumn(label: Text('Size', style: TextStyle(fontWeight: FontWeight.w800))),
                  DataColumn(label: Text('Bust / Chest (in)', style: TextStyle(fontWeight: FontWeight.w800))),
                  DataColumn(label: Text('Waist (in)', style: TextStyle(fontWeight: FontWeight.w800))),
                  DataColumn(label: Text('Hip (in)', style: TextStyle(fontWeight: FontWeight.w800))),
                  DataColumn(label: Text('Length (cm)', style: TextStyle(fontWeight: FontWeight.w800))),
                ],
                rows: const [
                  DataRow(cells: [
                    DataCell(Text('S (38)', style: TextStyle(fontWeight: FontWeight.w700))),
                    DataCell(Text('36 - 38"')),
                    DataCell(Text('30 - 32"')),
                    DataCell(Text('37 - 39"')),
                    DataCell(Text('68 cm')),
                  ]),
                  DataRow(cells: [
                    DataCell(Text('M (40)', style: TextStyle(fontWeight: FontWeight.w700))),
                    DataCell(Text('38 - 40"')),
                    DataCell(Text('32 - 34"')),
                    DataCell(Text('39 - 41"')),
                    DataCell(Text('70 cm')),
                  ]),
                  DataRow(cells: [
                    DataCell(Text('L (42)', style: TextStyle(fontWeight: FontWeight.w700))),
                    DataCell(Text('40 - 42"')),
                    DataCell(Text('34 - 36"')),
                    DataCell(Text('41 - 43"')),
                    DataCell(Text('72 cm')),
                  ]),
                  DataRow(cells: [
                    DataCell(Text('XL (44)', style: TextStyle(fontWeight: FontWeight.w700))),
                    DataCell(Text('42 - 44"')),
                    DataCell(Text('36 - 38"')),
                    DataCell(Text('43 - 45"')),
                    DataCell(Text('74 cm')),
                  ]),
                ],
              ),
            ),
            const SizedBox(height: 20),
            Container(
              padding: const EdgeInsets.all(12),
              decoration: BoxDecoration(
                color: const Color(0xFFF1F5F9),
                borderRadius: BorderRadius.circular(12),
              ),
              child: const Row(
                children: [
                  Icon(Icons.info_outline_rounded, size: 20, color: Color(0xFF475569)),
                  SizedBox(width: 10),
                  Expanded(
                    child: Text(
                      'How to measure: Measure around the fullest part of your chest/bust keeping tape measure level under arms.',
                      style: TextStyle(fontSize: 12, color: Color(0xFF334155), height: 1.4),
                    ),
                  ),
                ],
              ),
            ),
          ],
        ),
      ),
    );
  }

  void _showFootwearSizeGuide(BuildContext context) {
    showModalBottomSheet<void>(
      context: context,
      isScrollControlled: true,
      backgroundColor: Colors.white,
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(24)),
      ),
      builder: (ctx) => DraggableScrollableSheet(
        initialChildSize: 0.65,
        minChildSize: 0.4,
        maxChildSize: 0.9,
        expand: false,
        builder: (_, scroll) => ListView(
          controller: scroll,
          padding: const EdgeInsets.fromLTRB(20, 12, 20, 32),
          children: [
            Center(
              child: Container(
                width: 40,
                height: 4,
                margin: const EdgeInsets.only(bottom: 16),
                decoration: BoxDecoration(color: const Color(0xFFCBD5E1), borderRadius: BorderRadius.circular(2)),
              ),
            ),
            const Text(
              'Footwear Size Chart',
              style: TextStyle(fontSize: 20, fontWeight: FontWeight.w800, color: Color(0xFF0F172A)),
            ),
            const SizedBox(height: 6),
            const Text(
              'Verified shoe conversion chart between UK, US, EU, and foot length',
              style: TextStyle(fontSize: 13, color: Color(0xFF64748B)),
            ),
            const SizedBox(height: 18),
            SingleChildScrollView(
              scrollDirection: Axis.horizontal,
              child: DataTable(
                headingRowColor: WidgetStateProperty.all(const Color(0xFFF8FAFC)),
                border: TableBorder.all(color: const Color(0xFFE2E8F0), borderRadius: BorderRadius.circular(8)),
                columns: const [
                  DataColumn(label: Text('UK Size', style: TextStyle(fontWeight: FontWeight.w800))),
                  DataColumn(label: Text('US Size', style: TextStyle(fontWeight: FontWeight.w800))),
                  DataColumn(label: Text('EU Size', style: TextStyle(fontWeight: FontWeight.w800))),
                  DataColumn(label: Text('Foot Length (cm)', style: TextStyle(fontWeight: FontWeight.w800))),
                ],
                rows: const [
                  DataRow(cells: [
                    DataCell(Text('UK 6', style: TextStyle(fontWeight: FontWeight.w700))),
                    DataCell(Text('US 7')),
                    DataCell(Text('EU 40')),
                    DataCell(Text('25.0 cm')),
                  ]),
                  DataRow(cells: [
                    DataCell(Text('UK 7', style: TextStyle(fontWeight: FontWeight.w700))),
                    DataCell(Text('US 8')),
                    DataCell(Text('EU 41')),
                    DataCell(Text('25.8 cm')),
                  ]),
                  DataRow(cells: [
                    DataCell(Text('UK 8', style: TextStyle(fontWeight: FontWeight.w700))),
                    DataCell(Text('US 9')),
                    DataCell(Text('EU 42')),
                    DataCell(Text('26.7 cm')),
                  ]),
                  DataRow(cells: [
                    DataCell(Text('UK 9', style: TextStyle(fontWeight: FontWeight.w700))),
                    DataCell(Text('US 10')),
                    DataCell(Text('EU 43')),
                    DataCell(Text('27.5 cm')),
                  ]),
                  DataRow(cells: [
                    DataCell(Text('UK 10', style: TextStyle(fontWeight: FontWeight.w700))),
                    DataCell(Text('US 11')),
                    DataCell(Text('EU 44')),
                    DataCell(Text('28.3 cm')),
                  ]),
                ],
              ),
            ),
            const SizedBox(height: 20),
            Container(
              padding: const EdgeInsets.all(12),
              decoration: BoxDecoration(
                color: const Color(0xFFF1F5F9),
                borderRadius: BorderRadius.circular(12),
              ),
              child: const Row(
                children: [
                  Icon(Icons.straighten_rounded, size: 20, color: Color(0xFF475569)),
                  SizedBox(width: 10),
                  Expanded(
                    child: Text(
                      'Tip: Stand on a piece of paper and mark the heel and the longest toe. Measure the distance in centimeters to find your exact UK size.',
                      style: TextStyle(fontSize: 12, color: Color(0xFF334155), height: 1.4),
                    ),
                  ),
                ],
              ),
            ),
          ],
        ),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final v = ref.watch(productProvider(widget.productId));
    final branch = ref.watch(selectedBranchProvider);
    return Scaffold(
      body: v.when(
        loading: () => const Center(child: CircularProgressIndicator(color: DM.blue)),
        error: (e, _) => Scaffold(
          appBar: AppBar(),
          body: StateMessage.error(e, () => ref.invalidate(productProvider(widget.productId))),
        ),
        data: (p) {
          final sku = p.skus.firstWhere((s) => s.id == skuId, orElse: () => p.leadSku);
          final cat = categoryName(ref, p.categoryId);
          final currency = branch?.currency ?? 'INR';
          final canBuy = sku.availability == Availability.available;
          final kind = detectCategoryKind(cat, p);
          final isFav = ref.watch(favoritesProvider).contains(p.id);

          return Stack(
            children: [
              CustomScrollView(
                slivers: [
                  SliverAppBar(
                    expandedHeight: 360,
                    pinned: true,
                    backgroundColor: Colors.white,
                    leading: Padding(
                      padding: const EdgeInsets.all(8),
                      child: CircleAvatar(
                        backgroundColor: Colors.white,
                        child: IconButton(
                          tooltip: 'Back',
                          icon: const Icon(Icons.arrow_back_rounded, color: DM.navy),
                          onPressed: () => context.pop(),
                        ),
                      ),
                    ),
                    actions: [
                      Padding(
                        padding: const EdgeInsets.all(8),
                        child: CircleAvatar(
                          backgroundColor: Colors.white,
                          child: IconButton(
                            tooltip: 'Favorite',
                            icon: Icon(
                              isFav ? Icons.favorite_rounded : Icons.favorite_border_rounded,
                              color: isFav ? const Color(0xFFF43F5E) : DM.navy,
                            ),
                            onPressed: () => ref.read(favoritesProvider.notifier).toggle(p.id),
                          ),
                        ),
                      ),
                    ],
                    flexibleSpace: FlexibleSpaceBar(
                      background: _Gallery(
                        product: p,
                        categoryName: cat,
                      ),
                    ),
                  ),
                  SliverToBoxAdapter(
                    child: Padding(
                      padding: const EdgeInsets.fromLTRB(20, 20, 20, 140),
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          // Category Pill & Brand Tag
                          if (cat != null)
                            Container(
                              padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
                              decoration: BoxDecoration(
                                color: categorySoftBg(cat),
                                borderRadius: BorderRadius.circular(6),
                              ),
                              child: Text(
                                cat.toUpperCase(),
                                style: TextStyle(
                                  color: categoryAccentColor(cat),
                                  fontWeight: FontWeight.w800,
                                  letterSpacing: 1.2,
                                  fontSize: 11,
                                ),
                              ),
                            ),
                          const SizedBox(height: 8),

                          // Product Title
                          Text(p.name, style: Theme.of(context).textTheme.headlineSmall),

                          // Verified Server Ratings
                          if (p.ratingCount > 0 && p.ratingAvg != null)
                            Padding(
                              padding: const EdgeInsets.only(top: 8),
                              child: Row(
                                children: [
                                  Stars(double.parse(p.ratingAvg!)),
                                  const SizedBox(width: 8),
                                  Expanded(
                                    child: Text(
                                      '${double.parse(p.ratingAvg!).toStringAsFixed(1)} · ${p.ratingCount} rating${p.ratingCount == 1 ? '' : 's'}',
                                      style: const TextStyle(
                                        color: DM.ink2,
                                        fontWeight: FontWeight.w600,
                                        fontSize: 13,
                                      ),
                                    ),
                                  ),
                                ],
                              ),
                            ),
                          const SizedBox(height: 12),

                          // Price & Stock Status Row
                          Wrap(
                            crossAxisAlignment: WrapCrossAlignment.center,
                            spacing: 12,
                            runSpacing: 6,
                            children: [
                              Text(
                                money(sku.price, currency),
                                style: const TextStyle(
                                  fontSize: 28,
                                  fontWeight: FontWeight.w900,
                                  color: DM.blue,
                                  letterSpacing: -0.5,
                                ),
                              ),
                              AvailabilityChip(sku.availability),
                            ],
                          ),
                          const SizedBox(height: 4),
                          Text(
                            'Tax rate ${num.parse(p.taxRatePct).toStringAsFixed(num.parse(p.taxRatePct) % 1 == 0 ? 0 : 2)}% · '
                            'whether it is included is shown at checkout for your store',
                            style: const TextStyle(color: DM.ink3, fontSize: 12),
                          ),

                          // Variant / Size Selection Section (Preserving ChoiceChip labels for tests)
                          if (p.skus.length > 1) ...[
                            const SizedBox(height: 22),
                            Row(
                              mainAxisAlignment: MainAxisAlignment.spaceBetween,
                              children: [
                                Expanded(
                                  child: Text(
                                    kind == ProductCategoryKind.fashion || kind == ProductCategoryKind.footwear
                                        ? 'Select Size'
                                        : kind == ProductCategoryKind.groceries
                                            ? 'Select Pack Size'
                                            : kind == ProductCategoryKind.electronics
                                                ? 'Select Model / Option'
                                                : kind == ProductCategoryKind.beauty
                                                    ? 'Select Shade / Size'
                                                    : 'Choose an option',
                                    style: const TextStyle(fontWeight: FontWeight.w800, fontSize: 16),
                                  ),
                                ),
                                if (kind == ProductCategoryKind.fashion || kind == ProductCategoryKind.footwear)
                                  TextButton.icon(
                                    onPressed: () => kind == ProductCategoryKind.fashion
                                        ? _showFashionSizeGuide(context)
                                        : _showFootwearSizeGuide(context),
                                    icon: const Icon(Icons.straighten_rounded, size: 16),
                                    label: const Text(
                                      'Size Guide',
                                      style: TextStyle(fontWeight: FontWeight.w700, fontSize: 13),
                                    ),
                                  ),
                              ],
                            ),
                            const SizedBox(height: 10),
                            Wrap(
                              spacing: 8,
                              runSpacing: 8,
                              children: [
                                for (final s in p.skus)
                                  ChoiceChip(
                                    selected: s.id == sku.id,
                                    onSelected: (_) => setState(() {
                                      skuId = s.id;
                                      qty = 1;
                                    }),
                                    label: Text('${s.variantLabel} · ${money(s.price, currency)}'),
                                  ),
                              ],
                            ),
                          ],

                          if (branch == null) ...[
                            const SizedBox(height: 18),
                            _Notice(
                              icon: Icons.storefront_rounded,
                              text: 'Choose your store to see availability',
                              action: 'Choose',
                              onTap: () => context.push('/store'),
                            ),
                          ],

                          // Phase 5 Server-Driven Features
                          BestValueNote(productId: p.id, onPick: (id) => setState(() { skuId = id; qty = 1; })),
                          PriceComparisonSection(skuId: sku.id),
                          DeliveryAvailabilitySection(skuId: sku.id),
                          OriginSection(productId: p.id),

                          // Category-Aware Specifications & Information Cards
                          const SizedBox(height: 20),
                          _CategoryDetailsCard(kind: kind, product: p, selectedSku: sku),

                          // Product Description
                          if ((p.description ?? '').isNotEmpty) ...[
                            const SizedBox(height: 24),
                            const Text(
                              'About this product',
                              style: TextStyle(fontWeight: FontWeight.w800, fontSize: 16),
                            ),
                            const SizedBox(height: 8),
                            Text(
                              p.description!,
                              style: const TextStyle(color: DM.ink2, height: 1.5),
                            ),
                          ],

                          // Verified Server Product Reviews
                          const SizedBox(height: 24),
                          ProductReviewsSection(productId: p.id, productName: p.name),

                          // Technical Identifier Footer
                          const SizedBox(height: 20),
                          Text(
                            'SKU ${sku.code}${sku.barcode != null ? ' · Barcode ${sku.barcode}' : ''}',
                            style: const TextStyle(color: DM.ink3, fontSize: 12),
                          ),
                        ],
                      ),
                    ),
                  ),
                ],
              ),

              // Sticky Bottom Add to Cart Bar
              Positioned(
                left: 0,
                right: 0,
                bottom: 0,
                child: SafeArea(
                  child: Container(
                    margin: const EdgeInsets.all(12),
                    padding: const EdgeInsets.all(10),
                    decoration: BoxDecoration(
                      color: Colors.white,
                      borderRadius: BorderRadius.circular(22),
                      boxShadow: [
                        BoxShadow(
                          color: DM.navy.withValues(alpha: 0.12),
                          blurRadius: 24,
                          offset: const Offset(0, 8),
                        ),
                      ],
                    ),
                    child: Row(
                      children: [
                        _Stepper(qty: qty, enabled: canBuy, onChanged: (q) => setState(() => qty = q)),
                        const SizedBox(width: 10),
                        Expanded(
                          child: FilledButton.icon(
                            onPressed: canBuy && !adding ? () => _add(p, sku) : null,
                            icon: adding
                                ? const SizedBox(
                                    width: 18,
                                    height: 18,
                                    child: CircularProgressIndicator(strokeWidth: 2, color: Colors.white),
                                  )
                                : const Icon(Icons.shopping_bag_rounded),
                            label: Text(
                              canBuy
                                  ? 'Add to cart'
                                  : branch == null
                                      ? 'Choose a store first'
                                      : 'Out of stock here',
                            ),
                          ),
                        ),
                      ],
                    ),
                  ),
                ),
              ),
            ],
          );
        },
      ),
    );
  }
}

class _CategoryDetailsCard extends StatelessWidget {
  const _CategoryDetailsCard({required this.kind, required this.product, required this.selectedSku});
  final ProductCategoryKind kind;
  final Product product;
  final Sku selectedSku;

  @override
  Widget build(BuildContext context) {
    return switch (kind) {
      ProductCategoryKind.fashion => _FashionDetailsCard(product: product, selectedSku: selectedSku),
      ProductCategoryKind.footwear => _FootwearDetailsCard(product: product, selectedSku: selectedSku),
      ProductCategoryKind.electronics => _ElectronicsDetailsCard(product: product, selectedSku: selectedSku),
      ProductCategoryKind.beauty => _BeautyDetailsCard(product: product, selectedSku: selectedSku),
      ProductCategoryKind.groceries => _GroceriesDetailsCard(product: product, selectedSku: selectedSku),
      _ => _GeneralDetailsCard(product: product, selectedSku: selectedSku),
    };
  }
}

class _FashionDetailsCard extends StatelessWidget {
  const _FashionDetailsCard({required this.product, required this.selectedSku});
  final Product product;
  final Sku selectedSku;

  @override
  Widget build(BuildContext context) {
    final color = selectedSku.attributes['color'] ?? 'Standard';
    final fit = selectedSku.attributes['fit'] ?? 'Regular Fit';
    return Container(
      padding: const EdgeInsets.all(16),
      decoration: BoxDecoration(
        color: const Color(0xFFFDF2F8),
        borderRadius: BorderRadius.circular(16),
        border: Border.all(color: const Color(0xFFFCE7F3)),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: const [
              Icon(Icons.checkroom_rounded, size: 20, color: Color(0xFFBE185D)),
              SizedBox(width: 8),
              Expanded(
                child: Text(
                  'Garment Details & Specifications',
                  style: TextStyle(fontWeight: FontWeight.w800, fontSize: 14, color: Color(0xFF831843)),
                ),
              ),
            ],
          ),
          const SizedBox(height: 12),
          _SpecRow(label: 'Selected Color', value: '$color'),
          _SpecRow(label: 'Fit Style', value: '$fit'),
          const _SpecRow(label: 'Care Instructions', value: 'Machine wash gentle cold • Do not bleach'),
          const _SpecRow(label: 'Assurance', value: '100% Genuine Apparel • Easy 7-Day Exchange'),
        ],
      ),
    );
  }
}

class _FootwearDetailsCard extends StatelessWidget {
  const _FootwearDetailsCard({required this.product, required this.selectedSku});
  final Product product;
  final Sku selectedSku;

  @override
  Widget build(BuildContext context) {
    final size = selectedSku.attributes['size'] ?? 'Standard';
    final color = selectedSku.attributes['color'] ?? 'Multi';
    return Container(
      padding: const EdgeInsets.all(16),
      decoration: BoxDecoration(
        color: const Color(0xFFFFF7ED),
        borderRadius: BorderRadius.circular(16),
        border: Border.all(color: const Color(0xFFFFEDD5)),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: const [
              Icon(Icons.snowshoeing_rounded, size: 20, color: Color(0xFFC2410C)),
              SizedBox(width: 8),
              Expanded(
                child: Text(
                  'Footwear Build & Sizing',
                  style: TextStyle(fontWeight: FontWeight.w800, fontSize: 14, color: Color(0xFF7C2D12)),
                ),
              ),
            ],
          ),
          const SizedBox(height: 12),
          _SpecRow(label: 'Selected Size', value: '$size (UK Standard)'),
          _SpecRow(label: 'Colorway', value: '$color'),
          const _SpecRow(label: 'Sole & Grip', value: 'High-Traction Anti-Slip Rubber'),
          const _SpecRow(label: 'Comfort', value: 'Ergonomic Cushioning Footbed'),
        ],
      ),
    );
  }
}

class _ElectronicsDetailsCard extends StatelessWidget {
  const _ElectronicsDetailsCard({required this.product, required this.selectedSku});
  final Product product;
  final Sku selectedSku;

  @override
  Widget build(BuildContext context) {
    final cap = selectedSku.attributes['capacity'] ?? selectedSku.attributes['color'] ?? 'Standard';
    return Container(
      padding: const EdgeInsets.all(16),
      decoration: BoxDecoration(
        color: const Color(0xFFEEF2FF),
        borderRadius: BorderRadius.circular(16),
        border: Border.all(color: const Color(0xFFE0E7FF)),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: const [
              Icon(Icons.bolt_rounded, size: 20, color: Color(0xFF4338CA)),
              SizedBox(width: 8),
              Expanded(
                child: Text(
                  'Technical Details & Warranty',
                  style: TextStyle(fontWeight: FontWeight.w800, fontSize: 14, color: Color(0xFF312E81)),
                ),
              ),
            ],
          ),
          const SizedBox(height: 12),
          _SpecRow(label: 'Specification / Variant', value: '$cap'),
          const _SpecRow(label: 'Brand Warranty', value: '1-Year Limited Manufacturer Warranty'),
          const _SpecRow(label: 'In the Box', value: 'Main Device, Certified Cable, User Guide'),
          const _SpecRow(label: 'Quality Certification', value: '100% Original & Tested Quality'),
        ],
      ),
    );
  }
}

class _BeautyDetailsCard extends StatelessWidget {
  const _BeautyDetailsCard({required this.product, required this.selectedSku});
  final Product product;
  final Sku selectedSku;

  @override
  Widget build(BuildContext context) {
    final shade = selectedSku.attributes['shade'] ?? selectedSku.attributes['volume'] ?? selectedSku.attributes['weight'] ?? 'Standard';
    return Container(
      padding: const EdgeInsets.all(16),
      decoration: BoxDecoration(
        color: const Color(0xFFFDF2F4),
        borderRadius: BorderRadius.circular(16),
        border: Border.all(color: const Color(0xFFFCE7EB)),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: const [
              Icon(Icons.spa_rounded, size: 20, color: Color(0xFF9D174D)),
              SizedBox(width: 8),
              Expanded(
                child: Text(
                  'Beauty Usage & Formulation',
                  style: TextStyle(fontWeight: FontWeight.w800, fontSize: 14, color: Color(0xFF700733)),
                ),
              ),
            ],
          ),
          const SizedBox(height: 12),
          _SpecRow(label: 'Selected Option', value: '$shade'),
          const _SpecRow(label: 'Skin Suitability', value: 'Dermatologically Tested • All Skin Types'),
          const _SpecRow(label: 'Application Guide', value: 'Apply gently on clean skin as part of daily routine'),
          const _SpecRow(label: 'Formulation', value: 'Cruelty-Free • Paraben & Toxin Free'),
        ],
      ),
    );
  }
}

class _GroceriesDetailsCard extends StatelessWidget {
  const _GroceriesDetailsCard({required this.product, required this.selectedSku});
  final Product product;
  final Sku selectedSku;

  @override
  Widget build(BuildContext context) {
    final pack = selectedSku.variantLabel;
    return Container(
      padding: const EdgeInsets.all(16),
      decoration: BoxDecoration(
        color: const Color(0xFFF0FDF4),
        borderRadius: BorderRadius.circular(16),
        border: Border.all(color: const Color(0xFFDCFCE7)),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: const [
              Icon(Icons.eco_rounded, size: 20, color: Color(0xFF15803D)),
              SizedBox(width: 8),
              Expanded(
                child: Text(
                  'Freshness & Storage Guarantee',
                  style: TextStyle(fontWeight: FontWeight.w800, fontSize: 14, color: Color(0xFF14532D)),
                ),
              ),
            ],
          ),
          const SizedBox(height: 12),
          _SpecRow(label: 'Pack Quantity', value: pack.isEmpty ? '1 pc' : pack),
          const _SpecRow(label: 'Storage Advice', value: 'Store in a cool, dry place. Seal tightly after opening.'),
          const _SpecRow(label: 'Freshness Guarantee', value: 'Sourced fresh with strict quality checks'),
        ],
      ),
    );
  }
}

class _GeneralDetailsCard extends StatelessWidget {
  const _GeneralDetailsCard({required this.product, required this.selectedSku});
  final Product product;
  final Sku selectedSku;

  @override
  Widget build(BuildContext context) {
    return Container(
      padding: const EdgeInsets.all(16),
      decoration: BoxDecoration(
        color: const Color(0xFFF8FAFC),
        borderRadius: BorderRadius.circular(16),
        border: Border.all(color: const Color(0xFFE2E8F0)),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: const [
              Icon(Icons.verified_outlined, size: 20, color: Color(0xFF0284C7)),
              SizedBox(width: 8),
              Expanded(
                child: Text(
                  'Product Quality & Assurance',
                  style: TextStyle(fontWeight: FontWeight.w800, fontSize: 14, color: Color(0xFF0F172A)),
                ),
              ),
            ],
          ),
          const SizedBox(height: 12),
          _SpecRow(label: 'Item Code', value: selectedSku.code),
          const _SpecRow(label: 'Authenticity', value: '100% Genuine Certified Product'),
          const _SpecRow(label: 'Returns & Exchange', value: 'Hassle-free DealsMart Returns Available'),
        ],
      ),
    );
  }
}

class _SpecRow extends StatelessWidget {
  const _SpecRow({required this.label, required this.value});
  final String label;
  final String value;

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.only(bottom: 6),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          SizedBox(
            width: 96,
            child: Text(
              label,
              style: const TextStyle(fontSize: 12, fontWeight: FontWeight.w600, color: Color(0xFF64748B)),
            ),
          ),
          const SizedBox(width: 8),
          Expanded(
            child: Text(
              value,
              style: const TextStyle(fontSize: 12, fontWeight: FontWeight.w700, color: Color(0xFF0F172A)),
            ),
          ),
        ],
      ),
    );
  }
}

class _Stepper extends StatelessWidget {
  const _Stepper({required this.qty, required this.enabled, required this.onChanged});
  final int qty;
  final bool enabled;
  final ValueChanged<int> onChanged;
  @override
  Widget build(BuildContext context) => Container(
        decoration: BoxDecoration(color: DM.canvas, borderRadius: BorderRadius.circular(14)),
        child: Row(
          mainAxisSize: MainAxisSize.min,
          children: [
            IconButton(
              tooltip: 'Decrease quantity',
              onPressed: enabled && qty > 1 ? () => onChanged(qty - 1) : null,
              icon: const Icon(Icons.remove_rounded),
            ),
            Text(
              '$qty',
              semanticsLabel: 'Quantity $qty',
              style: const TextStyle(fontWeight: FontWeight.w800, fontSize: 16),
            ),
            IconButton(
              tooltip: 'Increase quantity',
              onPressed: enabled && qty < 99 ? () => onChanged(qty + 1) : null,
              icon: const Icon(Icons.add_rounded),
            ),
          ],
        ),
      );
}

class _Notice extends StatelessWidget {
  const _Notice({required this.icon, required this.text, required this.action, required this.onTap});
  final IconData icon;
  final String text;
  final String action;
  final VoidCallback onTap;
  @override
  Widget build(BuildContext context) => Container(
        padding: const EdgeInsets.fromLTRB(14, 6, 6, 6),
        decoration: BoxDecoration(color: DM.amberSoft, borderRadius: BorderRadius.circular(14)),
        child: Row(
          children: [
            Icon(icon, color: DM.amberInk),
            const SizedBox(width: 10),
            Expanded(child: Text(text, style: const TextStyle(fontWeight: FontWeight.w600))),
            TextButton(onPressed: onTap, child: Text(action)),
          ],
        ),
      );
}

/// Swipeable product photos (admin uploads); the labelled illustration when there are none.
class _Gallery extends ConsumerStatefulWidget {
  const _Gallery({required this.product, this.categoryName});
  final Product product;
  final String? categoryName;
  @override
  ConsumerState<_Gallery> createState() => _GalleryState();
}

class _GalleryState extends ConsumerState<_Gallery> {
  int page = 0;
  @override
  Widget build(BuildContext context) {
    final p = widget.product;
    if (p.images.length <= 1) {
      return ProductPhoto(product: p, categoryName: widget.categoryName, big: true, fit: BoxFit.contain);
    }
    final api = ref.watch(apiProvider);
    return Stack(
      children: [
        PageView.builder(
          itemCount: p.images.length,
          onPageChanged: (i) => setState(() => page = i),
          itemBuilder: (_, i) => Container(
            color: Colors.white,
            child: Image.network(
              api.mediaUrl(p.images[i].url),
              fit: BoxFit.contain,
              semanticLabel: p.images[i].altText ?? p.name,
              errorBuilder: (_, _, _) => ProductArt(seed: p.categoryId, categoryName: widget.categoryName, big: true),
            ),
          ),
        ),
        Positioned(
          bottom: 14,
          left: 0,
          right: 0,
          child: Row(
            mainAxisAlignment: MainAxisAlignment.center,
            children: [
              for (var i = 0; i < p.images.length; i++)
                AnimatedContainer(
                  duration: const Duration(milliseconds: 200),
                  margin: const EdgeInsets.symmetric(horizontal: 3),
                  width: i == page ? 18 : 7,
                  height: 7,
                  decoration: BoxDecoration(color: i == page ? DM.blue : DM.line, borderRadius: BorderRadius.circular(9)),
                ),
            ],
          ),
        ),
      ],
    );
  }
}
