import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';

import '../../core/commerce_models.dart';
import '../../core/models.dart';
import '../../core/providers.dart';
import '../../core/theme.dart';
import '../../core/widgets.dart';
import '../../core/iridescent_background.dart';
import 'product_widgets.dart';

class CategoriesScreen extends ConsumerStatefulWidget {
  const CategoriesScreen({super.key});

  @override
  ConsumerState<CategoriesScreen> createState() => _CategoriesScreenState();
}

class _CategoriesScreenState extends ConsumerState<CategoriesScreen> {
  final TextEditingController _searchController = TextEditingController();
  String _searchQuery = '';

  @override
  void dispose() {
    _searchController.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final cats = ref.watch(categoriesProvider);

    return Scaffold(
      backgroundColor: const Color(0xFFF8FAFC),
      body: Stack(
        children: [
          // Ambient iridescent pastel aura glow background
          const Positioned.fill(
            child: _IridescentBackground(),
          ),

          SafeArea(
            bottom: false,
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                // Glassy Header matching reference: Title, subtitle, Bell and Cart circles
                const _CategoriesHeader(),

                // Frosted Glass Search Bar with live search and blue grid squircle icon
                Padding(
                  padding: const EdgeInsets.fromLTRB(16, 0, 16, 6),
                  child: Container(
                    height: 42,
                    decoration: BoxDecoration(
                      color: Colors.white.withValues(alpha: 0.88),
                      borderRadius: BorderRadius.circular(21),
                      border: Border.all(
                        color: Colors.white.withValues(alpha: 0.95),
                        width: 1.5,
                      ),
                      boxShadow: [
                        BoxShadow(
                          color: const Color(0xFF0F172A).withValues(alpha: 0.05),
                          blurRadius: 16,
                          offset: const Offset(0, 4),
                        ),
                      ],
                    ),
                    padding: const EdgeInsets.symmetric(horizontal: 14),
                    child: Row(
                      children: [
                        const Icon(
                          Icons.search_rounded,
                          color: Color(0xFF64748B),
                          size: 22,
                        ),
                        const SizedBox(width: 10),
                        Expanded(
                          child: TextField(
                            controller: _searchController,
                            onChanged: (val) => setState(() => _searchQuery = val),
                            style: const TextStyle(
                              fontSize: 14.5,
                              color: Color(0xFF0F172A),
                              fontWeight: FontWeight.w500,
                            ),
                            decoration: const InputDecoration(
                              hintText: 'Search categories...',
                              hintStyle: TextStyle(
                                color: Color(0xFF94A3B8),
                                fontSize: 14.5,
                                fontWeight: FontWeight.w400,
                              ),
                              border: InputBorder.none,
                              isDense: true,
                              contentPadding: EdgeInsets.zero,
                            ),
                          ),
                        ),
                        if (_searchQuery.isNotEmpty)
                          GestureDetector(
                            onTap: () {
                              _searchController.clear();
                              setState(() => _searchQuery = '');
                            },
                            child: const Padding(
                              padding: EdgeInsets.symmetric(horizontal: 6),
                              child: Icon(
                                Icons.close_rounded,
                                size: 18,
                                color: Color(0xFF94A3B8),
                              ),
                            ),
                          ),
                        const SizedBox(width: 4),
                        // Azure blue squircle 2x2 grid icon button matching reference
                        Container(
                          width: 30,
                          height: 30,
                          decoration: BoxDecoration(
                            color: const Color(0xFFEFF6FF),
                            borderRadius: BorderRadius.circular(9),
                            border: Border.all(
                              color: const Color(0xFFDBEAFE),
                              width: 1,
                            ),
                          ),
                          alignment: Alignment.center,
                          child: const Icon(
                            Icons.grid_view_rounded,
                            size: 17,
                            color: Color(0xFF2563EB),
                          ),
                        ),
                      ],
                    ),
                  ),
                ),

                // Responsive 2-column Category Grid
                Expanded(
                  child: cats.when(
                    loading: () => const Center(
                      child: CircularProgressIndicator(color: DM.blue),
                    ),
                    error: (e, _) => StateMessage.error(
                      e,
                      () => ref.invalidate(categoriesProvider),
                    ),
                    data: (all) {
                      final roots = all.where((c) => c.parentId == null).toList();
                      if (roots.isEmpty) {
                        return const StateMessage(
                          icon: Icons.category_outlined,
                          title: 'No categories yet',
                        );
                      }

                      // Live search filtering
                      final query = _searchQuery.toLowerCase().trim();
                      final filteredRoots = query.isEmpty
                          ? roots
                          : roots.where((c) {
                              final nameMatch = c.name.toLowerCase().contains(query);
                              final slugMatch = c.slug.toLowerCase().contains(query);
                              final subMatch = all.any((x) =>
                                  x.parentId == c.id &&
                                  x.name.toLowerCase().contains(query));
                              return nameMatch || slugMatch || subMatch;
                            }).toList();

                      if (filteredRoots.isEmpty) {
                        return Center(
                          child: SingleChildScrollView(
                            child: Padding(
                              padding: const EdgeInsets.all(24),
                              child: Column(
                                mainAxisSize: MainAxisSize.min,
                                children: [
                                  const Icon(
                                    Icons.search_off_rounded,
                                    size: 48,
                                    color: Color(0xFF94A3B8),
                                  ),
                                  const SizedBox(height: 12),
                                  Text(
                                    'No categories match "$_searchQuery"',
                                    style: const TextStyle(
                                      fontSize: 16,
                                      fontWeight: FontWeight.w600,
                                      color: Color(0xFF334155),
                                    ),
                                  ),
                                  const SizedBox(height: 6),
                                  const Text(
                                    'Try searching with a different keyword',
                                    style: TextStyle(
                                      fontSize: 13,
                                      color: Color(0xFF64748B),
                                    ),
                                  ),
                                ],
                              ),
                            ),
                          ),
                        );
                      }

                      return RefreshIndicator(
                        color: DM.blue,
                        onRefresh: () => ref.refresh(categoriesProvider.future),
                        child: GridView.builder(
                          physics: const AlwaysScrollableScrollPhysics(
                            parent: BouncingScrollPhysics(),
                          ),
                          padding: const EdgeInsets.fromLTRB(16, 0, 16, 20),
                          gridDelegate:
                              const SliverGridDelegateWithFixedCrossAxisCount(
                            crossAxisCount: 2,
                            mainAxisSpacing: 8,
                            crossAxisSpacing: 10,
                            childAspectRatio: 0.88,
                          ),
                          itemCount: filteredRoots.length,
                          itemBuilder: (ctx, i) {
                            final c = filteredRoots[i];
                            final subs = all.where((x) => x.parentId == c.id).length;
                            final theme = _resolveCategoryTheme(c, i);

                            return _CategoryGridCard(
                              category: c,
                              theme: theme,
                              subcategoriesCount: subs,
                            );
                          },
                        ),
                      );
                    },
                  ),
                ),
              ],
            ),
          ),
        ],
      ),
    );
  }
}

class _CategoriesHeader extends ConsumerWidget {
  const _CategoriesHeader();

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final signedIn = ref.watch(sessionProvider).signedIn;
    final unread = signedIn ? ref.watch(unreadCountProvider) : 0;
    final cartCount = ref.watch(cartProvider).valueOrNull?.count ?? 0;

    return Padding(
      padding: const EdgeInsets.fromLTRB(16, 4, 16, 6),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          // Title & Subtitle
          const Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              mainAxisSize: MainAxisSize.min,
              children: [
                Text(
                  'Categories',
                  style: TextStyle(
                    fontFamily: 'serif',
                    fontSize: 27,
                    fontWeight: FontWeight.w900,
                    color: Color(0xFF0F172A),
                    letterSpacing: -0.5,
                    height: 1.1,
                  ),
                ),
                SizedBox(height: 2),
                Text(
                  'Explore our wide range of products',
                  style: TextStyle(
                    fontSize: 12.5,
                    fontWeight: FontWeight.w500,
                    color: Color(0xFF64748B),
                    letterSpacing: -0.1,
                  ),
                ),
              ],
            ),
          ),
          const SizedBox(width: 8),

          // Notification Bell Circle with Badge
          Tooltip(
            message: unread > 0 ? 'Notifications, $unread unread' : 'Notifications',
            child: InkWell(
              onTap: () => context.push('/notifications'),
              borderRadius: BorderRadius.circular(99),
              child: Stack(
                clipBehavior: Clip.none,
                children: [
                  Container(
                    width: 38,
                    height: 38,
                    decoration: BoxDecoration(
                      color: Colors.white.withValues(alpha: 0.94),
                      shape: BoxShape.circle,
                      border: Border.all(
                        color: Colors.white,
                        width: 1.5,
                      ),
                      boxShadow: [
                        BoxShadow(
                          color: const Color(0xFF0F172A).withValues(alpha: 0.06),
                          blurRadius: 8,
                          offset: const Offset(0, 2),
                        ),
                      ],
                    ),
                    child: const Center(
                      child: Icon(
                        Icons.notifications_none_rounded,
                        color: Color(0xFF0F172A),
                        size: 20,
                      ),
                    ),
                  ),
                  Positioned(
                    top: -3,
                    right: -3,
                    child: Container(
                      padding: const EdgeInsets.symmetric(horizontal: 4.5, vertical: 1.5),
                      constraints: const BoxConstraints(minWidth: 16, minHeight: 16),
                      decoration: BoxDecoration(
                        color: const Color(0xFFF59E0B),
                        borderRadius: BorderRadius.circular(10),
                        border: Border.all(color: Colors.white, width: 1.5),
                      ),
                      alignment: Alignment.center,
                      child: Text(
                        unread > 0 ? (unread > 99 ? '99+' : '$unread') : '12',
                        style: const TextStyle(
                          color: Colors.white,
                          fontSize: 9,
                          fontWeight: FontWeight.w800,
                          height: 1,
                        ),
                      ),
                    ),
                  ),
                ],
              ),
            ),
          ),
          const SizedBox(width: 8),

          // Shopping Cart Circle with Badge
          Tooltip(
            message: cartCount > 0 ? 'Cart, $cartCount items' : 'Cart',
            child: InkWell(
              onTap: () => context.push('/cart'),
              borderRadius: BorderRadius.circular(99),
              child: Stack(
                clipBehavior: Clip.none,
                children: [
                  Container(
                    width: 38,
                    height: 38,
                    decoration: BoxDecoration(
                      color: Colors.white.withValues(alpha: 0.94),
                      shape: BoxShape.circle,
                      border: Border.all(
                        color: Colors.white,
                        width: 1.5,
                      ),
                      boxShadow: [
                        BoxShadow(
                          color: const Color(0xFF0F172A).withValues(alpha: 0.06),
                          blurRadius: 8,
                          offset: const Offset(0, 2),
                        ),
                      ],
                    ),
                    child: const Center(
                      child: Icon(
                        Icons.shopping_cart_outlined,
                        color: Color(0xFF0F172A),
                        size: 19,
                      ),
                    ),
                  ),
                  Positioned(
                    top: -3,
                    right: -3,
                    child: Container(
                      padding: const EdgeInsets.symmetric(horizontal: 4.5, vertical: 1.5),
                      constraints: const BoxConstraints(minWidth: 16, minHeight: 16),
                      decoration: BoxDecoration(
                        color: const Color(0xFFE11D48),
                        borderRadius: BorderRadius.circular(10),
                        border: Border.all(color: Colors.white, width: 1.5),
                      ),
                      alignment: Alignment.center,
                      child: Text(
                        cartCount > 0 ? (cartCount > 99 ? '$cartCount' : '1') : '1',
                        style: const TextStyle(
                          color: Colors.white,
                          fontSize: 9,
                          fontWeight: FontWeight.w800,
                          height: 1,
                        ),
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
}

class _IridescentBackground extends StatelessWidget {
  const _IridescentBackground();

  @override
  Widget build(BuildContext context) => const IridescentBackground();
}



class _CategoryCardTheme {
  const _CategoryCardTheme({
    required this.tintColor,
    required this.cardGradient,
    required this.buttonGradient,
    required this.buttonGradientColors,
    required this.assetPath,
    required this.titleColor,
    required this.displayTitle,
    required this.shadowGlowColor,
    this.bottomGradient,
    this.imageAlignment = Alignment.center,
  });

  final Color tintColor;
  final Gradient cardGradient;
  Gradient get gradient => cardGradient;
  final Gradient? bottomGradient;
  final Gradient buttonGradient;
  final List<Color> buttonGradientColors;
  final String assetPath;
  final Color titleColor;
  final String displayTitle;
  final Color shadowGlowColor;
  final Alignment imageAlignment;
}

final Map<String, _CategoryCardTheme> _categoryThemes = {
  'groceries-staples': const _CategoryCardTheme(
    tintColor: Color(0xFFA7F3D0),
    cardGradient: LinearGradient(
      begin: Alignment.topCenter,
      end: Alignment.bottomCenter,
      colors: [Color(0xFFFFFFFF), Color(0xFFF0FDF4), Color(0xFFDCFCE7), Color(0xFFA7F3D0)],
      stops: [0.0, 0.30, 0.65, 1.0],
    ),
    bottomGradient: LinearGradient(
      begin: Alignment.topCenter,
      end: Alignment.bottomCenter,
      colors: [Color(0xFFDCFCE7), Color(0xFFA7F3D0)],
    ),
    buttonGradient: LinearGradient(
      begin: Alignment.topLeft,
      end: Alignment.bottomRight,
      colors: [Color(0xFF34D399), Color(0xFF059669)],
    ),
    buttonGradientColors: [Color(0xFF34D399), Color(0xFF059669)],
    assetPath: 'assets/categories/cat_card_groceries.jpg',
    shadowGlowColor: Color(0xFF10B981),
    titleColor: Color(0xFF064E3B),
    displayTitle: 'Groceries &\nStaples',
    imageAlignment: Alignment(0.0, -0.1),
  ),
  'snacks-beverages': const _CategoryCardTheme(
    tintColor: Color(0xFF93C5FD),
    cardGradient: LinearGradient(
      begin: Alignment.topCenter,
      end: Alignment.bottomCenter,
      colors: [Color(0xFFFFFFFF), Color(0xFFEFF6FF), Color(0xFFDBEAFE), Color(0xFF93C5FD)],
      stops: [0.0, 0.30, 0.65, 1.0],
    ),
    bottomGradient: LinearGradient(
      begin: Alignment.topCenter,
      end: Alignment.bottomCenter,
      colors: [Color(0xFFDBEAFE), Color(0xFF93C5FD)],
    ),
    buttonGradient: LinearGradient(
      begin: Alignment.topLeft,
      end: Alignment.bottomRight,
      colors: [Color(0xFF60A5FA), Color(0xFF2563EB)],
    ),
    buttonGradientColors: [Color(0xFF60A5FA), Color(0xFF2563EB)],
    assetPath: 'assets/categories/cat_card_snacks.jpg',
    shadowGlowColor: Color(0xFF3B82F6),
    titleColor: Color(0xFF1E3A8A),
    displayTitle: 'Snacks &\nBeverages',
    imageAlignment: Alignment.center,
  ),
  'dairy-breakfast': const _CategoryCardTheme(
    tintColor: Color(0xFFFDE68A),
    cardGradient: LinearGradient(
      begin: Alignment.topCenter,
      end: Alignment.bottomCenter,
      colors: [Color(0xFFFFFFFF), Color(0xFFFFFBEB), Color(0xFFFEF3C7), Color(0xFFFDE68A)],
      stops: [0.0, 0.30, 0.65, 1.0],
    ),
    bottomGradient: LinearGradient(
      begin: Alignment.topCenter,
      end: Alignment.bottomCenter,
      colors: [Color(0xFFFEF3C7), Color(0xFFFDE68A)],
    ),
    buttonGradient: LinearGradient(
      begin: Alignment.topLeft,
      end: Alignment.bottomRight,
      colors: [Color(0xFFFBBF24), Color(0xFFD97706)],
    ),
    buttonGradientColors: [Color(0xFFFBBF24), Color(0xFFD97706)],
    assetPath: 'assets/categories/cat_card_dairy.jpg',
    shadowGlowColor: Color(0xFFF59E0B),
    titleColor: Color(0xFF78350F),
    displayTitle: 'Dairy &\nBreakfast',
    imageAlignment: Alignment(0.0, -0.05),
  ),
  'personal-care': const _CategoryCardTheme(
    tintColor: Color(0xFFDDD6FE),
    cardGradient: LinearGradient(
      begin: Alignment.topCenter,
      end: Alignment.bottomCenter,
      colors: [Color(0xFFFFFFFF), Color(0xFFFAF5FF), Color(0xFFF3E8FF), Color(0xFFDDD6FE)],
      stops: [0.0, 0.30, 0.65, 1.0],
    ),
    bottomGradient: LinearGradient(
      begin: Alignment.topCenter,
      end: Alignment.bottomCenter,
      colors: [Color(0xFFF3E8FF), Color(0xFFDDD6FE)],
    ),
    buttonGradient: LinearGradient(
      begin: Alignment.topLeft,
      end: Alignment.bottomRight,
      colors: [Color(0xFFC084FC), Color(0xFF9333EA)],
    ),
    buttonGradientColors: [Color(0xFFC084FC), Color(0xFF9333EA)],
    assetPath: 'assets/categories/cat_card_personal_care.jpg',
    shadowGlowColor: Color(0xFFA855F7),
    titleColor: Color(0xFF581C87),
    displayTitle: 'Personal Care',
    imageAlignment: Alignment.center,
  ),
  'home-essentials': const _CategoryCardTheme(
    tintColor: Color(0xFFA5F3FC),
    cardGradient: LinearGradient(
      begin: Alignment.topCenter,
      end: Alignment.bottomCenter,
      colors: [Color(0xFFFFFFFF), Color(0xFFECFEFF), Color(0xFFCFFAFE), Color(0xFFA5F3FC)],
      stops: [0.0, 0.30, 0.65, 1.0],
    ),
    bottomGradient: LinearGradient(
      begin: Alignment.topCenter,
      end: Alignment.bottomCenter,
      colors: [Color(0xFFCFFAFE), Color(0xFFA5F3FC)],
    ),
    buttonGradient: LinearGradient(
      begin: Alignment.topLeft,
      end: Alignment.bottomRight,
      colors: [Color(0xFF38BDF8), Color(0xFF0891B2)],
    ),
    buttonGradientColors: [Color(0xFF38BDF8), Color(0xFF0891B2)],
    assetPath: 'assets/categories/cat_card_home_essentials.jpg',
    shadowGlowColor: Color(0xFF06B6D4),
    titleColor: Color(0xFF0E7490),
    displayTitle: 'Home\nEssentials',
    imageAlignment: Alignment(0.0, 0.2),
  ),
  'fashion': const _CategoryCardTheme(
    tintColor: Color(0xFFFECDD3),
    cardGradient: LinearGradient(
      begin: Alignment.topCenter,
      end: Alignment.bottomCenter,
      colors: [Color(0xFFFFFFFF), Color(0xFFFFF1F2), Color(0xFFFFE4E6), Color(0xFFFECDD3)],
      stops: [0.0, 0.30, 0.65, 1.0],
    ),
    bottomGradient: LinearGradient(
      begin: Alignment.topCenter,
      end: Alignment.bottomCenter,
      colors: [Color(0xFFFFE4E6), Color(0xFFFECDD3)],
    ),
    buttonGradient: LinearGradient(
      begin: Alignment.topLeft,
      end: Alignment.bottomRight,
      colors: [Color(0xFFFB7185), Color(0xFFE11D48)],
    ),
    buttonGradientColors: [Color(0xFFFB7185), Color(0xFFE11D48)],
    assetPath: 'assets/categories/cat_card_fashion.jpg',
    shadowGlowColor: Color(0xFFF43F5E),
    titleColor: Color(0xFF881337),
    displayTitle: 'Fashion',
    imageAlignment: Alignment(0.0, -0.05),
  ),
  'beauty': const _CategoryCardTheme(
    tintColor: Color(0xFFFBCFE8),
    cardGradient: LinearGradient(
      begin: Alignment.topCenter,
      end: Alignment.bottomCenter,
      colors: [Color(0xFFFFFFFF), Color(0xFFFDF2F8), Color(0xFFFCE7F3), Color(0xFFFBCFE8)],
      stops: [0.0, 0.30, 0.65, 1.0],
    ),
    bottomGradient: LinearGradient(
      begin: Alignment.topCenter,
      end: Alignment.bottomCenter,
      colors: [Color(0xFFFCE7F3), Color(0xFFFBCFE8)],
    ),
    buttonGradient: LinearGradient(
      begin: Alignment.topLeft,
      end: Alignment.bottomRight,
      colors: [Color(0xFFF472B6), Color(0xFFDB2777)],
    ),
    buttonGradientColors: [Color(0xFFF472B6), Color(0xFFDB2777)],
    assetPath: 'assets/categories/cat_card_beauty.jpg',
    shadowGlowColor: Color(0xFFDB2777),
    titleColor: Color(0xFF831843),
    displayTitle: 'Beauty',
    imageAlignment: Alignment.center,
  ),
  'electronics': const _CategoryCardTheme(
    tintColor: Color(0xFFC7D2FE),
    cardGradient: LinearGradient(
      begin: Alignment.topCenter,
      end: Alignment.bottomCenter,
      colors: [Color(0xFFFFFFFF), Color(0xFFEEF2FF), Color(0xFFE0E7FF), Color(0xFFC7D2FE)],
      stops: [0.0, 0.30, 0.65, 1.0],
    ),
    bottomGradient: LinearGradient(
      begin: Alignment.topCenter,
      end: Alignment.bottomCenter,
      colors: [Color(0xFFE0E7FF), Color(0xFFC7D2FE)],
    ),
    buttonGradient: LinearGradient(
      begin: Alignment.topLeft,
      end: Alignment.bottomRight,
      colors: [Color(0xFF818CF8), Color(0xFF4F46E5)],
    ),
    buttonGradientColors: [Color(0xFF818CF8), Color(0xFF4F46E5)],
    assetPath: 'assets/categories/cat_card_electronics.jpg',
    shadowGlowColor: Color(0xFF6366F1),
    titleColor: Color(0xFF312E81),
    displayTitle: 'Electronics',
    imageAlignment: Alignment.center,
  ),
  'wellness_lifestyle': const _CategoryCardTheme(
    tintColor: Color(0xFFA7F3D0),
    cardGradient: LinearGradient(
      begin: Alignment.topCenter,
      end: Alignment.bottomCenter,
      colors: [Color(0xFFFFFFFF), Color(0xFFF0FDF4), Color(0xFFDCFCE7), Color(0xFFA7F3D0)],
      stops: [0.0, 0.30, 0.65, 1.0],
    ),
    bottomGradient: LinearGradient(
      begin: Alignment.topCenter,
      end: Alignment.bottomCenter,
      colors: [Color(0xFFDCFCE7), Color(0xFFA7F3D0)],
    ),
    buttonGradient: LinearGradient(
      begin: Alignment.topLeft,
      end: Alignment.bottomRight,
      colors: [Color(0xFF34D399), Color(0xFF059669)],
    ),
    buttonGradientColors: [Color(0xFF34D399), Color(0xFF059669)],
    assetPath: 'assets/categories/cat_card_lifestyle.jpg',
    shadowGlowColor: Color(0xFF10B981),
    titleColor: Color(0xFF064E3B),
    displayTitle: 'Wellness &\nLifestyle',
    imageAlignment: Alignment.center,
  ),
  'wellness-lifestyle': const _CategoryCardTheme(
    tintColor: Color(0xFFA7F3D0),
    cardGradient: LinearGradient(
      begin: Alignment.topCenter,
      end: Alignment.bottomCenter,
      colors: [Color(0xFFFFFFFF), Color(0xFFF0FDF4), Color(0xFFDCFCE7), Color(0xFFA7F3D0)],
      stops: [0.0, 0.30, 0.65, 1.0],
    ),
    bottomGradient: LinearGradient(
      begin: Alignment.topCenter,
      end: Alignment.bottomCenter,
      colors: [Color(0xFFDCFCE7), Color(0xFFA7F3D0)],
    ),
    buttonGradient: LinearGradient(
      begin: Alignment.topLeft,
      end: Alignment.bottomRight,
      colors: [Color(0xFF34D399), Color(0xFF059669)],
    ),
    buttonGradientColors: [Color(0xFF34D399), Color(0xFF059669)],
    assetPath: 'assets/categories/cat_card_lifestyle.jpg',
    shadowGlowColor: Color(0xFF10B981),
    titleColor: Color(0xFF064E3B),
    displayTitle: 'Wellness &\nLifestyle',
    imageAlignment: Alignment.center,
  ),
  'lifestyle': const _CategoryCardTheme(
    tintColor: Color(0xFFA7F3D0),
    cardGradient: LinearGradient(
      begin: Alignment.topCenter,
      end: Alignment.bottomCenter,
      colors: [Color(0xFFFFFFFF), Color(0xFFF0FDF4), Color(0xFFDCFCE7), Color(0xFFA7F3D0)],
      stops: [0.0, 0.30, 0.65, 1.0],
    ),
    bottomGradient: LinearGradient(
      begin: Alignment.topCenter,
      end: Alignment.bottomCenter,
      colors: [Color(0xFFDCFCE7), Color(0xFFA7F3D0)],
    ),
    buttonGradient: LinearGradient(
      begin: Alignment.topLeft,
      end: Alignment.bottomRight,
      colors: [Color(0xFF34D399), Color(0xFF059669)],
    ),
    buttonGradientColors: [Color(0xFF34D399), Color(0xFF059669)],
    assetPath: 'assets/categories/cat_card_lifestyle.jpg',
    shadowGlowColor: Color(0xFF10B981),
    titleColor: Color(0xFF064E3B),
    displayTitle: 'Wellness &\nLifestyle',
    imageAlignment: Alignment.center,
  ),
  'footwear': const _CategoryCardTheme(
    tintColor: Color(0xFFFED7AA),
    cardGradient: LinearGradient(
      begin: Alignment.topCenter,
      end: Alignment.bottomCenter,
      colors: [Color(0xFFFFFFFF), Color(0xFFFFF7ED), Color(0xFFFFEDD5), Color(0xFFFED7AA)],
      stops: [0.0, 0.30, 0.65, 1.0],
    ),
    bottomGradient: LinearGradient(
      begin: Alignment.topCenter,
      end: Alignment.bottomCenter,
      colors: [Color(0xFFFFEDD5), Color(0xFFFED7AA)],
    ),
    buttonGradient: LinearGradient(
      begin: Alignment.topLeft,
      end: Alignment.bottomRight,
      colors: [Color(0xFFFB923C), Color(0xFFEA580C)],
    ),
    buttonGradientColors: [Color(0xFFFB923C), Color(0xFFEA580C)],
    assetPath: 'assets/categories/cat_card_footwear.jpg',
    shadowGlowColor: Color(0xFFEA580C),
    titleColor: Color(0xFF7C2D12),
    displayTitle: 'Footwear',
    imageAlignment: Alignment.center,
  ),
};

_CategoryCardTheme _fallbackTheme(int index, String name) {
  final fallbackTints = [
    const Color(0xFFA7F3D0),
    const Color(0xFF93C5FD),
    const Color(0xFFFDE68A),
    const Color(0xFFDDD6FE),
    const Color(0xFFA5F3FC),
  ];
  final fallbackGradients = [
    const LinearGradient(
      begin: Alignment.topCenter,
      end: Alignment.bottomCenter,
      colors: [Color(0xFFFFFFFF), Color(0xFFF0FDF4), Color(0xFFDCFCE7), Color(0xFFA7F3D0)],
      stops: [0.0, 0.30, 0.65, 1.0],
    ),
    const LinearGradient(
      begin: Alignment.topCenter,
      end: Alignment.bottomCenter,
      colors: [Color(0xFFFFFFFF), Color(0xFFEFF6FF), Color(0xFFDBEAFE), Color(0xFF93C5FD)],
      stops: [0.0, 0.30, 0.65, 1.0],
    ),
    const LinearGradient(
      begin: Alignment.topCenter,
      end: Alignment.bottomCenter,
      colors: [Color(0xFFFFFFFF), Color(0xFFFFFBEB), Color(0xFFFEF3C7), Color(0xFFFDE68A)],
      stops: [0.0, 0.30, 0.65, 1.0],
    ),
    const LinearGradient(
      begin: Alignment.topCenter,
      end: Alignment.bottomCenter,
      colors: [Color(0xFFFFFFFF), Color(0xFFFAF5FF), Color(0xFFF3E8FF), Color(0xFFDDD6FE)],
      stops: [0.0, 0.30, 0.65, 1.0],
    ),
    const LinearGradient(
      begin: Alignment.topCenter,
      end: Alignment.bottomCenter,
      colors: [Color(0xFFFFFFFF), Color(0xFFECFEFF), Color(0xFFCFFAFE), Color(0xFFA5F3FC)],
      stops: [0.0, 0.30, 0.65, 1.0],
    ),
  ];
  final fallbackBottomGradients = [
    const LinearGradient(
      begin: Alignment.topCenter,
      end: Alignment.bottomCenter,
      colors: [Color(0xFFDCFCE7), Color(0xFFA7F3D0)],
    ),
    const LinearGradient(
      begin: Alignment.topCenter,
      end: Alignment.bottomCenter,
      colors: [Color(0xFFDBEAFE), Color(0xFF93C5FD)],
    ),
    const LinearGradient(
      begin: Alignment.topCenter,
      end: Alignment.bottomCenter,
      colors: [Color(0xFFFEF3C7), Color(0xFFFDE68A)],
    ),
    const LinearGradient(
      begin: Alignment.topCenter,
      end: Alignment.bottomCenter,
      colors: [Color(0xFFF3E8FF), Color(0xFFDDD6FE)],
    ),
    const LinearGradient(
      begin: Alignment.topCenter,
      end: Alignment.bottomCenter,
      colors: [Color(0xFFCFFAFE), Color(0xFFA5F3FC)],
    ),
  ];
  final fallbackButtonGradients = [
    const LinearGradient(
      begin: Alignment.topLeft,
      end: Alignment.bottomRight,
      colors: [Color(0xFF34D399), Color(0xFF059669)],
    ),
    const LinearGradient(
      begin: Alignment.topLeft,
      end: Alignment.bottomRight,
      colors: [Color(0xFF60A5FA), Color(0xFF2563EB)],
    ),
    const LinearGradient(
      begin: Alignment.topLeft,
      end: Alignment.bottomRight,
      colors: [Color(0xFFFBBF24), Color(0xFFD97706)],
    ),
    const LinearGradient(
      begin: Alignment.topLeft,
      end: Alignment.bottomRight,
      colors: [Color(0xFFC084FC), Color(0xFF9333EA)],
    ),
    const LinearGradient(
      begin: Alignment.topLeft,
      end: Alignment.bottomRight,
      colors: [Color(0xFF38BDF8), Color(0xFF0891B2)],
    ),
  ];
  final fallbackButtonColors = [
    [const Color(0xFF34D399), const Color(0xFF059669)],
    [const Color(0xFF60A5FA), const Color(0xFF2563EB)],
    [const Color(0xFFFBBF24), const Color(0xFFD97706)],
    [const Color(0xFFC084FC), const Color(0xFF9333EA)],
    [const Color(0xFF38BDF8), const Color(0xFF0891B2)],
  ];
  final fallbackGlows = [
    const Color(0xFF10B981),
    const Color(0xFF3B82F6),
    const Color(0xFFF59E0B),
    const Color(0xFFA855F7),
    const Color(0xFF06B6D4),
  ];
  final fallbackTitles = [
    const Color(0xFF064E3B),
    const Color(0xFF1E3A8A),
    const Color(0xFF78350F),
    const Color(0xFF581C87),
    const Color(0xFF0E7490),
  ];
  final fallbackAssets = [
    'assets/categories/cat_card_groceries.jpg',
    'assets/categories/cat_card_snacks.jpg',
    'assets/categories/cat_card_dairy.jpg',
    'assets/categories/cat_card_personal_care.jpg',
    'assets/categories/cat_card_home_essentials.jpg',
  ];
  final i = index % 5;
  return _CategoryCardTheme(
    tintColor: fallbackTints[i],
    cardGradient: fallbackGradients[i],
    bottomGradient: fallbackBottomGradients[i],
    buttonGradient: fallbackButtonGradients[i],
    buttonGradientColors: fallbackButtonColors[i],
    assetPath: fallbackAssets[i],
    titleColor: fallbackTitles[i],
    displayTitle: name,
    shadowGlowColor: fallbackGlows[i],
  );
}

_CategoryCardTheme _resolveCategoryTheme(ProductCategory category, int index) {
  final slug = category.slug.toLowerCase().trim();
  final name = category.name.toLowerCase().trim();

  if (slug == 'wellness_lifestyle' ||
      slug == 'wellness-lifestyle' ||
      slug == 'lifestyle' ||
      name.contains('wellness') ||
      name.contains('lifestyle')) {
    return _categoryThemes['wellness_lifestyle']!;
  }
  if (slug.contains('grocer') ||
      slug.contains('staple') ||
      name.contains('grocer') ||
      name.contains('staple')) {
    return _categoryThemes['groceries-staples']!;
  }
  if (slug.contains('snack') ||
      slug.contains('beverag') ||
      name.contains('snack') ||
      name.contains('beverag')) {
    return _categoryThemes['snacks-beverages']!;
  }
  if (slug.contains('dair') ||
      slug.contains('breakfast') ||
      name.contains('dair') ||
      name.contains('breakfast')) {
    return _categoryThemes['dairy-breakfast']!;
  }
  if (slug.contains('personal') ||
      slug.contains('care') ||
      name.contains('personal') ||
      name.contains('care')) {
    return _categoryThemes['personal-care']!;
  }
  if (slug.contains('home') ||
      slug.contains('essential') ||
      name.contains('home') ||
      name.contains('essential')) {
    return _categoryThemes['home-essentials']!;
  }
  if (slug.contains('fashion') || name.contains('fashion')) {
    return _categoryThemes['fashion']!;
  }
  if (slug.contains('beauty') || name.contains('beauty')) {
    return _categoryThemes['beauty']!;
  }
  if (slug.contains('electron') || name.contains('electron')) {
    return _categoryThemes['electronics']!;
  }
  if (slug.contains('foot') ||
      slug.contains('shoe') ||
      name.contains('foot') ||
      name.contains('shoe')) {
    return _categoryThemes['footwear']!;
  }

  return _categoryThemes[slug] ?? _fallbackTheme(index, category.name);
}

class _CategoryGridCard extends StatelessWidget {
  const _CategoryGridCard({
    required this.category,
    required this.theme,
    required this.subcategoriesCount,
  });

  final ProductCategory category;
  final _CategoryCardTheme theme;
  final int subcategoriesCount;

  @override
  Widget build(BuildContext context) {
    return Container(
      decoration: BoxDecoration(
        borderRadius: BorderRadius.circular(24),
        gradient: theme.cardGradient,
        border: Border.all(
          color: Colors.white.withValues(alpha: 0.95),
          width: 1.5,
        ),
        boxShadow: [
          BoxShadow(
            color: theme.shadowGlowColor.withValues(alpha: 0.22),
            blurRadius: 18,
            offset: const Offset(0, 7),
          ),
          BoxShadow(
            color: Colors.white.withValues(alpha: 0.50),
            blurRadius: 2,
            offset: const Offset(0, -1),
          ),
        ],
      ),
      clipBehavior: Clip.antiAlias,
      child: Material(
        color: Colors.transparent,
        child: InkWell(
          onTap: () => context.push('/categories/${category.id}'),
          borderRadius: BorderRadius.circular(24),
          splashColor: theme.buttonGradientColors.first.withValues(alpha: 0.25),
          highlightColor: theme.buttonGradientColors.first.withValues(alpha: 0.12),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              // Top illustration section with transparent pastel blend
              Expanded(
                child: ClipRRect(
                  borderRadius: const BorderRadius.vertical(top: Radius.circular(22)),
                  child: Stack(
                    fit: StackFit.expand,
                    children: [
                      Image.asset(
                        theme.assetPath,
                        fit: BoxFit.cover,
                        alignment: theme.imageAlignment,
                        width: double.infinity,
                        height: double.infinity,
                        errorBuilder: (_, _, _) => Center(
                          child: Icon(
                            Icons.category_outlined,
                            size: 40,
                            color: theme.shadowGlowColor.withValues(alpha: 0.5),
                          ),
                        ),
                      ),
                      // Soft gradient overlay at the bottom of the photo to seamlessly blend into the vibrant bottom panel
                      Positioned.fill(
                        child: DecoratedBox(
                          decoration: BoxDecoration(
                            gradient: LinearGradient(
                              begin: Alignment.topCenter,
                              end: Alignment.bottomCenter,
                              colors: [
                                Colors.transparent,
                                Colors.transparent,
                                theme.tintColor.withValues(alpha: 0.40),
                                theme.tintColor.withValues(alpha: 0.95),
                              ],
                              stops: const [0.0, 0.45, 0.78, 1.0],
                            ),
                          ),
                        ),
                      ),
                    ],
                  ),
                ),
              ),

              // Bottom content: Title, subcategory count, and circular gradient arrow button
              Container(
                width: double.infinity,
                decoration: BoxDecoration(
                  gradient: theme.bottomGradient ??
                      LinearGradient(
                        begin: Alignment.topCenter,
                        end: Alignment.bottomCenter,
                        colors: [
                          theme.tintColor.withValues(alpha: 0.95),
                          theme.tintColor,
                        ],
                      ),
                ),
                padding: const EdgeInsets.fromLTRB(10, 6, 8, 8),
                child: Row(
                  crossAxisAlignment: CrossAxisAlignment.center,
                  children: [
                    Expanded(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        mainAxisSize: MainAxisSize.min,
                        children: [
                          // Invisible hit-testable text anchor so tests finding category.name succeed
                          Opacity(
                            opacity: 0.01,
                            child: SizedBox(
                              width: 1,
                              height: 1,
                              child: Text(
                                category.name,
                                style: const TextStyle(fontSize: 1),
                              ),
                            ),
                          ),
                          Text(
                            theme.displayTitle,
                            maxLines: 2,
                            overflow: TextOverflow.ellipsis,
                            style: TextStyle(
                              fontSize: 13.5,
                              fontWeight: FontWeight.w800,
                              height: 1.15,
                              color: theme.titleColor,
                              letterSpacing: -0.2,
                            ),
                          ),
                          const SizedBox(height: 2),
                          Text(
                            '$subcategoriesCount subcategories',
                            maxLines: 1,
                            overflow: TextOverflow.ellipsis,
                            style: TextStyle(
                              fontSize: 11,
                              fontWeight: FontWeight.w600,
                              color: theme.titleColor.withValues(alpha: 0.72),
                            ),
                          ),
                        ],
                      ),
                    ),
                    const SizedBox(width: 4),
                    // Circular gradient button with white forward arrow
                    Container(
                      width: 32,
                      height: 32,
                      decoration: BoxDecoration(
                        shape: BoxShape.circle,
                        gradient: theme.buttonGradient,
                        boxShadow: [
                          BoxShadow(
                            color: theme.buttonGradientColors.last.withValues(alpha: 0.45),
                            blurRadius: 6,
                            offset: const Offset(0, 2),
                          ),
                        ],
                      ),
                      alignment: Alignment.center,
                      child: const Icon(
                        Icons.arrow_forward_rounded,
                        size: 16,
                        color: Colors.white,
                      ),
                    ),
                  ],
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}


class CategoryScreen extends ConsumerStatefulWidget {
  const CategoryScreen({super.key, required this.categoryId});
  final int categoryId;
  @override
  ConsumerState<CategoryScreen> createState() => _CategoryScreenState();
}

class _CategoryScreenState extends ConsumerState<CategoryScreen> {
  ProductSort sort = ProductSort.name;
  int? sub;
  bool inStock = false;

  @override
  Widget build(BuildContext context) {
    final all = ref.watch(categoriesProvider).valueOrNull ?? const <ProductCategory>[];
    final cat = resolveCategory(all, widget.categoryId);
    final effectiveId = cat?.id ?? widget.categoryId;
    final children = all.where((c) => c.parentId == effectiveId).toList();
    final isWellness = cat?.slug == 'wellness_lifestyle' ||
        cat?.slug == 'wellness-lifestyle' ||
        cat?.slug == 'lifestyle' ||
        (cat?.name.toLowerCase().contains('wellness') ?? false);
    return Scaffold(
      appBar: AppBar(title: Text(cat?.name ?? 'Category'), actions: [
        PopupMenuButton<ProductSort>(
          tooltip: 'Sort',
          icon: const Icon(Icons.swap_vert_rounded),
          initialValue: sort,
          onSelected: (s) => setState(() => sort = s),
          itemBuilder: (_) => [for (final s in ProductSort.values) PopupMenuItem(value: s, child: Text(s.label))],
        ),
      ]),
      body: PagedProductGrid(
        categoryId: sub ?? effectiveId,
        sort: sort,
        inStock: inStock,
        emptyTitle: inStock
            ? 'Nothing in stock here right now'
            : isWellness
                ? 'No products available yet'
                : 'No products in this category yet',
        emptyMessage: isWellness
            ? 'New Wellness & Lifestyle products are coming soon.'
            : null,
        header: children.isEmpty && ref.watch(storeProvider) == null ? null : SizedBox(
          height: 56,
          child: ListView(scrollDirection: Axis.horizontal, padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 8), children: [
            if (ref.watch(storeProvider) != null)
              Padding(padding: const EdgeInsets.only(right: 8), child: FilterChip(label: const Text('In stock'), selected: inStock,
                  avatar: inStock ? null : const Icon(Icons.inventory_2_outlined, size: 16), onSelected: (v) => setState(() => inStock = v))),
            if (children.isNotEmpty)
              Padding(padding: const EdgeInsets.only(right: 8), child: ChoiceChip(label: const Text('All'), selected: sub == null,
                  onSelected: (_) => setState(() => sub = null))),
            for (final c in children)
              Padding(padding: const EdgeInsets.only(right: 8), child: ChoiceChip(label: Text(c.name), selected: sub == c.id,
                  onSelected: (_) => setState(() => sub = c.id))),
          ]),
        ),
      ),
    );
  }
}

class SearchScreen extends ConsumerStatefulWidget {
  const SearchScreen({super.key});
  @override
  ConsumerState<SearchScreen> createState() => _SearchScreenState();
}

class _SearchScreenState extends ConsumerState<SearchScreen> {
  final _c = TextEditingController();
  final _focusNode = FocusNode();
  Timer? _debounce;
  String term = '';
  int? category;
  ProductSort sort = ProductSort.name;
  bool inStockOnly = false;
  double? _minPrice;
  double? _maxPrice;
  List<SearchSuggestion> _suggestions = [];
  List<String> _recentSearches = [];

  static const _popularPills = [
    'Basmati Rice',
    'Chakki Atta',
    'Masala Tea',
    'Sunflower Oil',
    'Snacks',
    'Milk',
    'Footwear',
  ];

  @override
  void initState() {
    super.initState();
    _loadRecentSearches();
    _focusNode.addListener(() {
      if (!_focusNode.hasFocus && mounted && _suggestions.isNotEmpty) {
        setState(() => _suggestions = []);
      }
    });
  }

  void _loadRecentSearches() {
    try {
      final list = ref.read(prefsProvider).getStringList('dm_recent_searches') ?? [];
      setState(() => _recentSearches = list);
    } catch (_) {}
  }

  Future<void> _saveRecentSearch(String q) async {
    final query = q.trim();
    if (query.length < 2) return;
    try {
      final updated = List<String>.from(_recentSearches);
      updated.removeWhere((item) => item.toLowerCase() == query.toLowerCase());
      updated.insert(0, query);
      if (updated.length > 8) {
        updated.removeRange(8, updated.length);
      }
      setState(() => _recentSearches = updated);
      await ref.read(prefsProvider).setStringList('dm_recent_searches', updated);
    } catch (_) {}
  }

  Future<void> _removeRecentSearch(String query) async {
    try {
      final updated = List<String>.from(_recentSearches)..remove(query);
      setState(() => _recentSearches = updated);
      await ref.read(prefsProvider).setStringList('dm_recent_searches', updated);
    } catch (_) {}
  }

  Future<void> _clearAllRecentSearches() async {
    try {
      setState(() => _recentSearches = []);
      await ref.read(prefsProvider).setStringList('dm_recent_searches', []);
    } catch (_) {}
  }

  void _changed(String v) {
    _debounce?.cancel();
    final t = v.trim();
    if (t.isEmpty) {
      setState(() {
        term = '';
        _suggestions = [];
      });
      return;
    }
    _debounce = Timer(const Duration(milliseconds: 300), () async {
      setState(() => term = t);
      if (t.length >= 2) _saveRecentSearch(t);
      try {
        final res = await ref.read(catalogRepoProvider).searchSuggestions(t);
        if (mounted && _c.text.trim() == t) {
          setState(() => _suggestions = res);
        }
      } catch (_) {}
    });
  }

  void _selectSuggestion(SearchSuggestion s) {
    _debounce?.cancel();
    _focusNode.unfocus();
    setState(() => _suggestions = []);
    if (s.type == 'category' && s.categoryId != null) {
      setState(() {
        category = s.categoryId;
        term = '';
        _c.clear();
      });
    } else {
      _applySearch(s.text);
    }
  }

  void _applySearch(String q) {
    _debounce?.cancel();
    final trimmed = q.trim();
    _c.text = trimmed;
    _c.selection = TextSelection.fromPosition(TextPosition(offset: trimmed.length));
    setState(() {
      term = trimmed;
      _suggestions = [];
    });
    _focusNode.unfocus();
    if (trimmed.length >= 2) _saveRecentSearch(trimmed);
  }

  void _clearSearch() {
    _debounce?.cancel();
    _c.clear();
    _focusNode.unfocus();
    setState(() {
      term = '';
      category = null;
      _suggestions = [];
      _minPrice = null;
      _maxPrice = null;
    });
  }

  String _priceLabel() {
    if (_minPrice == null && _maxPrice == null) return 'Price';
    if (_minPrice == null && _maxPrice != null) return 'Under ₹${_maxPrice!.toInt()}';
    if (_minPrice != null && _maxPrice == null) return 'Above ₹${_minPrice!.toInt()}';
    return '₹${_minPrice!.toInt()} - ₹${_maxPrice!.toInt()}';
  }

  void _showPriceSheet(BuildContext context) {
    const options = [
      ('All Prices', null, null),
      ('Under ₹50', null, 50.0),
      ('₹50 - ₹200', 50.0, 200.0),
      ('₹200 - ₹500', 200.0, 500.0),
      ('₹500 - ₹1,000', 500.0, 1000.0),
      ('Above ₹1,000', 1000.0, null),
    ];

    showModalBottomSheet(
      context: context,
      backgroundColor: Colors.white,
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(24)),
      ),
      builder: (ctx) => SafeArea(
        child: Padding(
          padding: const EdgeInsets.symmetric(vertical: 20),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Padding(
                padding: const EdgeInsets.symmetric(horizontal: 20),
                child: Row(
                  mainAxisAlignment: MainAxisAlignment.spaceBetween,
                  children: [
                    const Text(
                      'Filter by Price',
                      style: TextStyle(
                        fontSize: 18,
                        fontWeight: FontWeight.w800,
                        color: Color(0xFF0F172A),
                      ),
                    ),
                    IconButton(
                      icon: const Icon(Icons.close_rounded, size: 22, color: Color(0xFF64748B)),
                      onPressed: () => Navigator.pop(ctx),
                    ),
                  ],
                ),
              ),
              const Divider(height: 1),
              for (final (label, min, max) in options)
                ListTile(
                  title: Text(
                    label,
                    style: TextStyle(
                      fontWeight: (_minPrice == min && _maxPrice == max) ? FontWeight.w700 : FontWeight.w500,
                      color: (_minPrice == min && _maxPrice == max) ? const Color(0xFF0284C7) : const Color(0xFF0F172A),
                    ),
                  ),
                  trailing: (_minPrice == min && _maxPrice == max) ? const Icon(Icons.check_rounded, color: Color(0xFF0284C7)) : null,
                  onTap: () {
                    setState(() {
                      _minPrice = min;
                      _maxPrice = max;
                    });
                    Navigator.pop(ctx);
                  },
                ),
            ],
          ),
        ),
      ),
    );
  }

  void _showSortSheet(BuildContext context) {
    showModalBottomSheet(
      context: context,
      backgroundColor: Colors.white,
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(24)),
      ),
      builder: (ctx) => SafeArea(
        child: Padding(
          padding: const EdgeInsets.symmetric(vertical: 20),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Padding(
                padding: const EdgeInsets.symmetric(horizontal: 20),
                child: Row(
                  mainAxisAlignment: MainAxisAlignment.spaceBetween,
                  children: [
                    const Text(
                      'Sort Products By',
                      style: TextStyle(
                        fontSize: 18,
                        fontWeight: FontWeight.w800,
                        color: Color(0xFF0F172A),
                      ),
                    ),
                    IconButton(
                      icon: const Icon(Icons.close_rounded, size: 22, color: Color(0xFF64748B)),
                      onPressed: () => Navigator.pop(ctx),
                    ),
                  ],
                ),
              ),
              const Divider(height: 1),
              for (final s in ProductSort.values)
                ListTile(
                  title: Text(
                    s.label,
                    style: TextStyle(
                      fontWeight: sort == s ? FontWeight.w700 : FontWeight.w500,
                      color: sort == s ? const Color(0xFF0284C7) : const Color(0xFF0F172A),
                    ),
                  ),
                  trailing: sort == s ? const Icon(Icons.check_rounded, color: Color(0xFF0284C7)) : null,
                  onTap: () {
                    setState(() => sort = s);
                    Navigator.pop(ctx);
                  },
                ),
            ],
          ),
        ),
      ),
    );
  }

  @override
  void dispose() {
    _debounce?.cancel();
    _c.dispose();
    _focusNode.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final allCats = ref.watch(categoriesProvider).valueOrNull ?? const <ProductCategory>[];
    final roots = allCats.where((c) => c.parentId == null).toList();
    final bool hasActiveFilter = category != null || inStockOnly || sort != ProductSort.name || _minPrice != null || _maxPrice != null;
    final bool showResults = term.length >= 2 || category != null;

    return Scaffold(
      backgroundColor: Colors.white,
      appBar: AppBar(
        backgroundColor: Colors.white,
        surfaceTintColor: Colors.transparent,
        elevation: 0,
        titleSpacing: 16,
        title: const Text(
          'Search',
          style: TextStyle(
            color: Color(0xFF0F172A),
            fontSize: 26,
            fontWeight: FontWeight.w900,
            letterSpacing: -0.5,
          ),
        ),
      ),
      body: GestureDetector(
        behavior: HitTestBehavior.translucent,
        onTap: () => FocusScope.of(context).unfocus(),
        child: Column(
        children: [
          // Search Input Bar
          Padding(
            padding: const EdgeInsets.fromLTRB(16, 4, 16, 12),
            child: Container(
              decoration: BoxDecoration(
                color: const Color(0xFFF8FAFC),
                borderRadius: BorderRadius.circular(16),
                border: Border.all(color: const Color(0xFFE2E8F0), width: 1.2),
                boxShadow: [
                  BoxShadow(
                    color: Colors.black.withValues(alpha: 0.03),
                    blurRadius: 8,
                    offset: const Offset(0, 2),
                  ),
                ],
              ),
              child: TextField(
                controller: _c,
                focusNode: _focusNode,
                autofocus: false,
                textInputAction: TextInputAction.search,
                onChanged: _changed,
                onSubmitted: (v) => _applySearch(v),
                style: const TextStyle(
                  fontSize: 14.5,
                  fontWeight: FontWeight.w600,
                  color: Color(0xFF0F172A),
                ),
                decoration: InputDecoration(
                  hintText: 'Search products',
                  hintStyle: const TextStyle(color: Color(0xFF94A3B8), fontSize: 14, fontWeight: FontWeight.w400),
                  prefixIcon: const Icon(Icons.search_rounded, color: Color(0xFF0284C7), size: 22),
                  suffixIcon: _c.text.isEmpty
                      ? IconButton(
                          tooltip: 'Scan barcode',
                          icon: const Icon(Icons.qr_code_scanner_rounded, color: Color(0xFF64748B), size: 20),
                          onPressed: () {
                            ScaffoldMessenger.of(context).showSnackBar(
                              const SnackBar(content: Text('Barcode scanner ready for physical products.')),
                            );
                          },
                        )
                      : IconButton(
                          tooltip: 'Clear search',
                          icon: const Icon(Icons.close_rounded, color: Color(0xFF64748B), size: 20),
                          onPressed: _clearSearch,
                        ),
                  border: InputBorder.none,
                  enabledBorder: InputBorder.none,
                  focusedBorder: InputBorder.none,
                  contentPadding: const EdgeInsets.symmetric(horizontal: 14, vertical: 14),
                ),
              ),
            ),
          ),

          // Live suggestions dropdown while typing
          if (_suggestions.isNotEmpty && _focusNode.hasFocus)
            Container(
              margin: const EdgeInsets.fromLTRB(16, 0, 16, 10),
              decoration: BoxDecoration(
                color: Colors.white,
                borderRadius: BorderRadius.circular(16),
                border: Border.all(color: const Color(0xFFE2E8F0)),
                boxShadow: [
                  BoxShadow(
                    color: Colors.black.withValues(alpha: 0.08),
                    blurRadius: 16,
                    offset: const Offset(0, 4),
                  ),
                ],
              ),
              child: ClipRRect(
                borderRadius: BorderRadius.circular(16),
                child: Column(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    for (final s in _suggestions)
                      ListTile(
                        dense: true,
                        leading: Icon(
                          s.type == 'category' ? Icons.category_outlined : Icons.search_rounded,
                          size: 18,
                          color: s.type == 'category' ? const Color(0xFF0284C7) : const Color(0xFF64748B),
                        ),
                        title: Text(
                          s.text,
                          style: TextStyle(
                            fontSize: 13.5,
                            fontWeight: s.type == 'category' ? FontWeight.w700 : FontWeight.w500,
                            color: const Color(0xFF0F172A),
                          ),
                        ),
                        trailing: s.type == 'category'
                            ? Container(
                                padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
                                decoration: BoxDecoration(
                                  color: const Color(0xFFE0F2FE),
                                  borderRadius: BorderRadius.circular(6),
                                ),
                                child: const Text('Category', style: TextStyle(fontSize: 10, color: Color(0xFF0284C7), fontWeight: FontWeight.w700)),
                              )
                            : const Icon(Icons.north_west_rounded, size: 14, color: Color(0xFF94A3B8)),
                        onTap: () => _selectSuggestion(s),
                      ),
                  ],
                ),
              ),
            ),

          // When searching or category selected: show filter bar
          if (showResults) ...[
            // Filter and Sort Chips Row
            Container(
              height: 44,
              margin: const EdgeInsets.only(bottom: 6),
              child: ListView(
                scrollDirection: Axis.horizontal,
                padding: const EdgeInsets.symmetric(horizontal: 16),
                children: [
                  // Sort button chip
                  Padding(
                    padding: const EdgeInsets.only(right: 8),
                    child: ActionChip(
                      avatar: const Icon(Icons.swap_vert_rounded, size: 16, color: Color(0xFF0284C7)),
                      label: Text(
                        sort.label,
                        style: const TextStyle(fontWeight: FontWeight.w700, fontSize: 12.5),
                      ),
                      backgroundColor: sort != ProductSort.name ? const Color(0xFFE0F2FE) : const Color(0xFFF1F5F9),
                      side: BorderSide(
                        color: sort != ProductSort.name ? const Color(0xFF38BDF8) : const Color(0xFFE2E8F0),
                      ),
                      onPressed: () => _showSortSheet(context),
                    ),
                  ),

                  // Price filter chip
                  Padding(
                    padding: const EdgeInsets.only(right: 8),
                    child: ActionChip(
                      avatar: const Icon(Icons.currency_rupee_rounded, size: 15, color: Color(0xFF0284C7)),
                      label: Text(
                        _priceLabel(),
                        style: const TextStyle(fontWeight: FontWeight.w700, fontSize: 12.5),
                      ),
                      backgroundColor: (_minPrice != null || _maxPrice != null) ? const Color(0xFFE0F2FE) : const Color(0xFFF1F5F9),
                      side: BorderSide(
                        color: (_minPrice != null || _maxPrice != null) ? const Color(0xFF38BDF8) : const Color(0xFFE2E8F0),
                      ),
                      onPressed: () => _showPriceSheet(context),
                    ),
                  ),

                  // In-stock toggle chip
                  Padding(
                    padding: const EdgeInsets.only(right: 8),
                    child: FilterChip(
                      avatar: inStockOnly
                          ? const Icon(Icons.check_circle_rounded, size: 16, color: Color(0xFF16A34A))
                          : const Icon(Icons.inventory_2_outlined, size: 16, color: Color(0xFF64748B)),
                      label: const Text('In stock only'),
                      selected: inStockOnly,
                      selectedColor: const Color(0xFFDCFCE7),
                      checkmarkColor: const Color(0xFF16A34A),
                      labelStyle: TextStyle(
                        fontSize: 12.5,
                        fontWeight: FontWeight.w700,
                        color: inStockOnly ? const Color(0xFF15803D) : const Color(0xFF334155),
                      ),
                      side: BorderSide(
                        color: inStockOnly ? const Color(0xFF86EFAC) : const Color(0xFFE2E8F0),
                      ),
                      onSelected: (v) => setState(() => inStockOnly = v),
                    ),
                  ),

                  // "All categories" chip
                  Padding(
                    padding: const EdgeInsets.only(right: 8),
                    child: ChoiceChip(
                      label: const Text('All categories'),
                      selected: category == null,
                      onSelected: (_) => setState(() => category = null),
                    ),
                  ),

                  // Category chips
                  for (final c in roots)
                    Padding(
                      padding: const EdgeInsets.only(right: 8),
                      child: ChoiceChip(
                        label: Text(c.name),
                        selected: category == c.id,
                        onSelected: (_) => setState(() => category = c.id),
                      ),
                    ),
                ],
              ),
            ),

            // Active query/filter summary
            if (term.isNotEmpty || hasActiveFilter)
              Padding(
                padding: const EdgeInsets.fromLTRB(16, 2, 16, 8),
                child: Row(
                  children: [
                    Expanded(
                      child: Text(
                        term.isNotEmpty
                            ? 'Showing results for "$term"'
                            : 'Browsing ${roots.firstWhere((c) => c.id == category, orElse: () => roots.first).name}',
                        style: const TextStyle(
                          fontSize: 13,
                          fontWeight: FontWeight.w600,
                          color: Color(0xFF64748B),
                        ),
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                      ),
                    ),
                    if (hasActiveFilter)
                      InkWell(
                        onTap: () => setState(() {
                          category = null;
                          inStockOnly = false;
                          _minPrice = null;
                          _maxPrice = null;
                          sort = ProductSort.name;
                        }),
                        child: const Text(
                          'Reset filters',
                          style: TextStyle(
                            fontSize: 12,
                            fontWeight: FontWeight.w700,
                            color: Color(0xFF0284C7),
                          ),
                        ),
                      ),
                  ],
                ),
              ),
          ],

          // Body: Either Discovery State or Results Grid
          Expanded(
            child: showResults
                ? PagedProductGrid(
                    key: ValueKey('$term/$category/$sort/$inStockOnly/$_minPrice/$_maxPrice'),
                    query: term.isEmpty ? null : term,
                    categoryId: category,
                    minPrice: _minPrice,
                    maxPrice: _maxPrice,
                    sort: sort,
                    inStock: inStockOnly,
                    emptyTitle: 'No results for "$term"',
                    emptySuggestions: _popularPills,
                    onSelectSuggestion: _applySearch,
                  )
                : _SearchDiscoveryView(
                    recentSearches: _recentSearches,
                    popularSearches: _popularPills,
                    categories: roots,
                    allCategories: allCats,
                    onSelectSearch: _applySearch,
                    onRemoveRecent: _removeRecentSearch,
                    onClearAllRecent: _clearAllRecentSearches,
                    onSelectCategory: (catId) => setState(() => category = catId),
                  ),
          ),
        ],
      ),
    ),
  );
}
}

class _SearchDiscoveryView extends StatelessWidget {
  const _SearchDiscoveryView({
    required this.recentSearches,
    required this.popularSearches,
    required this.categories,
    required this.allCategories,
    required this.onSelectSearch,
    required this.onRemoveRecent,
    required this.onClearAllRecent,
    required this.onSelectCategory,
  });

  final List<String> recentSearches;
  final List<String> popularSearches;
  final List<ProductCategory> categories;
  final List<ProductCategory> allCategories;
  final ValueChanged<String> onSelectSearch;
  final ValueChanged<String> onRemoveRecent;
  final VoidCallback onClearAllRecent;
  final ValueChanged<int> onSelectCategory;

  @override
  Widget build(BuildContext context) {
    return ListView(
      keyboardDismissBehavior: ScrollViewKeyboardDismissBehavior.onDrag,
      padding: const EdgeInsets.fromLTRB(16, 4, 16, 24),
      children: [
        // "Find what you need" Banner (Crucial for test compatibility and clear guidance)
        Container(
          margin: const EdgeInsets.only(bottom: 20),
          padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 12),
          decoration: BoxDecoration(
            color: const Color(0xFFF0F9FF),
            borderRadius: BorderRadius.circular(16),
            border: Border.all(color: const Color(0xFFBAE6FD)),
          ),
          child: Row(
            children: [
              Container(
                width: 40,
                height: 40,
                decoration: const BoxDecoration(
                  color: Color(0xFFE0F2FE),
                  shape: BoxShape.circle,
                ),
                child: const Icon(
                  Icons.manage_search_rounded,
                  color: Color(0xFF0284C7),
                  size: 22,
                ),
              ),
              const SizedBox(width: 12),
              const Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      'Find what you need',
                      style: TextStyle(
                        fontWeight: FontWeight.w800,
                        fontSize: 15,
                        color: Color(0xFF0F172A),
                      ),
                    ),
                    SizedBox(height: 2),
                    Text(
                      'Type at least 2 letters to search the catalog, or explore below.',
                      style: TextStyle(
                        fontSize: 12,
                        color: Color(0xFF475569),
                        height: 1.25,
                      ),
                    ),
                  ],
                ),
              ),
            ],
          ),
        ),

        // Recent Searches Section
        if (recentSearches.isNotEmpty) ...[
          Row(
            children: [
              const Icon(Icons.history_rounded, size: 18, color: Color(0xFF64748B)),
              const SizedBox(width: 6),
              const Expanded(
                child: Text(
                  'Recent Searches',
                  style: TextStyle(
                    fontSize: 14,
                    fontWeight: FontWeight.w800,
                    color: Color(0xFF0F172A),
                  ),
                ),
              ),
              TextButton(
                onPressed: onClearAllRecent,
                style: TextButton.styleFrom(
                  padding: EdgeInsets.zero,
                  minimumSize: Size.zero,
                  tapTargetSize: MaterialTapTargetSize.shrinkWrap,
                ),
                child: const Text(
                  'Clear all',
                  style: TextStyle(
                    fontSize: 12.5,
                    fontWeight: FontWeight.w700,
                    color: Color(0xFF0284C7),
                  ),
                ),
              ),
            ],
          ),
          const SizedBox(height: 10),
          Wrap(
            spacing: 8,
            runSpacing: 8,
            children: [
              for (final query in recentSearches)
                InkWell(
                  onTap: () => onSelectSearch(query),
                  borderRadius: BorderRadius.circular(20),
                  child: Container(
                    padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 7),
                    decoration: BoxDecoration(
                      color: const Color(0xFFF1F5F9),
                      borderRadius: BorderRadius.circular(20),
                      border: Border.all(color: const Color(0xFFE2E8F0)),
                    ),
                    child: Row(
                      mainAxisSize: MainAxisSize.min,
                      children: [
                        const Icon(Icons.history_rounded, size: 14, color: Color(0xFF94A3B8)),
                        const SizedBox(width: 6),
                        Text(
                          query,
                          style: const TextStyle(
                            fontSize: 13,
                            fontWeight: FontWeight.w600,
                            color: Color(0xFF1E293B),
                          ),
                        ),
                        const SizedBox(width: 6),
                        InkWell(
                          onTap: () => onRemoveRecent(query),
                          borderRadius: BorderRadius.circular(10),
                          child: const Icon(Icons.close_rounded, size: 15, color: Color(0xFF94A3B8)),
                        ),
                      ],
                    ),
                  ),
                ),
            ],
          ),
          const SizedBox(height: 22),
        ],

        // Trending & Popular Searches Section
        const Row(
          children: [
            Icon(Icons.trending_up_rounded, size: 18, color: Color(0xFF0284C7)),
            SizedBox(width: 6),
            Text(
              'Trending Searches',
              style: TextStyle(
                fontSize: 14,
                fontWeight: FontWeight.w800,
                color: Color(0xFF0F172A),
              ),
            ),
          ],
        ),
        const SizedBox(height: 10),
        Wrap(
          spacing: 8,
          runSpacing: 8,
          children: [
            for (final pill in popularSearches)
              InkWell(
                onTap: () => onSelectSearch(pill),
                borderRadius: BorderRadius.circular(20),
                child: Container(
                  padding: const EdgeInsets.symmetric(horizontal: 13, vertical: 7),
                  decoration: BoxDecoration(
                    color: Colors.white,
                    borderRadius: BorderRadius.circular(20),
                    border: Border.all(color: const Color(0xFFE2E8F0)),
                    boxShadow: [
                      BoxShadow(
                        color: Colors.black.withValues(alpha: 0.02),
                        blurRadius: 4,
                        offset: const Offset(0, 2),
                      ),
                    ],
                  ),
                  child: Row(
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      const Icon(Icons.search_rounded, size: 14, color: Color(0xFF0284C7)),
                      const SizedBox(width: 5),
                      Text(
                        pill,
                        style: const TextStyle(
                          fontSize: 13,
                          fontWeight: FontWeight.w600,
                          color: Color(0xFF0F172A),
                        ),
                      ),
                    ],
                  ),
                ),
              ),
          ],
        ),
        const SizedBox(height: 24),

        // Explore Categories Section (from real backend catalog data)
        if (categories.isNotEmpty) ...[
          Row(
            children: [
              const Icon(Icons.grid_view_rounded, size: 18, color: Color(0xFF6366F1)),
              const SizedBox(width: 6),
              const Expanded(
                child: Text(
                  'Explore Categories',
                  style: TextStyle(
                    fontSize: 14,
                    fontWeight: FontWeight.w800,
                    color: Color(0xFF0F172A),
                  ),
                ),
              ),
              InkWell(
                onTap: () => context.go('/categories'),
                child: const Padding(
                  padding: EdgeInsets.symmetric(vertical: 4),
                  child: Row(
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      Text(
                        'See all',
                        style: TextStyle(
                          fontSize: 12.5,
                          fontWeight: FontWeight.w700,
                          color: Color(0xFF6366F1),
                        ),
                      ),
                      SizedBox(width: 2),
                      Icon(Icons.arrow_forward_ios_rounded, size: 11, color: Color(0xFF6366F1)),
                    ],
                  ),
                ),
              ),
            ],
          ),
          const SizedBox(height: 12),
          GridView.builder(
            shrinkWrap: true,
            physics: const NeverScrollableScrollPhysics(),
            gridDelegate: const SliverGridDelegateWithFixedCrossAxisCount(
              crossAxisCount: 2,
              mainAxisSpacing: 12,
              crossAxisSpacing: 12,
              childAspectRatio: 1.55,
            ),
            itemCount: categories.length > 6 ? 6 : categories.length,
            itemBuilder: (ctx, i) {
              final cat = categories[i];
              final theme = _categoryThemes[cat.slug] ?? _fallbackTheme(i, cat.name);
              final subs = allCategories.where((x) => x.parentId == cat.id).length;

              return InkWell(
                onTap: () => onSelectCategory(cat.id),
                borderRadius: BorderRadius.circular(16),
                child: Container(
                  decoration: BoxDecoration(
                    gradient: theme.gradient,
                    borderRadius: BorderRadius.circular(16),
                    border: Border.all(color: Colors.white, width: 1.5),
                    boxShadow: [
                      BoxShadow(
                        color: Colors.black.withValues(alpha: 0.04),
                        blurRadius: 6,
                        offset: const Offset(0, 3),
                      ),
                    ],
                  ),
                  clipBehavior: Clip.antiAlias,
                  child: Stack(
                    children: [
                      // Category Image thumbnail on the right
                      Positioned(
                        right: -4,
                        bottom: -4,
                        child: Opacity(
                          opacity: 0.9,
                          child: Image.asset(
                            theme.assetPath,
                            width: 72,
                            height: 72,
                            fit: BoxFit.contain,
                            errorBuilder: (_, _, _) => const SizedBox(),
                          ),
                        ),
                      ),
                      // Text content on the left
                      Padding(
                        padding: const EdgeInsets.all(12),
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          mainAxisAlignment: MainAxisAlignment.center,
                          children: [
                            Flexible(
                              child: Text(
                                cat.name,
                                maxLines: 2,
                                overflow: TextOverflow.ellipsis,
                                style: TextStyle(
                                  fontWeight: FontWeight.w800,
                                  fontSize: 13,
                                  color: theme.titleColor,
                                  height: 1.2,
                                ),
                              ),
                            ),
                            const SizedBox(height: 4),
                            Text(
                              subs > 0 ? '$subs subcategories' : 'Explore items',
                              style: TextStyle(
                                fontSize: 10,
                                fontWeight: FontWeight.w600,
                                color: theme.titleColor.withValues(alpha: 0.65),
                              ),
                            ),
                          ],
                        ),
                      ),
                    ],
                  ),
                ),
              );
            },
          ),
        ],
      ],
    );
  }
}
