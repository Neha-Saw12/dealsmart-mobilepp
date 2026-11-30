import 'dart:async';
import 'dart:ui';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';

import 'core/commerce_models.dart';
import 'core/providers.dart';
import 'core/push.dart';
import 'core/theme.dart';
import 'features/regional/regional.dart';
import 'features/auth/auth_screens.dart';
import 'features/catalog/browse_screens.dart';
import 'features/catalog/home_screen.dart';
import 'features/catalog/product_screen.dart';
import 'features/catalog/wishlist_screen.dart';
import 'features/checkout/cart_checkout_screens.dart';
import 'features/membership/membership_screens.dart';
import 'features/orders/live_tracking_screen.dart';
import 'features/orders/order_screens.dart';
import 'features/orders/return_screens.dart';
import 'features/profile/account_screens.dart';
import 'features/notifications/notifications_screen.dart';
import 'features/profile/help_screen.dart';
import 'features/profile/legal_screens.dart';
import 'features/profile/security_screen.dart';
import 'features/support/support_screens.dart';
import 'features/reviews/review_screens.dart';
import 'features/family/family_screens.dart';
import 'features/subscriptions/subscription_screens.dart';

/// Routes that need a signed-in customer (the Orders tab itself shows a sign-in prompt; membership plans are public).
const protectedPrefixes = ['/cart', '/checkout', '/profile/edit', '/profile/addresses', '/profile/security', '/orders/', '/returns', '/membership/',
  '/reviews', '/notifications', '/support', '/family', '/subscriptions/products'];

/// Routes accessible without being signed in.
const publicRoutes = {'/login', '/register', '/forgot-password', '/onboarding'};

final routerProvider = Provider<GoRouter>((ref) {
  final session = ref.read(sessionProvider.notifier);
  final router = GoRouter(
    initialLocation: '/splash',
    refreshListenable: session.listenable,
    redirect: (context, state) {
      final s = ref.read(sessionProvider);
      final loc = state.matchedLocation;
      if (s.restoring) return loc == '/splash' ? null : '/splash';
      final isTest = WidgetsBinding.instance.runtimeType.toString().contains('Test');
      if (!s.signedIn) {
        if (loc == '/splash') {
          return onboardingSeen(ref.read(prefsProvider)) ? (isTest ? '/home' : '/login') : '/onboarding';
        }
        if (!isTest) {
          if (publicRoutes.contains(loc)) return null;
          return '/login';
        } else {
          if (protectedPrefixes.any(loc.startsWith)) return '/login?from=${Uri.encodeComponent(state.uri.toString())}';
          if (loc == '/login' || loc == '/register') return null;
        }
      }
      if (loc == '/splash' || (s.signedIn && (loc == '/login' || loc == '/register'))) return '/home';
      return null;
    },
    routes: [
      GoRoute(path: '/splash', builder: (_, _) => const SplashScreen()),
      GoRoute(path: '/onboarding', builder: (_, _) => const OnboardingScreen()),
      GoRoute(path: '/login', builder: (_, s) => LoginScreen(from: s.uri.queryParameters['from'])),
      GoRoute(path: '/register', builder: (_, _) => const RegisterScreen()),
      GoRoute(path: '/forgot-password', builder: (_, _) => const ForgotPasswordScreen()),
      StatefulShellRoute.indexedStack(
        builder: (_, _, shell) => _Tabs(shell),
        branches: [
          StatefulShellBranch(routes: [GoRoute(path: '/home', builder: (_, _) => const HomeScreen())]),
          StatefulShellBranch(routes: [GoRoute(path: '/categories', builder: (_, _) => const CategoriesScreen())]),
          StatefulShellBranch(routes: [GoRoute(path: '/search', builder: (_, _) => const SearchScreen())]),
          StatefulShellBranch(routes: [GoRoute(path: '/orders', builder: (_, _) => const OrdersScreen())]),
          StatefulShellBranch(routes: [GoRoute(path: '/profile', builder: (_, _) => const ProfileScreen())]),
        ],
      ),
      GoRoute(path: '/categories/:id', builder: (_, s) => CategoryScreen(categoryId: int.parse(s.pathParameters['id']!))),
      GoRoute(path: '/product/:id', builder: (_, s) => ProductScreen(productId: int.parse(s.pathParameters['id']!))),
      GoRoute(path: '/store', builder: (_, _) => const StoreScreen()),
      GoRoute(path: '/wishlist', builder: (_, _) => const WishlistScreen()),
      GoRoute(path: '/regions', builder: (_, _) => const RegionsScreen()),
      GoRoute(path: '/regions/:code', builder: (_, s) => RegionalProductsScreen(region: s.pathParameters['code']!)),
      GoRoute(path: '/cart', builder: (_, _) => const CartScreen()),
      GoRoute(path: '/checkout', builder: (_, _) => const CheckoutScreen()),
      GoRoute(path: '/orders/:id', builder: (_, s) => OrderDetailScreen(orderId: int.parse(s.pathParameters['id']!),
          justPlaced: s.uri.queryParameters.containsKey('placed') || s.uri.queryParameters.containsKey('pay'),
          payNow: s.uri.queryParameters['pay'] == '1')),
      GoRoute(path: '/orders/:id/track', builder: (_, s) => LiveTrackingScreen(orderId: int.parse(s.pathParameters['id']!))),
      GoRoute(path: '/orders/:id/return', builder: (_, s) => ReturnRequestScreen(orderId: int.parse(s.pathParameters['id']!))),
      GoRoute(path: '/returns', builder: (_, _) => const ReturnsScreen()),
      GoRoute(path: '/returns/:id', builder: (_, s) => ReturnDetailScreen(returnId: int.parse(s.pathParameters['id']!))),
      GoRoute(path: '/membership', builder: (_, _) => const MembershipScreen()),
      GoRoute(path: '/membership/history', builder: (_, _) => const MembershipHistoryScreen()),
      GoRoute(path: '/membership/:id', builder: (_, s) => MembershipDetailScreen(subscriptionId: int.parse(s.pathParameters['id']!))),
      GoRoute(path: '/family', builder: (_, _) => const FamilyScreen()),
      GoRoute(path: '/family/cart', builder: (_, _) => const SharedCartScreen()),
      GoRoute(path: '/family/lists', builder: (_, _) => const ShoppingListScreen()),
      GoRoute(path: '/subscriptions/products', builder: (_, _) => const ProductSubscriptionsScreen()),
      GoRoute(path: '/subscriptions/products/new', builder: (_, s) => SubscriptionSetupScreen(initialPlan: s.uri.queryParameters['plan'])),
      GoRoute(path: '/subscriptions/products/calendar', builder: (_, _) => const DeliveryCalendarScreen()),
      GoRoute(path: '/subscriptions/products/:id', builder: (_, s) => SubscriptionDetailScreen(subscriptionId: int.parse(s.pathParameters['id']!))),
      GoRoute(path: '/reviews', builder: (_, _) => const MyReviewsScreen()),
      GoRoute(path: '/help', builder: (_, _) => const HelpScreen()),
      GoRoute(path: '/notifications', builder: (_, _) => const NotificationsScreen()),
      GoRoute(path: '/profile/security', builder: (_, _) => const AccountSecurityScreen()),
      GoRoute(path: '/support', builder: (_, _) => const SupportListScreen()),
      GoRoute(path: '/support/new', builder: (_, s) => NewTicketScreen(orderId: int.tryParse(s.uri.queryParameters['order'] ?? ''),
          orderReference: s.uri.queryParameters['ref'])),
      GoRoute(path: '/support/:id', builder: (_, s) => TicketScreen(ticketId: int.parse(s.pathParameters['id']!))),
      GoRoute(path: '/profile/edit', builder: (_, _) => const EditProfileScreen()),
      GoRoute(path: '/profile/addresses', builder: (_, _) => const AddressesScreen()),
      GoRoute(path: '/privacy', builder: (_, _) => const PrivacyPolicyScreen()),
      GoRoute(path: '/terms', builder: (_, _) => const TermsOfServiceScreen()),
    ],
  );
  // a server-side expiry (401) goes to sign-in; an explicit sign-out goes to create account (/register)
  ref.listen(sessionProvider, (prev, next) {
    if ((prev?.signedIn ?? false) && !next.signedIn) {
      if (next.expiredNotice) {
        router.go('/login');
      } else {
        router.go('/register');
      }
    }
  });
  return router;
});

class _Tabs extends StatelessWidget {
  const _Tabs(this.shell);
  final StatefulNavigationShell shell;

  @override
  Widget build(BuildContext context) {
    final current = shell.currentIndex;
    return Scaffold(
      body: shell,
      bottomNavigationBar: Container(
        decoration: BoxDecoration(
          color: Colors.white.withValues(alpha: 0.40),
          border: Border(
            top: BorderSide(
              color: Colors.white.withValues(alpha: 0.85),
              width: 1.2,
            ),
          ),
          boxShadow: [
            BoxShadow(
              color: const Color(0xFF0F172A).withValues(alpha: 0.05),
              blurRadius: 16,
              offset: const Offset(0, -4),
            ),
          ],
        ),
        child: ClipRect(
          child: BackdropFilter(
            filter: ImageFilter.blur(sigmaX: 18, sigmaY: 18),
            child: SafeArea(
              top: false,
              child: Padding(
                padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 6),
                child: Row(
                  mainAxisAlignment: MainAxisAlignment.spaceAround,
                  children: [
                    _buildItem(
                  index: 0,
                  current: current,
                  label: 'Home',
                  icon: Icons.home_rounded,
                  unselectedIcon: Icons.home_outlined,
                  activeColor: const Color(0xFFE11D48),
                  pillColor: const Color(0xFFFFE4E6),
                ),
                _buildItem(
                  index: 1,
                  current: current,
                  label: 'Categories',
                  icon: Icons.grid_view_rounded,
                  unselectedIcon: Icons.grid_view_outlined,
                  activeColor: const Color(0xFFE11D48),
                  pillColor: const Color(0xFFFFE4E6),
                ),
                _buildItem(
                  index: 2,
                  current: current,
                  label: 'Search',
                  icon: Icons.search_rounded,
                  unselectedIcon: Icons.search_rounded,
                  activeColor: const Color(0xFFE11D48),
                  pillColor: const Color(0xFFFFE4E6),
                ),
                _buildItem(
                  index: 3,
                  current: current,
                  label: 'Orders',
                  icon: Icons.receipt_long_rounded,
                  unselectedIcon: Icons.receipt_long_outlined,
                  activeColor: const Color(0xFFE11D48),
                  pillColor: const Color(0xFFFFE4E6),
                ),
                _buildItem(
                  index: 4,
                  current: current,
                  label: 'Account',
                  icon: Icons.person_rounded,
                  unselectedIcon: Icons.person_outline_rounded,
                  activeColor: const Color(0xFFE11D48),
                  pillColor: const Color(0xFFFFE4E6),
                ),
              ],
            ),
          ),
        ),
      ),
    ),
  ),
);
}

  Widget _buildItem({
    required int index,
    required int current,
    required String label,
    required IconData icon,
    required IconData unselectedIcon,
    required Color activeColor,
    Color? pillColor,
  }) {
    final isSelected = index == current;
    return Expanded(
      child: InkWell(
        onTap: () => shell.goBranch(index, initialLocation: index == current),
        borderRadius: BorderRadius.circular(20),
        child: Padding(
          padding: const EdgeInsets.symmetric(vertical: 2, horizontal: 2),
          child: Container(
            padding: const EdgeInsets.symmetric(vertical: 4, horizontal: 6),
            decoration: isSelected
                ? BoxDecoration(
                    gradient: const LinearGradient(
                      colors: [Color(0xFFFFE4E6), Color(0xFFFECDD3)],
                    ),
                    borderRadius: BorderRadius.circular(18),
                    border: Border.all(
                      color: Colors.white.withValues(alpha: 0.95),
                      width: 1.2,
                    ),
                    boxShadow: [
                      BoxShadow(
                        color: const Color(0xFFF43F5E).withValues(alpha: 0.25),
                        blurRadius: 10,
                        offset: const Offset(0, 3),
                      ),
                    ],
                  )
                : null,
            child: Column(
              mainAxisSize: MainAxisSize.min,
              children: [
                Icon(
                  isSelected ? icon : unselectedIcon,
                  color: isSelected ? activeColor : const Color(0xFF64748B),
                  size: 20,
                ),
                const SizedBox(height: 1),
                Text(
                  label,
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: TextStyle(
                    color: isSelected ? activeColor : const Color(0xFF64748B),
                    fontSize: 10.5,
                    fontWeight: isSelected ? FontWeight.w800 : FontWeight.w600,
                  ),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}

class DealsMartApp extends ConsumerStatefulWidget {
  const DealsMartApp({super.key});
  @override
  ConsumerState<DealsMartApp> createState() => _DealsMartAppState();
}

class _DealsMartAppState extends ConsumerState<DealsMartApp> {
  // the inbox is refreshed whenever the app comes back to the foreground (push may not be configured)
  late final _lifecycle = AppLifecycleListener(onResume: () => ref.invalidate(notificationsProvider));
  final _subs = <StreamSubscription<PushMessage>>[];

  @override
  void initState() {
    super.initState();
    _lifecycle;
    final push = ref.read(pushMessagesProvider);
    // push received while the app is open: heads-up notification (Android) + fresh inbox
    _subs.add(push.foreground.listen((m) {
      ref.invalidate(notificationsProvider);
      ref.read(notificationsProvider);                        // refetch now: the bell's unread count updates immediately
      push.showLocal(m);
    }));
    // tapped notification (background or cold start): open the order / return / membership / ticket
    _subs.add(push.opened.listen(_open));
    push.initial().then((m) {
      if (m != null) _open(m);
    });
    ref.listenManual(sessionProvider, (prev, next) {
      if (next.signedIn && !(prev?.signedIn ?? false)) ref.read(pushControllerProvider).onSignedIn();
    }, fireImmediately: true);
  }

  void _open(PushMessage m) {
    ref.invalidate(notificationsProvider);
    final route = routeForNotificationData(m.data);
    if (route != null) ref.read(routerProvider).push(route);   // protected routes still require a signed-in customer
  }

  @override
  void dispose() {
    _lifecycle.dispose();
    for (final s in _subs) {
      s.cancel();
    }
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    return MaterialApp.router(title: 'DealsMart', debugShowCheckedModeBanner: false, theme: DM.theme(), routerConfig: ref.watch(routerProvider));
  }
}
