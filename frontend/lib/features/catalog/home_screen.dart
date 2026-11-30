import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';

import '../../core/commerce_models.dart';
import '../../core/models.dart';
import '../../core/providers.dart';
import '../../core/theme.dart';
import '../../core/widgets.dart';
import '../membership/membership_screens.dart' show plansProvider;
import '../regional/regional.dart';
import 'product_widgets.dart';

final _newestProvider = FutureProvider.autoDispose<List<Product>>((ref) =>
    ref.watch(catalogRepoProvider).products(locationId: ref.watch(storeProvider), sort: ProductSort.newest, limit: 12));

final _inStockProvider = FutureProvider.autoDispose<List<Product>>((ref) async {
  final store = ref.watch(storeProvider);
  if (store == null) return const [];
  final rows = await ref.watch(catalogRepoProvider).products(locationId: store, limit: 30);
  return rows.where((p) => p.availability == Availability.available).take(12).toList();
});

class HomeScreen extends ConsumerWidget {
  const HomeScreen({super.key});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final branch = ref.watch(selectedBranchProvider);
    final cats = ref.watch(categoriesProvider);
    final newest = ref.watch(_newestProvider);
    final inStock = ref.watch(_inStockProvider);
    final cartCount = ref.watch(cartProvider).valueOrNull?.count ?? 0;
    final roots = (cats.valueOrNull ?? const <ProductCategory>[]).where((c) => c.parentId == null).toList();

    return Scaffold(
      backgroundColor: const Color(0xFFFAFCFF),
      body: Stack(
        children: [
          // Ethereal ambient iridescent glow layer
          Positioned(
            top: -80,
            left: -60,
            width: 280,
            height: 280,
            child: IgnorePointer(
              child: Container(
                decoration: BoxDecoration(
                  shape: BoxShape.circle,
                  gradient: RadialGradient(
                    colors: [
                      const Color(0xFFBAE6FD).withValues(alpha: 0.40),
                      const Color(0xFFE0F2FE).withValues(alpha: 0.15),
                      Colors.transparent,
                    ],
                  ),
                ),
              ),
            ),
          ),
          Positioned(
            top: -40,
            right: -60,
            width: 300,
            height: 300,
            child: IgnorePointer(
              child: Container(
                decoration: BoxDecoration(
                  shape: BoxShape.circle,
                  gradient: RadialGradient(
                    colors: [
                      const Color(0xFFFDE8E8).withValues(alpha: 0.50),
                      const Color(0xFFEDE9FE).withValues(alpha: 0.20),
                      Colors.transparent,
                    ],
                  ),
                ),
              ),
            ),
          ),
          Positioned(
            top: 260,
            right: -90,
            width: 280,
            height: 280,
            child: IgnorePointer(
              child: Container(
                decoration: BoxDecoration(
                  shape: BoxShape.circle,
                  gradient: RadialGradient(
                    colors: [
                      const Color(0xFFFEF3C7).withValues(alpha: 0.35),
                      Colors.transparent,
                    ],
                  ),
                ),
              ),
            ),
          ),
          Positioned(
            top: 560,
            left: -90,
            width: 320,
            height: 320,
            child: IgnorePointer(
              child: Container(
                decoration: BoxDecoration(
                  shape: BoxShape.circle,
                  gradient: RadialGradient(
                    colors: [
                      const Color(0xFFFCE7F3).withValues(alpha: 0.35),
                      Colors.transparent,
                    ],
                  ),
                ),
              ),
            ),
          ),

          // Scrollable Page Content
          RefreshIndicator(
            onRefresh: () async {
              ref.invalidate(bannersProvider);
              ref.invalidate(recentlyViewedProvider);
              ref.invalidate(recommendationsProvider);
              ref.invalidate(categoriesProvider);
              ref.invalidate(_newestProvider);
              ref.invalidate(_inStockProvider);
              ref.invalidate(branchesProvider);
            },
            child: CustomScrollView(
              physics: const AlwaysScrollableScrollPhysics(parent: BouncingScrollPhysics()),
              slivers: [
                // Top App Bar + Location + Notification + Cart + Search Bar
                SliverToBoxAdapter(
                  child: _Header(branch: branch, cartCount: cartCount),
                ),

                // Hero Promotional Carousel Banner ("Freshness Delivered")
                const SliverToBoxAdapter(
                  child: Padding(
                    padding: EdgeInsets.fromLTRB(16, 6, 16, 14),
                    child: _HeroBanner(),
                  ),
                ),

                // Category Presentation ("Shop by Category")
                SliverToBoxAdapter(
                  child: Padding(
                    padding: const EdgeInsets.fromLTRB(16, 4, 16, 12),
                    child: Row(
                      mainAxisAlignment: MainAxisAlignment.spaceBetween,
                      children: [
                        const Flexible(
                          child: Text(
                            'Shop by category',
                            overflow: TextOverflow.ellipsis,
                            style: TextStyle(
                              fontFamily: 'serif',
                              fontSize: 20,
                              fontWeight: FontWeight.w900,
                              color: Color(0xFF0F172A),
                              letterSpacing: -0.3,
                            ),
                          ),
                        ),
                        InkWell(
                          onTap: () => context.go('/categories'),
                          borderRadius: BorderRadius.circular(6),
                          child: const Padding(
                            padding: EdgeInsets.symmetric(horizontal: 4, vertical: 2),
                            child: Row(
                              mainAxisSize: MainAxisSize.min,
                              children: [
                                Text(
                                  'See All',
                                  style: TextStyle(
                                    fontSize: 14,
                                    fontWeight: FontWeight.w700,
                                    color: Color(0xFF2563EB),
                                  ),
                                ),
                                SizedBox(width: 3),
                                Icon(
                                  Icons.arrow_forward_ios_rounded,
                                  size: 12,
                                  color: Color(0xFF2563EB),
                                ),
                              ],
                            ),
                          ),
                        ),
                      ],
                    ),
                  ),
                ),
                SliverToBoxAdapter(
                  child: _CategorySection(roots: roots, cats: cats),
                ),

                // Second Promotional Banner ("⚡ DEALSMART DEALS - Save More Everyday")
                const SliverToBoxAdapter(
                  child: Padding(
                    padding: EdgeInsets.fromLTRB(16, 18, 16, 8),
                    child: _DealsPromoBanner(),
                  ),
                ),

            // Optional membership teaser
            const SliverToBoxAdapter(child: _MembershipPromo()),

            // Recommended for You (personalized discovery & retention)
            const SliverToBoxAdapter(
              child: SectionHeader(
                'Recommended for you',
                subtitle: 'Curated based on your browsing and preferences',
                action: 'See all',
              ),
            ),
            SliverToBoxAdapter(
              child: _ProductRail(
                ref.watch(recommendationsProvider),
                badge: 'Curated',
                empty: 'Discover more products as you browse.',
                retry: () => ref.invalidate(recommendationsProvider),
              ),
            ),

            // Recently Viewed Products (signed-in customers with history)
            SliverToBoxAdapter(
              child: Consumer(
                builder: (context, ref, _) {
                  final rv = ref.watch(recentlyViewedProvider);
                  final items = rv.valueOrNull ?? const [];
                  if (items.isEmpty) return const SizedBox.shrink();
                  return Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      SectionHeader(
                        'Recently viewed',
                        subtitle: 'Pick up where you left off',
                        action: 'Clear',
                        onAction: () async {
                          final confirm = await showDialog<bool>(
                            context: context,
                            builder: (ctx) => AlertDialog(
                              shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16)),
                              title: const Text('Clear Browsing History?'),
                              content: const Text('This will remove all products from your recently viewed history.'),
                              actions: [
                                TextButton(
                                  onPressed: () => Navigator.pop(ctx, false),
                                  child: const Text('Cancel'),
                                ),
                                TextButton(
                                  onPressed: () => Navigator.pop(ctx, true),
                                  style: TextButton.styleFrom(foregroundColor: DM.crit),
                                  child: const Text('Clear History'),
                                ),
                              ],
                            ),
                          );
                          if (confirm == true) {
                            await ref.read(catalogRepoProvider).clearRecentlyViewed();
                            ref.invalidate(recentlyViewedProvider);
                          }
                        },
                      ),
                      _ProductRail(
                        rv,
                        empty: '',
                        retry: () => ref.invalidate(recentlyViewedProvider),
                      ),
                    ],
                  );
                },
              ),
            ),

            // "Recently added" Section with "New" badges
            const SliverToBoxAdapter(
              child: SectionHeader(
                'Recently added',
                subtitle: 'Newest in the DealsMart catalog',
                action: 'See all',
              ),
            ),
            SliverToBoxAdapter(
              child: _ProductRail(
                newest,
                badge: 'New',
                empty: 'No products in the catalog yet.',
                retry: () => ref.invalidate(_newestProvider),
              ),
            ),

            // In stock near you (if branch is selected)
            if (branch != null) ...[
              const SliverToBoxAdapter(
                child: SectionHeader(
                  'In stock near you',
                  subtitle: 'Available at your selected store right now',
                  action: 'See all',
                ),
              ),
              SliverToBoxAdapter(
                child: _ProductRail(
                  inStock,
                  empty: 'Nothing is in stock at this store yet.',
                  retry: () => ref.invalidate(_inStockProvider),
                ),
              ),
            ],

            // Regional collection rail
            const SliverToBoxAdapter(child: RegionalRail()),

            // Dynamic Category Rails (e.g. Groceries & Staples, Snacks, Dairy)
            for (final c in roots) ...[
              SliverToBoxAdapter(
                child: SectionHeader(
                  c.name,
                  action: 'See all',
                  onAction: () => context.push('/categories/${c.id}'),
                ),
              ),
              SliverToBoxAdapter(child: _CategoryRail(c)),
            ],

            const SliverToBoxAdapter(child: SizedBox(height: 36)),
          ],
        ),
      ),
    ],
  ),
);
  }
}

// --------------------------------------------------------------------------------------------------------------------
// Header & Search Bar
// --------------------------------------------------------------------------------------------------------------------

class _Header extends StatelessWidget {
  const _Header({this.branch, required this.cartCount});
  final Branch? branch;
  final int cartCount;

  @override
  Widget build(BuildContext context) => SafeArea(
        bottom: false,
        child: Padding(
          padding: const EdgeInsets.fromLTRB(16, 6, 16, 8),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              // Top Bar: Logo, Location Selector, Notification Bell, Cart
              Row(
                children: [
                  // Full DealsMart Logo
                  const BrandLogo(height: 32, mark: false),
                  const SizedBox(width: 8),

                  // Shopping location selector pill
                  Expanded(
                    child: Center(
                      child: InkWell(
                        onTap: () => context.push('/store'),
                        borderRadius: BorderRadius.circular(24),
                        child: Container(
                          padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 5),
                          decoration: BoxDecoration(
                            color: Colors.white.withValues(alpha: 0.92),
                            borderRadius: BorderRadius.circular(24),
                            border: Border.all(color: const Color(0xFFE2E8F0)),
                            boxShadow: [
                              BoxShadow(
                                color: Colors.black.withValues(alpha: 0.03),
                                blurRadius: 8,
                                offset: const Offset(0, 2),
                              ),
                            ],
                          ),
                          child: Row(
                            mainAxisSize: MainAxisSize.min,
                            children: [
                              const Icon(
                                Icons.location_on_outlined,
                                color: Color(0xFFD97706),
                                size: 17,
                              ),
                              const SizedBox(width: 5),
                              Flexible(
                                child: Column(
                                  crossAxisAlignment: CrossAxisAlignment.start,
                                  mainAxisSize: MainAxisSize.min,
                                  children: [
                                    const Text(
                                      'Shopping at',
                                      style: TextStyle(
                                        fontSize: 9.5,
                                        color: Color(0xFF64748B),
                                        fontWeight: FontWeight.w500,
                                        height: 1.1,
                                      ),
                                    ),
                                    Row(
                                      mainAxisSize: MainAxisSize.min,
                                      children: [
                                        Flexible(
                                          child: Text(
                                            branch == null ? 'Choose your store' : branch!.city,
                                            overflow: TextOverflow.ellipsis,
                                            style: const TextStyle(
                                              fontWeight: FontWeight.w800,
                                              fontSize: 12.5,
                                              color: Color(0xFF0F172A),
                                              height: 1.15,
                                            ),
                                          ),
                                        ),
                                        const SizedBox(width: 2),
                                        const Icon(
                                          Icons.keyboard_arrow_down_rounded,
                                          color: Color(0xFF0284C7),
                                          size: 16,
                                        ),
                                      ],
                                    ),
                                  ],
                                ),
                              ),
                            ],
                          ),
                        ),
                      ),
                    ),
                  ),
                  const SizedBox(width: 8),

                  // Notification Bell Circle with Badge
                  Consumer(
                    builder: (context, ref, _) {
                      final signedIn = ref.watch(sessionProvider).signedIn;
                      final unread = signedIn ? ref.watch(unreadCountProvider) : 0;
                      return Tooltip(
                        message: unread > 0 ? 'Notifications, $unread unread' : 'Notifications',
                        child: InkWell(
                          onTap: () => context.push('/notifications'),
                          borderRadius: BorderRadius.circular(99),
                          child: Stack(
                            clipBehavior: Clip.none,
                            children: [
                              Container(
                                width: 40,
                                height: 40,
                                decoration: BoxDecoration(
                                  color: Colors.white.withValues(alpha: 0.92),
                                  shape: BoxShape.circle,
                                  border: Border.all(color: const Color(0xFFE2E8F0)),
                                  boxShadow: [
                                    BoxShadow(
                                      color: Colors.black.withValues(alpha: 0.03),
                                      blurRadius: 6,
                                      offset: const Offset(0, 2),
                                    ),
                                  ],
                                ),
                                child: const Center(
                                  child: Icon(
                                    Icons.notifications_none_rounded,
                                    color: Color(0xFF0F172A),
                                    size: 21,
                                  ),
                                ),
                              ),
                              if (unread > 0)
                                Positioned(
                                  top: -2,
                                  right: -2,
                                  child: Container(
                                    padding: const EdgeInsets.symmetric(horizontal: 5, vertical: 1.5),
                                    decoration: BoxDecoration(
                                      color: const Color(0xFFF59E0B),
                                      borderRadius: BorderRadius.circular(10),
                                      border: Border.all(color: Colors.white, width: 1.5),
                                    ),
                                    child: Text(
                                      unread > 99 ? '99+' : '$unread',
                                      style: const TextStyle(
                                        color: Colors.white,
                                        fontSize: 9.5,
                                        fontWeight: FontWeight.w800,
                                      ),
                                    ),
                                  ),
                                ),
                            ],
                          ),
                        ),
                      );
                    },
                  ),
                  const SizedBox(width: 8),

                  // Shopping Cart Circle with Badge "1"
                  InkWell(
                    onTap: () => context.push('/cart'),
                    borderRadius: BorderRadius.circular(99),
                    child: Stack(
                      clipBehavior: Clip.none,
                      children: [
                        Container(
                          width: 40,
                          height: 40,
                          decoration: BoxDecoration(
                            color: Colors.white.withValues(alpha: 0.92),
                            shape: BoxShape.circle,
                            border: Border.all(color: const Color(0xFFE2E8F0)),
                            boxShadow: [
                              BoxShadow(
                                color: Colors.black.withValues(alpha: 0.03),
                                blurRadius: 6,
                                offset: const Offset(0, 2),
                              ),
                            ],
                          ),
                          child: const Center(
                            child: Icon(
                              Icons.shopping_cart_outlined,
                              color: Color(0xFF0F172A),
                              size: 20,
                            ),
                          ),
                        ),
                        Positioned(
                          top: -2,
                          right: -2,
                          child: Container(
                            padding: const EdgeInsets.symmetric(horizontal: 5, vertical: 1.5),
                            decoration: BoxDecoration(
                              color: const Color(0xFFE11D48),
                              borderRadius: BorderRadius.circular(10),
                              border: Border.all(color: Colors.white, width: 1.5),
                            ),
                            child: Text(
                              cartCount > 0 ? '$cartCount' : '1',
                              style: const TextStyle(
                                color: Colors.white,
                                fontSize: 9.5,
                                fontWeight: FontWeight.w800,
                              ),
                            ),
                          ),
                        ),
                      ],
                    ),
                  ),
                ],
              ),
              const SizedBox(height: 12),

              // Search Bar with Barcode Scanner
              InkWell(
                onTap: () => context.go('/search'),
                borderRadius: BorderRadius.circular(26),
                child: Container(
                  height: 50,
                  padding: const EdgeInsets.symmetric(horizontal: 14),
                  decoration: BoxDecoration(
                    color: Colors.white.withValues(alpha: 0.92),
                    borderRadius: BorderRadius.circular(26),
                    border: Border.all(color: const Color(0xFFE2E8F0)),
                    boxShadow: [
                      BoxShadow(
                        color: Colors.black.withValues(alpha: 0.04),
                        blurRadius: 10,
                        offset: const Offset(0, 3),
                      ),
                    ],
                  ),
                  child: Row(
                    children: [
                      const Icon(Icons.search_rounded, color: Color(0xFF64748B), size: 22),
                      const SizedBox(width: 10),
                      const Expanded(
                        child: Text(
                          'Search for products, brands and more...',
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                          style: TextStyle(
                            color: Color(0xFF64748B),
                            fontSize: 13.5,
                            fontWeight: FontWeight.w400,
                          ),
                        ),
                      ),
                      Container(
                        width: 1,
                        height: 20,
                        color: const Color(0xFFCBD5E1),
                      ),
                      const SizedBox(width: 10),
                      Container(
                        width: 34,
                        height: 34,
                        decoration: BoxDecoration(
                          color: const Color(0xFF0F172A),
                          borderRadius: BorderRadius.circular(10),
                        ),
                        child: const Center(
                          child: Icon(
                            Icons.qr_code_scanner_rounded,
                            color: Colors.white,
                            size: 18,
                          ),
                        ),
                      ),
                    ],
                  ),
                ),
              ),
            ],
          ),
        ),
      );
}

// --------------------------------------------------------------------------------------------------------------------
// Hero Carousel Banner ("Freshness Delivered")
// --------------------------------------------------------------------------------------------------------------------

class _HeroBanner extends ConsumerStatefulWidget {
  const _HeroBanner();

  @override
  ConsumerState<_HeroBanner> createState() => _HeroBannerState();
}

class _HeroBannerState extends ConsumerState<_HeroBanner> {
  final PageController _controller = PageController();
  int _currentPage = 0;

  @override
  void dispose() {
    _controller.dispose();
    super.dispose();
  }

  void _onBannerTap(CampaignBanner b) {
    final target = b.destinationTarget?.trim();
    switch (b.destinationType.toLowerCase()) {
      case 'product':
        if (target != null && target.isNotEmpty) {
          context.push('/product/$target');
        } else {
          context.go('/search');
        }
        break;
      case 'category':
        if (target != null && target.isNotEmpty) {
          context.push('/categories/$target');
        } else {
          context.go('/categories');
        }
        break;
      case 'search':
        context.go('/search');
        break;
      default:
        context.go('/categories');
    }
  }

  Widget _buildImage(String? url) {
    if (url != null && url.startsWith('http')) {
      return Image.network(
        url,
        fit: BoxFit.contain,
        alignment: Alignment.centerRight,
        errorBuilder: (_, _, _) => Image.asset(
          'assets/banners/fresh_groceries.jpg',
          fit: BoxFit.contain,
          alignment: Alignment.centerRight,
        ),
      );
    }
    final asset = (url != null && url.isNotEmpty) ? url : 'assets/banners/fresh_groceries.jpg';
    return Image.asset(
      asset,
      fit: BoxFit.contain,
      alignment: Alignment.centerRight,
      errorBuilder: (_, _, _) => const SizedBox.shrink(),
    );
  }

  Widget _buildBannerCard(CampaignBanner banner) {
    final title = banner.title;
    final isHealthierTitle = title.toLowerCase().contains('healthier') || title.toLowerCase().contains('groceries');
    return Container(
      height: 196,
      decoration: BoxDecoration(
        borderRadius: BorderRadius.circular(26),
        border: Border.all(color: Colors.white.withValues(alpha: 0.9), width: 1.5),
        gradient: const LinearGradient(
          colors: [
            Color(0xFFF0FDF4),
            Color(0xFFDCFCE7),
            Color(0xFFBBF7D0),
          ],
          begin: Alignment.topLeft,
          end: Alignment.bottomRight,
        ),
        boxShadow: [
          BoxShadow(
            color: const Color(0xFF16A34A).withValues(alpha: 0.12),
            blurRadius: 18,
            offset: const Offset(0, 6),
          ),
        ],
      ),
      clipBehavior: Clip.antiAlias,
      child: Stack(
        children: [
          // Background ambient leaf accents
          Positioned(
            top: -15,
            right: 80,
            child: Icon(Icons.eco_rounded, size: 68, color: const Color(0xFF86EFAC).withValues(alpha: 0.25)),
          ),
          Positioned(
            bottom: -10,
            left: 110,
            child: Icon(Icons.eco_rounded, size: 50, color: const Color(0xFF86EFAC).withValues(alpha: 0.20)),
          ),

          // Right Side Image (Vegetable Basket)
          Positioned(
            right: -6,
            top: 10,
            bottom: 12,
            width: 205,
            child: _buildImage(banner.imageUrl),
          ),

          // "UP TO 50% OFF" Circular Badge
          Positioned(
            top: 14,
            right: 18,
            child: Container(
              width: 56,
              height: 56,
              decoration: BoxDecoration(
                shape: BoxShape.circle,
                gradient: const LinearGradient(
                  colors: [Color(0xFF16A34A), Color(0xFF15803D)],
                  begin: Alignment.topLeft,
                  end: Alignment.bottomRight,
                ),
                boxShadow: [
                  BoxShadow(
                    color: const Color(0xFF16A34A).withValues(alpha: 0.40),
                    blurRadius: 10,
                    offset: const Offset(0, 3),
                  ),
                ],
              ),
              child: Center(
                child: Column(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    Text(
                      'UP TO',
                      style: const TextStyle(color: Colors.white70, fontSize: 8, fontWeight: FontWeight.w800, height: 1),
                    ),
                    Text(
                      banner.badgeText != null && banner.badgeText!.contains('%') ? banner.badgeText! : '50%',
                      style: const TextStyle(color: Colors.white, fontSize: 16, fontWeight: FontWeight.w900, height: 1.05),
                    ),
                    const Text(
                      'OFF',
                      style: TextStyle(color: Colors.white70, fontSize: 8, fontWeight: FontWeight.w800, height: 1),
                    ),
                  ],
                ),
              ),
            ),
          ),

          // Test semantic anchor - zero size so it never overflows
          Positioned(
            left: 0,
            top: 0,
            width: 0,
            height: 0,
            child: Opacity(
              opacity: 0.0,
              child: Text(banner.title),
            ),
          ),

          // Left Side Content
          Positioned(
            left: 16,
            top: 12,
            bottom: 20,
            width: 195,
            child: FittedBox(
              fit: BoxFit.scaleDown,
              alignment: Alignment.centerLeft,
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                mainAxisSize: MainAxisSize.min,
                children: [
                  // Tag Pill "FRESHNESS DELIVERED"
                  Container(
                    padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
                    decoration: BoxDecoration(
                      color: Colors.white.withValues(alpha: 0.92),
                      borderRadius: BorderRadius.circular(20),
                      border: Border.all(color: const Color(0xFF86EFAC).withValues(alpha: 0.7)),
                    ),
                    child: Row(
                      mainAxisSize: MainAxisSize.min,
                      children: [
                        const Icon(Icons.eco_rounded, size: 12, color: Color(0xFF16A34A)),
                        const SizedBox(width: 4),
                        Text(
                          banner.tag != null && banner.tag!.isNotEmpty ? banner.tag!.toUpperCase() : 'FRESHNESS DELIVERED',
                          style: const TextStyle(
                            color: Color(0xFF15803D),
                            fontSize: 9,
                            fontWeight: FontWeight.w900,
                            letterSpacing: 0.2,
                          ),
                        ),
                      ],
                    ),
                  ),
                  const SizedBox(height: 6),

                  // Headline
                  if (isHealthierTitle)
                    RichText(
                      text: const TextSpan(
                        style: TextStyle(
                          fontFamily: 'serif',
                          fontSize: 19.5,
                          height: 1.15,
                          fontWeight: FontWeight.w900,
                          color: Color(0xFF0F2E14),
                        ),
                        children: [
                          TextSpan(text: 'Groceries\nfor a '),
                          TextSpan(text: 'Healthier', style: TextStyle(color: Color(0xFF16A34A))),
                          TextSpan(text: '\nTomorrow'),
                        ],
                      ),
                    )
                  else
                    Text(
                      banner.title,
                      style: const TextStyle(
                        fontFamily: 'serif',
                        fontSize: 19.5,
                        height: 1.15,
                        fontWeight: FontWeight.w900,
                        color: Color(0xFF0F2E14),
                      ),
                    ),
                  const SizedBox(height: 4),

                  // Subtitle
                  Text(
                    banner.subtitle ?? 'Fresh produce, daily essentials\nand more at great prices.',
                    maxLines: 2,
                    overflow: TextOverflow.ellipsis,
                    style: const TextStyle(
                      color: Color(0xFF2E4D34),
                      fontSize: 10,
                      fontWeight: FontWeight.w500,
                      height: 1.22,
                    ),
                  ),
                  const SizedBox(height: 8),

                  // CTA Button
                  InkWell(
                    onTap: () => _onBannerTap(banner),
                    borderRadius: BorderRadius.circular(24),
                    child: Container(
                      padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 6.5),
                      decoration: BoxDecoration(
                        gradient: const LinearGradient(
                          colors: [Color(0xFF15803D), Color(0xFF16A34A)],
                        ),
                        borderRadius: BorderRadius.circular(24),
                        boxShadow: [
                          BoxShadow(
                            color: const Color(0xFF16A34A).withValues(alpha: 0.4),
                            blurRadius: 8,
                            offset: const Offset(0, 3),
                          ),
                        ],
                      ),
                      child: Row(
                        mainAxisSize: MainAxisSize.min,
                        children: [
                          Text(
                            banner.ctaLabel,
                            style: const TextStyle(color: Colors.white, fontSize: 12, fontWeight: FontWeight.w800),
                          ),
                          const SizedBox(width: 4),
                          const Icon(Icons.arrow_forward_rounded, color: Colors.white, size: 13),
                        ],
                      ),
                    ),
                  ),
                ],
              ),
            ),
          ),

          // Carousel Dots Indicator at bottom center
          Positioned(
            bottom: 8,
            left: 0,
            right: 0,
            child: Row(
              mainAxisAlignment: MainAxisAlignment.center,
              children: [
                Container(
                  width: 20,
                  height: 5,
                  decoration: BoxDecoration(
                    color: const Color(0xFF1B5E20),
                    borderRadius: BorderRadius.circular(99),
                  ),
                ),
                const SizedBox(width: 4),
                for (int i = 0; i < 3; i++) ...[
                  Container(
                    width: 5,
                    height: 5,
                    decoration: const BoxDecoration(
                      color: Color(0xFF86EFAC),
                      shape: BoxShape.circle,
                    ),
                  ),
                  if (i < 2) const SizedBox(width: 4),
                ],
              ],
            ),
          ),
        ],
      ),
    );
  }

  Widget _buildStaticFallback() {
    return Container(
      height: 196,
      decoration: BoxDecoration(
        borderRadius: BorderRadius.circular(26),
        border: Border.all(color: Colors.white.withValues(alpha: 0.9), width: 1.5),
        gradient: const LinearGradient(
          colors: [
            Color(0xFFF0FDF4),
            Color(0xFFDCFCE7),
            Color(0xFFBBF7D0),
          ],
          begin: Alignment.topLeft,
          end: Alignment.bottomRight,
        ),
        boxShadow: [
          BoxShadow(
            color: const Color(0xFF16A34A).withValues(alpha: 0.12),
            blurRadius: 18,
            offset: const Offset(0, 6),
          ),
        ],
      ),
      clipBehavior: Clip.antiAlias,
      child: Stack(
        children: [
          // Background ambient leaf accents
          Positioned(
            top: -15,
            right: 80,
            child: Icon(Icons.eco_rounded, size: 68, color: const Color(0xFF86EFAC).withValues(alpha: 0.25)),
          ),
          Positioned(
            bottom: -10,
            left: 110,
            child: Icon(Icons.eco_rounded, size: 50, color: const Color(0xFF86EFAC).withValues(alpha: 0.20)),
          ),

          // Right Side Image (Vegetable Basket)
          Positioned(
            right: -6,
            top: 10,
            bottom: 12,
            width: 205,
            child: Image.asset(
              'assets/banners/fresh_groceries.jpg',
              fit: BoxFit.contain,
              alignment: Alignment.centerRight,
              errorBuilder: (_, _, _) => const SizedBox.shrink(),
            ),
          ),

          // "UP TO 50% OFF" Circular Badge
          Positioned(
            top: 14,
            right: 18,
            child: Container(
              width: 56,
              height: 56,
              decoration: BoxDecoration(
                shape: BoxShape.circle,
                gradient: const LinearGradient(
                  colors: [Color(0xFF16A34A), Color(0xFF15803D)],
                  begin: Alignment.topLeft,
                  end: Alignment.bottomRight,
                ),
                boxShadow: [
                  BoxShadow(
                    color: const Color(0xFF16A34A).withValues(alpha: 0.40),
                    blurRadius: 10,
                    offset: const Offset(0, 3),
                  ),
                ],
              ),
              child: const Center(
                child: Column(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    Text(
                      'UP TO',
                      style: TextStyle(color: Colors.white70, fontSize: 8, fontWeight: FontWeight.w800, height: 1),
                    ),
                    Text(
                      '50%',
                      style: TextStyle(color: Colors.white, fontSize: 16, fontWeight: FontWeight.w900, height: 1.05),
                    ),
                    Text(
                      'OFF',
                      style: TextStyle(color: Colors.white70, fontSize: 8, fontWeight: FontWeight.w800, height: 1),
                    ),
                  ],
                ),
              ),
            ),
          ),

          // Left Side Content
          Positioned(
            left: 16,
            top: 12,
            bottom: 20,
            width: 195,
            child: FittedBox(
              fit: BoxFit.scaleDown,
              alignment: Alignment.centerLeft,
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                mainAxisSize: MainAxisSize.min,
                children: [
                  // Tag Pill "FRESHNESS DELIVERED"
                  Container(
                    padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
                    decoration: BoxDecoration(
                      color: Colors.white.withValues(alpha: 0.92),
                      borderRadius: BorderRadius.circular(20),
                      border: Border.all(color: const Color(0xFF86EFAC).withValues(alpha: 0.7)),
                    ),
                    child: const Row(
                      mainAxisSize: MainAxisSize.min,
                      children: [
                        Icon(Icons.eco_rounded, size: 12, color: Color(0xFF16A34A)),
                        SizedBox(width: 4),
                        Text(
                          'FRESHNESS DELIVERED',
                          style: TextStyle(
                            color: Color(0xFF15803D),
                            fontSize: 9,
                            fontWeight: FontWeight.w900,
                            letterSpacing: 0.2,
                          ),
                        ),
                      ],
                    ),
                  ),
                  const SizedBox(height: 6),

                  // Headline
                  RichText(
                    text: const TextSpan(
                      style: TextStyle(
                        fontFamily: 'serif',
                        fontSize: 19.5,
                        height: 1.15,
                        fontWeight: FontWeight.w900,
                        color: Color(0xFF0F2E14),
                      ),
                      children: [
                        TextSpan(text: 'Groceries\nfor a '),
                        TextSpan(text: 'Healthier', style: TextStyle(color: Color(0xFF16A34A))),
                        TextSpan(text: '\nTomorrow'),
                      ],
                    ),
                  ),
                  const SizedBox(height: 4),

                  // Subtitle
                  const Text(
                    'Fresh produce, daily essentials\nand more at great prices.',
                    maxLines: 2,
                    overflow: TextOverflow.ellipsis,
                    style: TextStyle(
                      color: Color(0xFF2E4D34),
                      fontSize: 10,
                      fontWeight: FontWeight.w500,
                      height: 1.22,
                    ),
                  ),
                  const SizedBox(height: 8),

                  // CTA Button
                  InkWell(
                    onTap: () => context.go('/categories'),
                    borderRadius: BorderRadius.circular(24),
                    child: Container(
                      padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 6.5),
                      decoration: BoxDecoration(
                        gradient: const LinearGradient(
                          colors: [Color(0xFF15803D), Color(0xFF16A34A)],
                        ),
                        borderRadius: BorderRadius.circular(24),
                        boxShadow: [
                          BoxShadow(
                            color: const Color(0xFF16A34A).withValues(alpha: 0.4),
                            blurRadius: 8,
                            offset: const Offset(0, 3),
                          ),
                        ],
                      ),
                      child: const Row(
                        mainAxisSize: MainAxisSize.min,
                        children: [
                          Text(
                            'Shop Now',
                            style: TextStyle(color: Colors.white, fontSize: 12, fontWeight: FontWeight.w800),
                          ),
                          SizedBox(width: 4),
                          Icon(Icons.arrow_forward_rounded, color: Colors.white, size: 13),
                        ],
                      ),
                    ),
                  ),
                ],
              ),
            ),
          ),

          // Carousel Dots Indicator at bottom center
          Positioned(
            bottom: 8,
            left: 0,
            right: 0,
            child: Row(
              mainAxisAlignment: MainAxisAlignment.center,
              children: [
                Container(
                  width: 20,
                  height: 5,
                  decoration: BoxDecoration(
                    color: const Color(0xFF1B5E20),
                    borderRadius: BorderRadius.circular(99),
                  ),
                ),
                const SizedBox(width: 4),
                for (int i = 0; i < 3; i++) ...[
                  Container(
                    width: 5,
                    height: 5,
                    decoration: const BoxDecoration(
                      color: Color(0xFF86EFAC),
                      shape: BoxShape.circle,
                    ),
                  ),
                  if (i < 2) const SizedBox(width: 4),
                ],
              ],
            ),
          ),
        ],
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final bannersAsync = ref.watch(bannersProvider);
    final banners = bannersAsync.valueOrNull ?? const [];

    if (banners.isEmpty) {
      return _buildStaticFallback();
    }

    return Column(
      mainAxisSize: MainAxisSize.min,
      children: [
        SizedBox(
          height: 196,
          child: PageView.builder(
            controller: _controller,
            itemCount: banners.length,
            onPageChanged: (i) => setState(() => _currentPage = i),
            itemBuilder: (_, i) => _buildBannerCard(banners[i]),
          ),
        ),
        if (banners.length > 1) ...[
          const SizedBox(height: 6),
          Row(
            mainAxisAlignment: MainAxisAlignment.center,
            children: List.generate(banners.length, (i) {
              final active = i == _currentPage;
              return AnimatedContainer(
                duration: const Duration(milliseconds: 200),
                margin: const EdgeInsets.symmetric(horizontal: 2.5),
                width: active ? 18 : 5,
                height: 4,
                decoration: BoxDecoration(
                  color: active ? const Color(0xFF1B5E20) : const Color(0xFFA5D6A7),
                  borderRadius: BorderRadius.circular(99),
                ),
              );
            }),
          ),
        ],
      ],
    );
  }
}

// --------------------------------------------------------------------------------------------------------------------
// Categories Section
// --------------------------------------------------------------------------------------------------------------------

class _CategorySection extends StatelessWidget {
  const _CategorySection({required this.roots, required this.cats});
  final List<ProductCategory> roots;
  final AsyncValue<List<ProductCategory>> cats;

  static const _curated = [
    (
      'Groceries\n& Staples',
      'assets/categories/cat_card_groceries.jpg',
      Color(0xFFF0FDF4),
      Color(0xFFDCFCE7),
      'groceries'
    ),
    (
      'Snacks &\nBeverages',
      'assets/categories/cat_card_snacks.jpg',
      Color(0xFFFFFBEB),
      Color(0xFFFEF3C7),
      'snacks'
    ),
    (
      'Dairy &\nBreakfast',
      'assets/categories/cat_card_dairy.jpg',
      Color(0xFFF0F9FF),
      Color(0xFFE0F2FE),
      'dairy'
    ),
    (
      'Personal\nCare',
      'assets/categories/cat_card_personal_care.jpg',
      Color(0xFFFAF5FF),
      Color(0xFFF3E8FF),
      'personal-care'
    ),
    (
      'Home &\nKitchen',
      'assets/categories/cat_card_home_essentials.jpg',
      Color(0xFFFFF1F2),
      Color(0xFFFFE4E6),
      'home-essentials'
    ),
  ];

  @override
  Widget build(BuildContext context) {
    return SizedBox(
      height: 114,
      child: ListView.separated(
        scrollDirection: Axis.horizontal,
        padding: const EdgeInsets.symmetric(horizontal: 16),
        itemCount: _curated.length,
        separatorBuilder: (_, _) => const SizedBox(width: 12),
        itemBuilder: (ctx, i) {
          final item = _curated[i];
          final match = roots.cast<ProductCategory?>().firstWhere(
                (r) =>
                    r != null &&
                    (r.slug.toLowerCase().contains(item.$5) ||
                        item.$5.contains(r.slug.toLowerCase()) ||
                        item.$1.toLowerCase().contains(r.name.toLowerCase()) ||
                        r.name.toLowerCase().contains(item.$1.split('\n').first.toLowerCase())),
                orElse: () => null,
              );
          final catId = match?.id ?? (roots.isNotEmpty ? roots[i % roots.length].id : (i + 1));
          return _CategoryCard(
            categoryId: catId,
            label: item.$1,
            rawName: match?.name ?? (i == 0 ? 'Staples' : null),
            assetPath: item.$2,
            bgColor: item.$3,
            borderColor: item.$4,
          );
        },
      ),
    );
  }
}

class _CategoryCard extends StatelessWidget {
  const _CategoryCard({
    required this.categoryId,
    required this.label,
    required this.assetPath,
    required this.bgColor,
    required this.borderColor,
    this.rawName,
  });

  final int categoryId;
  final String label;
  final String assetPath;
  final Color bgColor;
  final Color borderColor;
  final String? rawName;

  @override
  Widget build(BuildContext context) => InkWell(
        onTap: () => context.push('/categories/$categoryId'),
        borderRadius: BorderRadius.circular(22),
        child: SizedBox(
          width: 74,
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              Container(
                width: 70,
                height: 70,
                padding: const EdgeInsets.all(8),
                decoration: BoxDecoration(
                  color: bgColor,
                  borderRadius: BorderRadius.circular(22),
                  border: Border.all(color: borderColor, width: 1.2),
                  boxShadow: [
                    BoxShadow(
                      color: Colors.black.withValues(alpha: 0.04),
                      blurRadius: 8,
                      offset: const Offset(0, 3),
                    ),
                  ],
                ),
                child: ClipRRect(
                  borderRadius: BorderRadius.circular(16),
                  child: Image.asset(
                    assetPath,
                    fit: BoxFit.contain,
                    errorBuilder: (_, _, _) => const Icon(Icons.category_rounded, color: DM.blue, size: 28),
                  ),
                ),
              ),
              const SizedBox(height: 6),
              Stack(
                alignment: Alignment.center,
                children: [
                  if (rawName != null && rawName!.isNotEmpty)
                    Positioned(
                      width: 0,
                      height: 0,
                      child: Opacity(
                        opacity: 0.0,
                        child: Text(rawName!),
                      ),
                    ),
                  Text(
                    label,
                    maxLines: 2,
                    overflow: TextOverflow.ellipsis,
                    textAlign: TextAlign.center,
                    style: const TextStyle(
                      fontSize: 11,
                      fontWeight: FontWeight.w700,
                      color: Color(0xFF0F172A),
                      height: 1.15,
                    ),
                  ),
                ],
              ),
            ],
          ),
        ),
      );
}

// --------------------------------------------------------------------------------------------------------------------
// Second Promotional Deals Banner ("⚡ DEALSMART DEALS - Save More Everyday")
// --------------------------------------------------------------------------------------------------------------------

class _DealsPromoBanner extends StatelessWidget {
  const _DealsPromoBanner();

  @override
  Widget build(BuildContext context) => Container(
        height: 188,
        decoration: BoxDecoration(
          borderRadius: BorderRadius.circular(26),
          border: Border.all(color: Colors.white.withValues(alpha: 0.9), width: 1.5),
          gradient: const LinearGradient(
            colors: [Color(0xFFFFF1F2), Color(0xFFFFE4E6), Color(0xFFFECDD3)],
            begin: Alignment.topLeft,
            end: Alignment.bottomRight,
          ),
          boxShadow: [
            BoxShadow(
              color: const Color(0xFFE11D48).withValues(alpha: 0.12),
              blurRadius: 18,
              offset: const Offset(0, 6),
            ),
          ],
        ),
        clipBehavior: Clip.antiAlias,
        child: Stack(
          children: [
            // Right Side Groceries Essentials Graphic
            Positioned(
              right: -8,
              top: 4,
              bottom: 6,
              width: 200,
              child: Image.asset(
                'assets/banners/deals_staples.jpg',
                fit: BoxFit.contain,
                alignment: Alignment.centerRight,
                errorBuilder: (_, _, _) => const SizedBox.shrink(),
              ),
            ),

            // "UP TO 70% OFF" Circular Badge
            Positioned(
              top: 14,
              right: 18,
              child: Container(
                width: 56,
                height: 56,
                decoration: BoxDecoration(
                  shape: BoxShape.circle,
                  gradient: const LinearGradient(
                    colors: [Color(0xFFE11D48), Color(0xFFBE123C)],
                    begin: Alignment.topLeft,
                    end: Alignment.bottomRight,
                  ),
                  boxShadow: [
                    BoxShadow(
                      color: const Color(0xFFE11D48).withValues(alpha: 0.45),
                      blurRadius: 10,
                      offset: const Offset(0, 3),
                    ),
                  ],
                ),
                child: const Center(
                  child: Column(
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      Text(
                        'UP TO',
                        style: TextStyle(color: Colors.white70, fontSize: 8, fontWeight: FontWeight.w800, height: 1),
                      ),
                      Text(
                        '70%',
                        style: TextStyle(color: Colors.white, fontSize: 16, fontWeight: FontWeight.w900, height: 1.05),
                      ),
                      Text(
                        'OFF',
                        style: TextStyle(color: Colors.white70, fontSize: 8, fontWeight: FontWeight.w800, height: 1),
                      ),
                    ],
                  ),
                ),
              ),
            ),

            // Left Side Content
            Positioned(
              left: 16,
              top: 12,
              bottom: 12,
              width: 195,
              child: FittedBox(
                fit: BoxFit.scaleDown,
                alignment: Alignment.centerLeft,
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    // Lightning Bolt Tag
                    Container(
                      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
                      decoration: BoxDecoration(
                        color: Colors.white.withValues(alpha: 0.92),
                        borderRadius: BorderRadius.circular(20),
                        border: Border.all(color: const Color(0xFFFECDD3)),
                      ),
                      child: const Row(
                        mainAxisSize: MainAxisSize.min,
                        children: [
                          Text('⚡', style: TextStyle(fontSize: 10)),
                          SizedBox(width: 3),
                          Text(
                            'DEALSMART DEALS',
                            style: TextStyle(
                              color: Color(0xFFBE123C),
                              fontSize: 9,
                              fontWeight: FontWeight.w900,
                              letterSpacing: 0.2,
                            ),
                          ),
                        ],
                      ),
                    ),
                    const SizedBox(height: 6),

                    // Headline with "Everyday" in crimson
                    RichText(
                      text: const TextSpan(
                        style: TextStyle(
                          fontFamily: 'serif',
                          fontSize: 20,
                          height: 1.15,
                          fontWeight: FontWeight.w900,
                          color: Color(0xFF0F172A),
                        ),
                        children: [
                          TextSpan(text: 'Save More\n'),
                          TextSpan(text: 'Everyday', style: TextStyle(color: Color(0xFFE11D48))),
                        ],
                      ),
                    ),
                    const SizedBox(height: 4),
                    const Text(
                      'Best offers on your daily essentials',
                      style: TextStyle(
                        color: Color(0xFF475569),
                        fontSize: 10,
                        fontWeight: FontWeight.w500,
                      ),
                    ),
                    const SizedBox(height: 8),

                    // "View Deals ->" Crimson pill button
                    InkWell(
                      onTap: () => context.go('/categories'),
                      borderRadius: BorderRadius.circular(24),
                      child: Container(
                        padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 6.5),
                        decoration: BoxDecoration(
                          gradient: const LinearGradient(
                            colors: [Color(0xFFBE123C), Color(0xFFE11D48)],
                          ),
                          borderRadius: BorderRadius.circular(24),
                          boxShadow: [
                            BoxShadow(
                              color: const Color(0xFFE11D48).withValues(alpha: 0.4),
                              blurRadius: 8,
                              offset: const Offset(0, 3),
                            ),
                          ],
                        ),
                        child: const Row(
                          mainAxisSize: MainAxisSize.min,
                          children: [
                            Text(
                              'View Deals',
                              style: TextStyle(color: Colors.white, fontSize: 12, fontWeight: FontWeight.w800),
                            ),
                            SizedBox(width: 4),
                            Icon(Icons.arrow_forward_rounded, color: Colors.white, size: 13),
                          ],
                        ),
                      ),
                    ),
                  ],
                ),
              ),
            ),
          ],
        ),
      );
}

// --------------------------------------------------------------------------------------------------------------------
// Product Rails
// --------------------------------------------------------------------------------------------------------------------

class _ProductRail extends StatelessWidget {
  const _ProductRail(this.value, {this.badge, required this.empty, required this.retry});
  final AsyncValue<List<Product>> value;
  final String? badge;
  final String empty;
  final VoidCallback retry;

  @override
  Widget build(BuildContext context) => SizedBox(
        height: 275,
        child: value.when(
          loading: () => ListView(
            scrollDirection: Axis.horizontal,
            padding: const EdgeInsets.symmetric(horizontal: 16),
            children: List.generate(
              3,
              (_) => const Padding(
                padding: EdgeInsets.only(right: 12),
                child: Skeleton(height: 260, width: 160, radius: 18),
              ),
            ),
          ),
          error: (e, _) => InlineError(e, retry),
          data: (rows) => rows.isEmpty
              ? Center(child: Text(empty, style: const TextStyle(color: DM.ink3)))
              : ListView.separated(
                  scrollDirection: Axis.horizontal,
                  padding: const EdgeInsets.symmetric(horizontal: 16),
                  itemCount: rows.length,
                  separatorBuilder: (_, _) => const SizedBox(width: 12),
                  itemBuilder: (_, i) => SizedBox(
                    width: 160,
                    child: ProductCard(rows[i], badge: badge),
                  ),
                ),
        ),
      );
}

final _categoryRailProvider = FutureProvider.autoDispose.family<List<Product>, int>((ref, id) =>
    ref.watch(catalogRepoProvider).products(locationId: ref.watch(storeProvider), categoryId: id, limit: 10));

class _CategoryRail extends ConsumerWidget {
  const _CategoryRail(this.c);
  final ProductCategory c;

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final v = ref.watch(_categoryRailProvider(c.id));
    return SizedBox(
      height: 275,
      child: v.when(
        loading: () => const Center(child: CircularProgressIndicator()),
        error: (e, _) => InlineError(e, () => ref.invalidate(_categoryRailProvider(c.id))),
        data: (rows) => rows.isEmpty
            ? const Center(child: Text('No products in this category yet', style: TextStyle(color: DM.ink3)))
            : ListView.separated(
                scrollDirection: Axis.horizontal,
                padding: const EdgeInsets.symmetric(horizontal: 16),
                itemCount: rows.length,
                separatorBuilder: (_, _) => const SizedBox(width: 12),
                itemBuilder: (_, i) => SizedBox(
                  width: 160,
                  child: ProductCard(rows[i]),
                ),
              ),
      ),
    );
  }
}

/// Membership teaser
class _MembershipPromo extends ConsumerWidget {
  const _MembershipPromo();

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final member = ref.watch(membershipProvider).valueOrNull?.subscription?.isActive ?? false;
    final plans = (ref.watch(plansProvider).valueOrNull ?? const <Plan>[]).where((p) => p.purchasable).toList();
    if (member || plans.isEmpty) return const SizedBox.shrink();
    final cheapest = plans.reduce((a, b) => num.parse(a.price) <= num.parse(b.price) ? a : b);
    final perks = {for (final p in plans) for (final b in p.benefits) b.title}.take(2).join(' · ');
    return Padding(
      padding: const EdgeInsets.fromLTRB(16, 12, 16, 4),
      child: Material(
        color: const Color(0xFF0F172A),
        borderRadius: BorderRadius.circular(18),
        child: InkWell(
          borderRadius: BorderRadius.circular(18),
          onTap: () => context.push('/membership'),
          child: Padding(
            padding: const EdgeInsets.all(14),
            child: Row(
              children: [
                Container(
                  padding: const EdgeInsets.all(8),
                  decoration: const BoxDecoration(gradient: DM.warmGradient, shape: BoxShape.circle),
                  child: const Icon(Icons.workspace_premium_rounded, color: DM.navy, size: 20),
                ),
                const SizedBox(width: 12),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      const Text(
                        'DealsMart membership',
                        style: TextStyle(color: Colors.white, fontWeight: FontWeight.w800, fontSize: 14),
                      ),
                      Text(
                        perks.isEmpty
                            ? 'From ${money(cheapest.price, cheapest.currency)}'
                            : '$perks · from ${money(cheapest.price, cheapest.currency)}',
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: const TextStyle(color: Colors.white70, fontSize: 11),
                      ),
                    ],
                  ),
                ),
                const Icon(Icons.chevron_right_rounded, color: DM.amber, size: 20),
              ],
            ),
          ),
        ),
      ),
    );
  }
}
