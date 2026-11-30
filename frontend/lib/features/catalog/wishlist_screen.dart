import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';

import '../../core/api.dart';
import '../../core/models.dart';
import '../../core/providers.dart';
import '../../core/theme.dart';
import 'product_widgets.dart';

final wishlistProductsProvider = FutureProvider.autoDispose<List<Product>>((ref) async {
  final favIds = ref.watch(favoritesProvider);
  if (favIds.isEmpty) return const <Product>[];
  final branch = ref.watch(selectedBranchProvider);
  final repo = ref.watch(catalogRepoProvider);
  return repo.products(locationId: branch?.id, ids: favIds, limit: 100);
});

class WishlistScreen extends ConsumerStatefulWidget {
  const WishlistScreen({super.key});

  @override
  ConsumerState<WishlistScreen> createState() => _WishlistScreenState();
}

class _WishlistScreenState extends ConsumerState<WishlistScreen> {
  bool _onlyInStock = false;
  bool _movingAll = false;

  Future<void> _moveAllInStockToCart(List<Product> products) async {
    final inStock = products.where((p) => p.availability == Availability.available).toList();
    if (inStock.isEmpty) return;

    final branch = ref.read(selectedBranchProvider);
    if (branch == null) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('Please select a store to add items to cart')),
      );
      return;
    }

    setState(() => _movingAll = true);
    int added = 0;
    try {
      final cartRepo = ref.read(cartRepoProvider);
      for (final p in inStock) {
        final availableSku = p.skus.firstWhere(
          (s) => s.availability == Availability.available,
          orElse: () => p.leadSku,
        );
        try {
          await cartRepo.add(branch.id, availableSku.id, 1);
          added++;
        } catch (_) {}
      }
      ref.invalidate(cartProvider);
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: Text(added > 0 ? 'Added $added item(s) to your cart' : 'Items could not be added'),
            behavior: SnackBarBehavior.floating,
            action: SnackBarAction(
              label: 'View Cart',
              textColor: DM.amber,
              onPressed: () => context.push('/cart'),
            ),
          ),
        );
      }
    } finally {
      if (mounted) setState(() => _movingAll = false);
    }
  }

  void _confirmClearAll() {
    showDialog(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text('Clear Wishlist?'),
        content: const Text('Are you sure you want to remove all saved items from your wishlist?'),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(ctx),
            child: const Text('Cancel'),
          ),
          FilledButton(
            style: FilledButton.styleFrom(backgroundColor: DM.crit),
            onPressed: () {
              Navigator.pop(ctx);
              final ids = Set<int>.from(ref.read(favoritesProvider));
              for (final id in ids) {
                ref.read(favoritesProvider.notifier).toggle(id);
              }
            },
            child: const Text('Clear All'),
          ),
        ],
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final favIds = ref.watch(favoritesProvider);
    final cartCount = ref.watch(cartProvider).valueOrNull?.count ?? 0;
    final branch = ref.watch(selectedBranchProvider);
    final prodsAsync = ref.watch(wishlistProductsProvider);

    return Scaffold(
      backgroundColor: const Color(0xFFF8FAFC),
      appBar: AppBar(
        title: const Text('My Wishlist'),
        actions: [
          if (favIds.isNotEmpty)
            IconButton(
              icon: const Icon(Icons.delete_sweep_outlined),
              tooltip: 'Clear Wishlist',
              onPressed: _confirmClearAll,
            ),
          IconButton(
            tooltip: 'Cart',
            icon: Badge(
              isLabelVisible: cartCount > 0,
              label: Text('$cartCount'),
              child: const Icon(Icons.shopping_bag_outlined),
            ),
            onPressed: () => context.push('/cart'),
          ),
        ],
      ),
      body: favIds.isEmpty
          ? _EmptyWishlist(onExplore: () => context.go('/categories'))
          : prodsAsync.when(
              loading: () => const Center(
                child: CircularProgressIndicator(),
              ),
              error: (err, _) => Center(
                child: Padding(
                  padding: const EdgeInsets.all(24),
                  child: Column(
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      const Icon(Icons.error_outline_rounded, size: 48, color: DM.crit),
                      const SizedBox(height: 12),
                      Text(
                        err is ApiError ? err.message : 'Failed to load wishlist items',
                        textAlign: TextAlign.center,
                        style: const TextStyle(fontWeight: FontWeight.w600),
                      ),
                      const SizedBox(height: 16),
                      FilledButton.tonal(
                        onPressed: () => ref.invalidate(wishlistProductsProvider),
                        child: const Text('Try Again'),
                      ),
                    ],
                  ),
                ),
              ),
              data: (products) {
                if (products.isEmpty) {
                  return _EmptyWishlist(onExplore: () => context.go('/categories'));
                }

                final inStockCount = products.where((p) => p.availability == Availability.available).length;
                final displayed = _onlyInStock
                    ? products.where((p) => p.availability == Availability.available).toList()
                    : products;

                return RefreshIndicator(
                  onRefresh: () async => ref.invalidate(wishlistProductsProvider),
                  child: ListView(
                    padding: const EdgeInsets.fromLTRB(16, 12, 16, 32),
                    children: [
                      // Status / store banner & actions
                      Row(
                        children: [
                          Expanded(
                            child: Text(
                              branch != null
                                  ? '${products.length} saved · Store: ${branch.name}'
                                  : '${products.length} items saved',
                              style: const TextStyle(
                                fontSize: 13,
                                fontWeight: FontWeight.w600,
                                color: DM.ink2,
                              ),
                            ),
                          ),
                          if (inStockCount > 0)
                            FilledButton.icon(
                              style: FilledButton.styleFrom(
                                minimumSize: Size.zero,
                                tapTargetSize: MaterialTapTargetSize.shrinkWrap,
                                visualDensity: VisualDensity.compact,
                                padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
                                backgroundColor: DM.blue,
                              ),
                              onPressed: _movingAll ? null : () => _moveAllInStockToCart(products),
                              icon: _movingAll
                                  ? const SizedBox(
                                      width: 14,
                                      height: 14,
                                      child: CircularProgressIndicator(strokeWidth: 2, color: Colors.white),
                                    )
                                  : const Icon(Icons.shopping_cart_checkout_rounded, size: 16),
                              label: const Text('Move In-Stock to Cart', style: TextStyle(fontSize: 12)),
                            ),
                        ],
                      ),
                      const SizedBox(height: 10),
                      // Filter chips
                      SingleChildScrollView(
                        scrollDirection: Axis.horizontal,
                        child: Row(
                          children: [
                            FilterChip(
                              selected: !_onlyInStock,
                              label: Text('All (${products.length})'),
                              onSelected: (_) => setState(() => _onlyInStock = false),
                              selectedColor: DM.blue.withValues(alpha: 0.12),
                              checkmarkColor: DM.blue,
                              labelStyle: TextStyle(
                                fontWeight: !_onlyInStock ? FontWeight.w700 : FontWeight.w500,
                                color: !_onlyInStock ? DM.blue : DM.ink2,
                                fontSize: 12.5,
                              ),
                            ),
                            const SizedBox(width: 8),
                            FilterChip(
                              selected: _onlyInStock,
                              label: Text('In Stock Only ($inStockCount)'),
                              onSelected: (_) => setState(() => _onlyInStock = true),
                              selectedColor: const Color(0xFF16A34A).withValues(alpha: 0.12),
                              checkmarkColor: const Color(0xFF16A34A),
                              labelStyle: TextStyle(
                                fontWeight: _onlyInStock ? FontWeight.w700 : FontWeight.w500,
                                color: _onlyInStock ? const Color(0xFF16A34A) : DM.ink2,
                                fontSize: 12.5,
                              ),
                            ),
                          ],
                        ),
                      ),
                      const SizedBox(height: 14),

                      if (displayed.isEmpty)
                        const Center(
                          child: Padding(
                            padding: EdgeInsets.symmetric(vertical: 40),
                            child: Text(
                              'None of your wishlist items are currently in stock at this store.',
                              textAlign: TextAlign.center,
                              style: TextStyle(color: DM.ink3, fontSize: 14),
                            ),
                          ),
                        )
                      else
                        GridView.builder(
                          shrinkWrap: true,
                          physics: const NeverScrollableScrollPhysics(),
                          gridDelegate: const SliverGridDelegateWithFixedCrossAxisCount(
                            crossAxisCount: 2,
                            mainAxisSpacing: 14,
                            crossAxisSpacing: 14,
                            childAspectRatio: 0.58,
                          ),
                          itemCount: displayed.length,
                          itemBuilder: (context, index) => ProductCard(displayed[index]),
                        ),
                    ],
                  ),
                );
              },
            ),
    );
  }
}

class _EmptyWishlist extends StatelessWidget {
  const _EmptyWishlist({required this.onExplore});
  final VoidCallback onExplore;

  @override
  Widget build(BuildContext context) {
    return Center(
      child: SingleChildScrollView(
        padding: const EdgeInsets.all(32),
        child: Column(
          mainAxisAlignment: MainAxisAlignment.center,
          children: [
            Container(
              width: 110,
              height: 110,
              decoration: BoxDecoration(
                color: const Color(0xFFFEE2E2),
                shape: BoxShape.circle,
                border: Border.all(color: const Color(0xFFFECACA), width: 3),
              ),
              child: const Icon(Icons.favorite_rounded, color: Color(0xFFEF4444), size: 54),
            ),
            const SizedBox(height: 24),
            const Text(
              'Your Wishlist is Empty',
              style: TextStyle(
                fontSize: 21,
                fontWeight: FontWeight.w800,
                color: DM.navy,
              ),
            ),
            const SizedBox(height: 10),
            const Text(
              'Explore thousands of products and tap the heart icon to save your favorites. Check back anytime for price drops and store availability.',
              textAlign: TextAlign.center,
              style: TextStyle(
                fontSize: 14,
                color: DM.ink3,
                height: 1.45,
              ),
            ),
            const SizedBox(height: 28),
            FilledButton.icon(
              style: FilledButton.styleFrom(
                backgroundColor: DM.blue,
                padding: const EdgeInsets.symmetric(horizontal: 28, vertical: 14),
                shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16)),
              ),
              onPressed: onExplore,
              icon: const Icon(Icons.explore_outlined, size: 20),
              label: const Text(
                'Explore Products',
                style: TextStyle(fontSize: 15, fontWeight: FontWeight.w700),
              ),
            ),
          ],
        ),
      ),
    );
  }
}
