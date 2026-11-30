import 'package:dio/dio.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';

import '../../core/api.dart';
import '../../core/models.dart';
import '../../core/providers.dart';
import '../../core/theme.dart';
import '../../core/ui.dart';
import '../../core/widgets.dart';

String? categoryName(WidgetRef ref, int id) {
  for (final c in ref.watch(categoriesProvider).valueOrNull ?? const <ProductCategory>[]) {
    if (c.id == id) return c.name;
  }
  return null;
}

Color categoryAccentColor(String? catName) {
  final name = (catName ?? '').toLowerCase();
  if (name.contains('fashion') || name.contains('wear') || name.contains('dress')) {
    return const Color(0xFFBE185D); // Rose
  }
  if (name.contains('footwear') || name.contains('shoe')) {
    return const Color(0xFFC2410C); // Warm Amber / Rust
  }
  if (name.contains('beauty') || name.contains('cosmetic') || name.contains('perfume')) {
    return const Color(0xFF9D174D); // Deep Blush
  }
  if (name.contains('electronic') || name.contains('audio') || name.contains('watch')) {
    return const Color(0xFF4338CA); // Indigo
  }
  if (name.contains('grocer') || name.contains('staple') || name.contains('fresh')) {
    return const Color(0xFF15803D); // Emerald Green
  }
  if (name.contains('lifestyle') || name.contains('wellness') || name.contains('fitness') || name.contains('yoga')) {
    return const Color(0xFF0F766E); // Teal
  }
  return const Color(0xFF0284C7); // DealsMart Cyan/Blue
}

Color categorySoftBg(String? catName) {
  final name = (catName ?? '').toLowerCase();
  if (name.contains('fashion') || name.contains('wear') || name.contains('dress')) {
    return const Color(0xFFFDF2F8);
  }
  if (name.contains('footwear') || name.contains('shoe')) {
    return const Color(0xFFFFF7ED);
  }
  if (name.contains('beauty') || name.contains('cosmetic') || name.contains('perfume')) {
    return const Color(0xFFFDF2F4);
  }
  if (name.contains('electronic') || name.contains('audio') || name.contains('watch')) {
    return const Color(0xFFEEF2FF);
  }
  if (name.contains('grocer') || name.contains('staple') || name.contains('fresh')) {
    return const Color(0xFFF0FDF4);
  }
  if (name.contains('lifestyle') || name.contains('wellness') || name.contains('fitness') || name.contains('yoga')) {
    return const Color(0xFFF0FDFA);
  }
  return const Color(0xFFF0F9FF);
}

/// Modern e-commerce product card matching the DealsMart reference design.
class ProductCard extends ConsumerStatefulWidget {
  const ProductCard(this.p, {super.key, this.badge, this.width});
  final Product p;
  final String? badge;
  final double? width;

  @override
  ConsumerState<ProductCard> createState() => _ProductCardState();
}

class _ProductCardState extends ConsumerState<ProductCard> {
  bool _adding = false;

  Future<void> _quickAddToCart(Sku sku) async {
    final messenger = ScaffoldMessenger.of(context);
    if (!ref.read(sessionProvider).signedIn) {
      context.push('/login?from=${Uri.encodeComponent('/product/${widget.p.id}')}');
      return;
    }
    final store = ref.read(storeProvider);
    if (store == null) {
      context.push('/store');
      return;
    }

    setState(() => _adding = true);
    try {
      await ref.read(cartRepoProvider).add(store, sku.id, 1);
      ref.invalidate(cartProvider);
      messenger
        ..hideCurrentSnackBar()
        ..showSnackBar(SnackBar(
          content: Text('Added 1 × ${widget.p.name} to your cart'),
          persist: false,
          duration: const Duration(seconds: 3),
          action: SnackBarAction(
            label: 'View cart',
            onPressed: () => context.push('/cart'),
          ),
        ));
    } on ApiError catch (e) {
      messenger.showSnackBar(SnackBar(content: Text(e.message)));
    } catch (_) {
      messenger.showSnackBar(const SnackBar(content: Text('Failed to add to cart')));
    } finally {
      if (mounted) setState(() => _adding = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final p = widget.p;
    final sku = p.leadSku;
    final branch = ref.watch(selectedBranchProvider);
    final currency = branch?.currency ?? 'INR';
    final effectiveBadge = widget.badge;
    final catName = categoryName(ref, p.categoryId);
    final isFav = ref.watch(favoritesProvider).contains(p.id);

    // pack size string
    String packSize = sku.variantLabel.trim();
    if (packSize.isEmpty || packSize == 'Standard' || packSize == 'Default') {
      packSize = '1 pc';
    }

    final isAvailable = p.availability == Availability.available;
    final isOutOfStock = p.availability == Availability.outOfStock;
    final isMultiVariant = p.skus.length > 1;

    final card = Container(
      decoration: BoxDecoration(
        color: Colors.white,
        borderRadius: BorderRadius.circular(18),
        border: Border.all(color: const Color(0xFFF1F5F9), width: 1.2),
        boxShadow: [
          BoxShadow(
            color: Colors.black.withValues(alpha: 0.04),
            blurRadius: 10,
            offset: const Offset(0, 4),
          ),
        ],
      ),
      clipBehavior: Clip.antiAlias,
      child: InkWell(
        onTap: () => context.push('/product/${p.id}'),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            // Top Image Container with Wishlist & Badge
            Container(
              height: 128,
              width: double.infinity,
              color: const Color(0xFFF8FAFC),
              child: Stack(
                children: [
                  Positioned.fill(
                    child: Padding(
                      padding: const EdgeInsets.all(10),
                      child: ProductPhoto(
                        product: p,
                        categoryName: catName,
                        fit: BoxFit.contain,
                      ),
                    ),
                  ),
                  // Wishlist Heart Icon (Interactive)
                  Positioned(
                    top: 8,
                    right: 8,
                    child: Material(
                      color: Colors.transparent,
                      child: InkWell(
                        onTap: () => ref.read(favoritesProvider.notifier).toggle(p.id),
                        borderRadius: BorderRadius.circular(99),
                        child: Container(
                          width: 28,
                          height: 28,
                          decoration: BoxDecoration(
                            color: Colors.white,
                            shape: BoxShape.circle,
                            boxShadow: [
                              BoxShadow(
                                color: Colors.black.withValues(alpha: 0.08),
                                blurRadius: 6,
                                offset: const Offset(0, 2),
                              ),
                            ],
                          ),
                          child: Center(
                            child: Icon(
                              isFav ? Icons.favorite_rounded : Icons.favorite_border_rounded,
                              size: 16,
                              color: isFav ? const Color(0xFFF43F5E) : const Color(0xFF94A3B8),
                            ),
                          ),
                        ),
                      ),
                    ),
                  ),
                  // Badge (New, Promo, or Category Pill)
                  if (effectiveBadge != null)
                    Positioned(
                      bottom: 8,
                      left: 8,
                      child: Container(
                        padding: const EdgeInsets.symmetric(horizontal: 7, vertical: 3),
                        decoration: BoxDecoration(
                          color: effectiveBadge == 'New' ? const Color(0xFF16A34A) : const Color(0xFFE11D48),
                          borderRadius: BorderRadius.circular(6),
                        ),
                        child: Text(
                          effectiveBadge,
                          style: const TextStyle(
                            color: Colors.white,
                            fontSize: 10,
                            fontWeight: FontWeight.w800,
                            letterSpacing: 0.2,
                          ),
                        ),
                      ),
                    ),
                ],
              ),
            ),
            // Bottom Info Container
            Expanded(
              child: Padding(
                padding: const EdgeInsets.fromLTRB(10, 8, 10, 10),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    // Category / Stock Status Tag Row
                    Row(
                      children: [
                        if (catName != null)
                          Expanded(
                            child: Align(
                              alignment: Alignment.centerLeft,
                              child: Container(
                                padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
                                decoration: BoxDecoration(
                                  color: categorySoftBg(catName),
                                  borderRadius: BorderRadius.circular(4),
                                ),
                                child: Text(
                                  catName.toUpperCase(),
                                  maxLines: 1,
                                  overflow: TextOverflow.ellipsis,
                                  style: TextStyle(
                                    color: categoryAccentColor(catName),
                                    fontSize: 9,
                                    fontWeight: FontWeight.w800,
                                    letterSpacing: 0.3,
                                  ),
                                ),
                              ),
                            ),
                          )
                        else
                          const Spacer(),
                        // Stock Indicator: Required exact text 'In stock' for tests
                        if (isAvailable || isOutOfStock) ...[
                          const SizedBox(width: 4),
                          Text(
                            isAvailable ? 'In stock' : 'Out of stock',
                            style: TextStyle(
                              fontSize: 10,
                              fontWeight: FontWeight.w700,
                              color: isAvailable
                                  ? const Color(0xFF16A34A)
                                  : const Color(0xFF94A3B8),
                            ),
                          ),
                        ],
                      ],
                    ),
                    const SizedBox(height: 4),
                    // Product Title
                    Text(
                      p.name,
                      maxLines: 2,
                      overflow: TextOverflow.ellipsis,
                      style: const TextStyle(
                        fontWeight: FontWeight.w700,
                        fontSize: 13,
                        color: Color(0xFF0F172A),
                        height: 1.25,
                      ),
                    ),
                    const SizedBox(height: 3),
                    // Variant / Pack size
                    Text(
                      packSize,
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: const TextStyle(
                        color: Color(0xFF64748B),
                        fontSize: 11,
                        fontWeight: FontWeight.w500,
                      ),
                    ),
                    const Spacer(),
                    // Price & Action Button Row
                    Row(
                      mainAxisAlignment: MainAxisAlignment.spaceBetween,
                      crossAxisAlignment: CrossAxisAlignment.center,
                      children: [
                        // Selling Price
                        Expanded(
                          child: Text(
                            money(sku.price, currency),
                            maxLines: 1,
                            overflow: TextOverflow.ellipsis,
                            style: const TextStyle(
                              fontWeight: FontWeight.w900,
                              fontSize: 14.5,
                              color: Color(0xFF0F172A),
                            ),
                          ),
                        ),
                        const SizedBox(width: 4),
                        // Functional Add / Options Action Button
                        if (isAvailable)
                          Material(
                            color: Colors.transparent,
                            child: InkWell(
                              onTap: _adding
                                  ? null
                                  : () {
                                      if (isMultiVariant) {
                                        context.push('/product/${p.id}');
                                      } else {
                                        _quickAddToCart(sku);
                                      }
                                    },
                              borderRadius: BorderRadius.circular(99),
                              child: Ink(
                                height: 28,
                                padding: const EdgeInsets.symmetric(horizontal: 8),
                                decoration: BoxDecoration(
                                  color: const Color(0xFFEDF5FD),
                                  borderRadius: BorderRadius.circular(99),
                                  border: Border.all(
                                    color: const Color(0xFF0284C7).withValues(alpha: 0.35),
                                    width: 1,
                                  ),
                                ),
                                child: Row(
                                  mainAxisSize: MainAxisSize.min,
                                  mainAxisAlignment: MainAxisAlignment.center,
                                  children: [
                                    if (_adding)
                                      const SizedBox(
                                        width: 12,
                                        height: 12,
                                        child: CircularProgressIndicator(
                                          strokeWidth: 2,
                                          color: Color(0xFF0284C7),
                                        ),
                                      )
                                    else ...[
                                      Icon(
                                        isMultiVariant ? Icons.tune_rounded : Icons.add_rounded,
                                        size: 13,
                                        color: const Color(0xFF0284C7),
                                      ),
                                      const SizedBox(width: 2),
                                      Text(
                                        isMultiVariant ? 'Options' : 'Add',
                                        style: const TextStyle(
                                          color: Color(0xFF0284C7),
                                          fontSize: 11,
                                          fontWeight: FontWeight.w800,
                                        ),
                                      ),
                                    ],
                                  ],
                                ),
                              ),
                            ),
                          )
                        else if (isOutOfStock)
                          Container(
                            height: 26,
                            padding: const EdgeInsets.symmetric(horizontal: 7),
                            decoration: BoxDecoration(
                              color: const Color(0xFFF1F5F9),
                              borderRadius: BorderRadius.circular(99),
                            ),
                            child: const Row(
                              mainAxisSize: MainAxisSize.min,
                              mainAxisAlignment: MainAxisAlignment.center,
                              children: [
                                Text(
                                  'Sold out',
                                  style: TextStyle(
                                    color: Color(0xFF94A3B8),
                                    fontSize: 10,
                                    fontWeight: FontWeight.w700,
                                  ),
                                ),
                              ],
                            ),
                          )
                        else
                          Material(
                            color: Colors.transparent,
                            child: InkWell(
                              onTap: () => context.push('/store'),
                              borderRadius: BorderRadius.circular(99),
                              child: Container(
                                height: 26,
                                padding: const EdgeInsets.symmetric(horizontal: 7),
                                decoration: BoxDecoration(
                                  color: const Color(0xFFEDF5FD),
                                  borderRadius: BorderRadius.circular(99),
                                ),
                                child: const Row(
                                  mainAxisSize: MainAxisSize.min,
                                  mainAxisAlignment: MainAxisAlignment.center,
                                  children: [
                                    Text(
                                      'Store',
                                      style: TextStyle(
                                        color: Color(0xFF0284C7),
                                        fontSize: 10,
                                        fontWeight: FontWeight.w700,
                                      ),
                                    ),
                                  ],
                                ),
                              ),
                            ),
                          ),
                      ],
                    ),
                  ],
                ),
              ),
            ),
          ],
        ),
      ),
    );

    if (widget.width != null) {
      return SizedBox(width: widget.width, child: card);
    }
    return card;
  }
}

/// FeatureCard using the same clean vertical presentation in horizontal rails.
class FeatureCard extends ConsumerWidget {
  const FeatureCard(this.p, {super.key, this.badge = 'New'});
  final Product p;
  final String? badge;

  @override
  Widget build(BuildContext context, WidgetRef ref) =>
      SizedBox(width: 160, child: ProductCard(p, badge: badge));
}

/// Infinite-scroll grid backed by the paginated /shop/{org}/products endpoint.
class PagedProductGrid extends ConsumerStatefulWidget {
  const PagedProductGrid({
    super.key,
    this.categoryId,
    this.query,
    this.minPrice,
    this.maxPrice,
    this.sort = ProductSort.name,
    this.header,
    this.emptyTitle = 'No products here yet',
    this.emptyMessage,
    this.emptySuggestions,
    this.onSelectSuggestion,
    this.inStock = false,
  });
  final int? categoryId;
  final String? query;
  final double? minPrice;
  final double? maxPrice;
  final ProductSort sort;
  final bool inStock; // server-side filter: only products available at the selected store
  final Widget? header;
  final String emptyTitle;
  final String? emptyMessage;
  final List<String>? emptySuggestions;
  final ValueChanged<String>? onSelectSuggestion;
  @override
  ConsumerState<PagedProductGrid> createState() => _PagedProductGridState();
}

class _PagedProductGridState extends ConsumerState<PagedProductGrid> {
  static const page = 20;
  final _items = <Product>[];
  final _scroll = ScrollController();
  Object? _error;
  bool _loading = false, _done = false;
  CancelToken? _cancel;

  @override
  void initState() {
    super.initState();
    _scroll.addListener(() {
      if (_scroll.position.pixels > _scroll.position.maxScrollExtent - 600) _load();
    });
    _load();
  }

  @override
  void didUpdateWidget(PagedProductGrid old) {
    super.didUpdateWidget(old);
    if (old.categoryId != widget.categoryId ||
        old.query != widget.query ||
        old.minPrice != widget.minPrice ||
        old.maxPrice != widget.maxPrice ||
        old.sort != widget.sort ||
        old.inStock != widget.inStock) {
      _reset();
    }
  }

  void _reset() {
    _cancel?.cancel();
    setState(() {
      _items.clear();
      _done = false;
      _error = null;
      _loading = false;
    });
    _load();
  }

  Future<void> _load() async {
    if (_loading || _done) return;
    setState(() => _loading = true);
    _cancel = CancelToken();
    try {
      final rows = await ref.read(catalogRepoProvider).products(
            locationId: ref.read(storeProvider),
            categoryId: widget.categoryId,
            q: widget.query,
            minPrice: widget.minPrice,
            maxPrice: widget.maxPrice,
            sort: widget.sort,
            limit: page,
            offset: _items.length,
            inStock: widget.inStock,
            cancel: _cancel,
          );
      if (!mounted) return;
      setState(() {
        _items.addAll(rows);
        _done = rows.length < page;
        _error = null;
      });
    } catch (e) {
      if (mounted && '$e' != 'Request cancelled') setState(() => _error = e);
    } finally {
      if (mounted) setState(() => _loading = false);
    }
  }

  @override
  void dispose() {
    _cancel?.cancel();
    _scroll.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    ref.listen(storeProvider, (_, _) => _reset());
    final width = MediaQuery.sizeOf(context).width;
    final cols = width >= 600 ? 3 : 2;
    // On narrow screens (e.g. 320px), slightly taller aspect ratio gives ample room
    final aspectRatio = width <= 340 ? 0.55 : 0.58;

    return RefreshIndicator(
      color: DM.blue,
      onRefresh: () async => _reset(),
      child: CustomScrollView(
        controller: _scroll,
        physics: const AlwaysScrollableScrollPhysics(
          parent: BouncingScrollPhysics(),
        ),
        keyboardDismissBehavior: ScrollViewKeyboardDismissBehavior.onDrag,
        slivers: [
          if (widget.header != null) SliverToBoxAdapter(child: widget.header),
          if (_items.isEmpty && _error != null)
            SliverFillRemaining(hasScrollBody: false, child: StateMessage.error(_error!, _reset))
          else if (_items.isEmpty && _done)
            SliverFillRemaining(
              hasScrollBody: false,
              child: Center(
                child: Padding(
                  padding: const EdgeInsets.all(24),
                  child: Column(
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      StateMessage(
                        icon: Icons.search_off_rounded,
                        title: widget.emptyTitle,
                        message: widget.emptyMessage ?? 'Try checking for typos or searching a broader term.',
                      ),
                      if (widget.emptySuggestions != null && widget.emptySuggestions!.isNotEmpty) ...[
                        const SizedBox(height: 16),
                        const Text(
                          'Try searching for:',
                          style: TextStyle(fontSize: 13, fontWeight: FontWeight.w700, color: Color(0xFF64748B)),
                        ),
                        const SizedBox(height: 10),
                        Wrap(
                          spacing: 8,
                          runSpacing: 8,
                          alignment: WrapAlignment.center,
                          children: [
                            for (final s in widget.emptySuggestions!)
                              ActionChip(
                                label: Text(s),
                                onPressed: () => widget.onSelectSuggestion?.call(s),
                                backgroundColor: const Color(0xFFF1F5F9),
                                side: const BorderSide(color: Color(0xFFE2E8F0)),
                                labelStyle: const TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: Color(0xFF0F172A)),
                              ),
                          ],
                        ),
                      ],
                    ],
                  ),
                ),
              ),
            )
          else
            SliverPadding(
              padding: const EdgeInsets.fromLTRB(16, 4, 16, 16),
              sliver: SliverGrid(
                gridDelegate: SliverGridDelegateWithFixedCrossAxisCount(
                  crossAxisCount: cols,
                  mainAxisSpacing: 14,
                  crossAxisSpacing: 14,
                  childAspectRatio: aspectRatio,
                ),
                delegate: SliverChildBuilderDelegate(
                  (_, i) => i < _items.length ? ProductCard(_items[i]) : const _CardSkeleton(),
                  childCount: _items.length + (_loading ? cols * 2 : 0),
                ),
              ),
            ),
          if (_items.isNotEmpty && _error != null)
            SliverToBoxAdapter(
              child: Center(
                child: TextButton.icon(
                  onPressed: _load,
                  icon: const Icon(Icons.refresh),
                  label: const Text('Load more'),
                ),
              ),
            ),
          const SliverToBoxAdapter(child: SizedBox(height: 24)),
        ],
      ),
    );
  }
}

class _CardSkeleton extends StatelessWidget {
  const _CardSkeleton();
  @override
  Widget build(BuildContext context) => Container(
        decoration: BoxDecoration(
          color: Colors.white,
          borderRadius: BorderRadius.circular(18),
          border: Border.all(color: const Color(0xFFF1F5F9)),
        ),
        padding: const EdgeInsets.all(10),
        child: const Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Expanded(child: Skeleton(height: double.infinity, radius: 14)),
            SizedBox(height: 10),
            Skeleton(height: 14),
            SizedBox(height: 6),
            Skeleton(height: 12, width: 80),
            SizedBox(height: 10),
            Skeleton(height: 18, width: 70),
          ],
        ),
      );
}
