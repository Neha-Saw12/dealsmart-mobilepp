import 'dart:async';

import 'package:flutter/foundation.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:url_launcher/url_launcher.dart';

import 'api.dart';
import 'commerce_models.dart';
import 'commerce_repositories.dart';
import 'config.dart';
import 'models.dart';
import 'payments.dart';
import 'push.dart';
import 'repositories.dart';

final configProvider = Provider<AppConfig>((_) => AppConfig.fromEnvironment());
final tokenStoreProvider = Provider<TokenStore>((_) => TokenStore());
final prefsProvider = Provider<SharedPreferences>((_) => throw UnimplementedError('overridden in main()'));

/// Connects an API client to the session: a 401 ends it; the first answer after an offline start restores it.
ApiClient connectSession(Ref ref, ApiClient api) => api
  ..onUnauthorized = (() => ref.read(sessionProvider.notifier).expired())
  ..onReachable = (() => ref.read(sessionProvider.notifier).reconnected());

final apiProvider = Provider<ApiClient>((ref) => connectSession(ref, ApiClient(ref.watch(configProvider), ref.watch(tokenStoreProvider))));

final authRepoProvider = Provider((ref) => AuthRepository(ref.watch(apiProvider)));
final catalogRepoProvider = Provider((ref) => CatalogRepository(ref.watch(apiProvider)));
final profileRepoProvider = Provider((ref) => ProfileRepository(ref.watch(apiProvider)));
final cartRepoProvider = Provider((ref) => CartRepository(ref.watch(apiProvider)));
final checkoutRepoProvider = Provider((ref) => CheckoutRepository(ref.watch(apiProvider)));
/// Opens a map link outside the app (the driver's last shared position). Tests override it.
final mapLinkOpenerProvider = Provider<Future<bool> Function(Uri)>((_) => (uri) => launchUrl(uri, mode: LaunchMode.externalApplication));

final orderRepoProvider = Provider((ref) => OrderRepository(ref.watch(apiProvider)));
final membershipRepoProvider = Provider((ref) => MembershipRepository(ref.watch(apiProvider)));
final reviewRepoProvider = Provider((ref) => ReviewRepository(ref.watch(apiProvider)));
final aftersalesRepoProvider = Provider((ref) => AftersalesRepository(ref.watch(apiProvider)));
final accountRepoProvider = Provider((ref) => AccountRepository(ref.watch(apiProvider)));
final notificationRepoProvider = Provider((ref) => NotificationRepository(ref.watch(apiProvider)));
final supportRepoProvider = Provider((ref) => SupportRepository(ref.watch(apiProvider)));
final familyRepoProvider = Provider((ref) => FamilyRepository(ref.watch(apiProvider)));
final productSubscriptionRepoProvider = Provider((ref) => ProductSubscriptionRepository(ref.watch(apiProvider)));

final currentHouseholdProvider = FutureProvider.autoDispose<Household?>((ref) => ref.watch(familyRepoProvider).getCurrentHousehold());
final householdCartProvider = FutureProvider.autoDispose.family<List<SharedCartItem>, int>((ref, hhId) => ref.watch(familyRepoProvider).getCartItems(hhId));
final householdShoppingListsProvider = FutureProvider.autoDispose.family<List<ShoppingList>, int>((ref, hhId) => ref.watch(familyRepoProvider).getShoppingLists(hhId));
final householdOrdersProvider = FutureProvider.autoDispose.family<List<Order>, int>((ref, hhId) => ref.watch(familyRepoProvider).getHouseholdOrders(hhId));

final productSubscriptionsProvider = FutureProvider.autoDispose<List<ProductSubSummary>>((ref) => ref.watch(productSubscriptionRepoProvider).list());
final productSubscriptionDetailProvider = FutureProvider.autoDispose.family<ProductSubscription, int>((ref, id) => ref.watch(productSubscriptionRepoProvider).get(id));
final subscriptionCalendarProvider = FutureProvider.autoDispose.family<List<SubscriptionCalendarEntry>, int>((ref, daysAhead) => ref.watch(productSubscriptionRepoProvider).calendar(daysAhead: daysAhead));

final pushRegistrarProvider = Provider<PushRegistrar>((_) => NoPushRegistrar());
final pushMessagesProvider = Provider<PushMessages>((_) => NoPushMessages());
final pushControllerProvider = Provider((ref) => PushController(ref));

/// Razorpay Checkout in the app; tests override it with a scripted gateway.
final paymentGatewayProvider = Provider<PaymentGateway>((_) => RazorpayGateway());
final paymentRunnerProvider = Provider((ref) => PaymentRunner(ref.watch(paymentGatewayProvider)));

/// Session state: null = signed out. `expiredNotice` tells the login screen why it appeared.
class SessionState {
  const SessionState({this.customer, this.restoring = false, this.expiredNotice = false});
  final Customer? customer;
  final bool restoring;
  final bool expiredNotice;
  bool get signedIn => customer != null;
}

class SessionController extends Notifier<SessionState> {
  final listenable = ValueNotifier<int>(0);

  @override
  SessionState build() {
    Future.microtask(restore);
    return const SessionState(restoring: true);
  }

  void _set(SessionState s) {
    if (s.signedIn) _restorePending = false;
    state = s;
    listenable.value++;
  }

  Future<void> restore() async {
    final repo = ref.read(authRepoProvider);
    if (!await repo.hasToken()) return _set(const SessionState());
    try {
      _set(SessionState(customer: await repo.me()));
    } on ApiError catch (e) {
      // offline: keep the user signed out locally but do not wipe the token unless the server rejected it; the first
      // successful request later (the shopper retries or browses) restores the session without signing in again
      if (e.isUnauthorized) await repo.logout();
      _restorePending = !e.isUnauthorized;
      _set(SessionState(expiredNotice: e.isUnauthorized));
    }
  }

  bool _restorePending = false;

  /// The server answered again after an offline start: restore the kept session once.
  void reconnected() {
    if (!_restorePending || state.signedIn || state.restoring) return;
    _restorePending = false;
    restore();
  }

  Future<void> login(String email, String password) async => _set(SessionState(customer: await ref.read(authRepoProvider).login(email, password)));

  Future<void> confirmRegistration(String email, String code, String password) async =>
      _set(SessionState(customer: await ref.read(authRepoProvider).confirmRegistration(email, code, password)));

  void updated(Customer c) => _set(SessionState(customer: c));

  Future<void> logout() async {
    _restorePending = false;
    await ref.read(pushControllerProvider).beforeSignOut();      // while the session token is still valid
    await ref.read(authRepoProvider).logout();
    _set(const SessionState());
  }

  void expired() {
    if (state.signedIn) _set(const SessionState(expiredNotice: true));
  }
}

final sessionProvider = NotifierProvider<SessionController, SessionState>(SessionController.new);

/// Selected store (non-sensitive preference). Availability always comes from the server for this store;
/// choosing a store never bypasses backend checks (the API re-validates it on every request).
class StoreController extends Notifier<int?> {
  static const key = 'dm_store_id';
  @override
  int? build() => ref.read(prefsProvider).getInt(key);

  Future<void> select(int id) async {
    await ref.read(prefsProvider).setInt(key, id);
    state = id;
  }
}

final storeProvider = NotifierProvider<StoreController, int?>(StoreController.new);

const _extraCategories = <ProductCategory>[
  ProductCategory(id: 101, name: 'Fashion', slug: 'fashion'),
  ProductCategory(id: 1011, name: "Women's Wear", slug: 'womens-wear', parentId: 101),
  ProductCategory(id: 1012, name: "Men's Wear", slug: 'mens-wear', parentId: 101),
  ProductCategory(id: 1013, name: 'Footwear & Shoes', slug: 'footwear-shoes', parentId: 101),
  ProductCategory(id: 1014, name: 'Bags & Accessories', slug: 'bags-accessories', parentId: 101),

  ProductCategory(id: 102, name: 'Beauty', slug: 'beauty'),
  ProductCategory(id: 1021, name: 'Perfumes & Deos', slug: 'perfumes-fragrances', parentId: 102),
  ProductCategory(id: 1022, name: 'Makeup & Cosmetics', slug: 'makeup-cosmetics', parentId: 102),
  ProductCategory(id: 1023, name: 'Skincare & Glow', slug: 'skincare-glow', parentId: 102),

  ProductCategory(id: 103, name: 'Electronics', slug: 'electronics'),
  ProductCategory(id: 1031, name: 'Headphones & Audio', slug: 'headphones-audio', parentId: 103),
  ProductCategory(id: 1032, name: 'Smartwatches & Wearables', slug: 'smartwatches-wearables', parentId: 103),
  ProductCategory(id: 1033, name: 'Mobile Accessories', slug: 'mobile-accessories', parentId: 103),

  ProductCategory(id: 104, name: 'Wellness & Lifestyle', slug: 'wellness_lifestyle'),
  ProductCategory(id: 1041, name: 'Wellness & Yoga', slug: 'wellness_yoga', parentId: 104),
  ProductCategory(id: 1042, name: 'Travel & Outdoor', slug: 'travel_outdoor', parentId: 104),
  ProductCategory(id: 1043, name: 'Eco-Friendly & Reusable', slug: 'eco_reusable', parentId: 104),
  ProductCategory(id: 1044, name: 'Everyday Lifestyle', slug: 'everyday_lifestyle', parentId: 104),

  ProductCategory(id: 105, name: 'Footwear', slug: 'footwear'),
  ProductCategory(id: 1051, name: 'Sneakers & Casuals', slug: 'sneakers-casuals', parentId: 105),
  ProductCategory(id: 1052, name: 'Formal & Dress Shoes', slug: 'formal-shoes', parentId: 105),
  ProductCategory(id: 1053, name: 'Sports & Running', slug: 'sports-running', parentId: 105),
  ProductCategory(id: 1054, name: 'Sandals & Slippers', slug: 'sandals-slippers', parentId: 105),
];

final branchesProvider = FutureProvider<List<Branch>>((ref) => ref.watch(catalogRepoProvider).branches());
final bannersProvider = FutureProvider.autoDispose<List<CampaignBanner>>((ref) async {
  final repo = ref.watch(catalogRepoProvider);
  final store = ref.watch(storeProvider);
  return repo.banners(locationId: store);
});
final recentlyViewedProvider = FutureProvider.autoDispose<List<Product>>((ref) async {
  final session = ref.watch(sessionProvider);
  if (!session.signedIn) return const [];
  final repo = ref.watch(catalogRepoProvider);
  final store = ref.watch(storeProvider);
  return repo.recentlyViewed(locationId: store);
});
final recommendationsProvider = FutureProvider.autoDispose<List<Product>>((ref) async {
  final repo = ref.watch(catalogRepoProvider);
  final store = ref.watch(storeProvider);
  return repo.recommendations(locationId: store);
});
final categoriesProvider = FutureProvider<List<ProductCategory>>((ref) async {
  final backend = await ref.watch(catalogRepoProvider).categories();
  final existingSlugs = backend.map((c) => c.slug).toSet();
  final needed = _extraCategories.where((c) => !existingSlugs.contains(c.slug)).toList();
  return [...backend, ...needed];
});

/// Resolves a category by ID or by matching slug from extra categories (handles placeholder IDs).
ProductCategory? resolveCategory(List<ProductCategory> all, int id) {
  final direct = all.where((c) => c.id == id).firstOrNull;
  if (direct != null) return direct;
  final placeholder = _extraCategories.where((c) => c.id == id).firstOrNull;
  if (placeholder != null) {
    final bySlug = all.where((c) => c.slug == placeholder.slug).firstOrNull;
    if (bySlug != null) return bySlug;
    if (placeholder.slug == 'wellness_lifestyle') {
      return all.where((c) => c.slug == 'lifestyle').firstOrNull;
    }
  }
  return null;
}

final selectedBranchProvider = Provider<Branch?>((ref) {
  final id = ref.watch(storeProvider);
  final list = ref.watch(branchesProvider).valueOrNull ?? const [];
  for (final b in list) {
    if (b.id == id) return b;
  }
  return null;
});

class FavoritesNotifier extends Notifier<Set<int>> {
  @override
  Set<int> build() {
    try {
      final list = ref.watch(prefsProvider).getStringList('dm_favorite_ids') ?? [];
      return list.map((e) => int.tryParse(e)).whereType<int>().toSet();
    } catch (_) {
      return {};
    }
  }

  void toggle(int id) {
    final next = Set<int>.from(state);
    if (next.contains(id)) {
      next.remove(id);
    } else {
      next.add(id);
    }
    state = next;
    try {
      ref.read(prefsProvider).setStringList('dm_favorite_ids', next.map((e) => '$e').toList());
    } catch (_) {}
  }
}

final favoritesProvider = NotifierProvider<FavoritesNotifier, Set<int>>(FavoritesNotifier.new);

final cartProvider = FutureProvider<CartView?>((ref) async {
  if (!ref.watch(sessionProvider).signedIn) return null;
  return ref.watch(cartRepoProvider).view();
});

bool onboardingSeen(SharedPreferences p) => p.getBool('dm_onboarding_seen') ?? false;

/// Live membership and the benefits in force (server-evaluated). Null when signed out.
final membershipProvider = FutureProvider<Membership?>((ref) async {
  if (!ref.watch(sessionProvider).signedIn) return null;
  return ref.watch(membershipRepoProvider).current();
});

final ordersProvider = FutureProvider.autoDispose<List<Order>>((ref) async {
  if (!ref.watch(sessionProvider).signedIn) return const [];
  return ref.watch(orderRepoProvider).list(limit: 50);
});

final orderProvider = FutureProvider.autoDispose.family<Order, int>((ref, id) => ref.watch(orderRepoProvider).get(id));

/// Customer inbox (server notifications). Refreshed when opened, on pull-to-refresh and when the app resumes.
final notificationsProvider = FutureProvider<NotificationPage?>((ref) async {
  if (!ref.watch(sessionProvider).signedIn) return null;
  return ref.watch(notificationRepoProvider).inbox();
});

final unreadCountProvider = Provider<int>((ref) => ref.watch(notificationsProvider).valueOrNull?.unread ?? 0);

/// Push token lifecycle: registered after sign-in, re-registered when FCM rotates it, removed from the server and
/// deleted on the device at sign-out (so a shared phone never receives the previous customer's notifications).
class PushController {
  PushController(this.ref);
  final Ref ref;
  String? registered;
  StreamSubscription<String>? _refresh;

  Future<void> onSignedIn() async {
    final reg = ref.read(pushRegistrarProvider);
    final repo = ref.read(notificationRepoProvider);
    try {
      final t = await reg.token();
      if (t == null) return;                        // push not configured, or permission refused
      await repo.registerDevice(t, reg.platform);
      registered = t;
      _refresh ??= reg.tokenRefresh.listen((nt) async {
        try {
          await repo.registerDevice(nt, reg.platform);
          registered = nt;
        } on ApiError {
          // retried at the next sign-in / app start
        }
      });
    } on ApiError {
      // the inbox still works; registration is retried at the next sign-in
    }
  }

  Future<void> beforeSignOut() async {
    final t = registered;
    registered = null;
    unawaited(_refresh?.cancel());                // stop re-registering; must not delay sign-out
    _refresh = null;
    if (t != null) {
      try {
        await ref.read(notificationRepoProvider).unregisterDevice(t);
      } on ApiError {
        // the server also retires tokens FCM reports as unregistered
      }
    }
    try {
      await ref.read(pushRegistrarProvider).deleteToken();
    } catch (_) {
      // best effort: a new token is issued on the next sign-in anyway
    }
  }
}
