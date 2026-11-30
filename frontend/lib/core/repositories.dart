import 'package:dio/dio.dart';

import 'api.dart';
import 'commerce_models.dart';
import 'models.dart';

/// Repositories wrap the existing endpoints only (no invented APIs). Business rules stay on the server.
class AuthRepository {
  AuthRepository(this.api);
  final ApiClient api;

  /// Starts sign-up. The server answers the same way whether or not the e-mail already has an account (no account
  /// enumeration) and e-mails a one-time code; the account exists only after [confirmRegistration].
  Future<String> register({required String fullName, required String email, String? phone, required String password}) async =>
      (await api.send<Map<String, dynamic>>('POST', '/customer/auth/register', body: {
        'org_code': api.org, 'full_name': fullName.trim(), 'email': email.trim(),
        if (phone != null && phone.trim().isNotEmpty) 'phone': phone.trim(), 'password': password,
      }))['message'] as String;

  /// Completes sign-up with the e-mailed code (the password chosen here is the account's) and signs in.
  Future<Customer> confirmRegistration(String email, String code, String password) async {
    final r = await api.send<Map<String, dynamic>>('POST', '/customer/auth/register/confirm',
        body: {'org_code': api.org, 'email': email.trim(), 'code': code.trim().toUpperCase(), 'password': password});
    await api.tokens.write(r['access_token'] as String);
    return me();
  }

  /// Stores only the bearer token (secure storage). The password is never persisted.
  Future<Customer> login(String email, String password) async {
    final r = await api.send<Map<String, dynamic>>('POST', '/customer/auth/login',
        body: {'org_code': api.org, 'email': email.trim(), 'password': password});
    await api.tokens.write(r['access_token'] as String);
    return me();
  }

  Future<Customer> me() async => Customer.fromJson(await api.get<Map<String, dynamic>>('/customer/me'));

  Future<Customer> update({String? fullName, String? phone}) async => Customer.fromJson(await api.send<Map<String, dynamic>>(
      'PATCH', '/customer/me', body: {if (fullName != null) 'full_name': fullName.trim(), if (phone != null) 'phone': phone.trim()}));

  Future<bool> hasToken() async => (await api.tokens.read()) != null;
  Future<void> logout() => api.tokens.clear();
}

const _placeholderCategoryMapping = <int, int>{
  101: 45,
  1011: 50,
  1012: 51,
  1013: 52,
  1014: 53,
  102: 46,
  1021: 54,
  1022: 55,
  1023: 56,
  103: 47,
  1031: 57,
  1032: 58,
  1033: 59,
  104: 48,
  1041: 60,
  1042: 61,
  1043: 62,
  105: 49,
  1051: 63,
  1052: 64,
  1053: 65,
  1054: 66,
};

class CatalogRepository {
  CatalogRepository(this.api);
  final ApiClient api;
  String get _shop => '/shop/${api.org}';

  Future<List<Branch>> branches() async =>
      (await api.get<List<dynamic>>('$_shop/branches')).map((b) => Branch.fromJson(b as Map<String, dynamic>)).toList();

  Future<List<ProductCategory>> categories() async =>
      (await api.get<List<dynamic>>('$_shop/categories')).map((c) => ProductCategory.fromJson(c as Map<String, dynamic>)).toList();

  Future<List<Product>> products({int? locationId, int? categoryId, String? q, Iterable<int>? ids, double? minPrice, double? maxPrice,
      ProductSort sort = ProductSort.name, int limit = 20, int offset = 0, bool inStock = false, CancelToken? cancel}) async {
    final effectiveCategoryId = categoryId != null ? (_placeholderCategoryMapping[categoryId] ?? categoryId) : null;
    final rows = await api.get<List<dynamic>>('$_shop/products', cancel: cancel, query: {
      'location_id': locationId, 'category_id': effectiveCategoryId, 'q': (q == null || q.trim().isEmpty) ? null : q.trim(),
      if (ids != null && ids.isNotEmpty) 'ids': ids.join(','),
      if (minPrice != null) 'min_price': minPrice,
      if (maxPrice != null) 'max_price': maxPrice,
      'sort': sort.api, 'limit': limit, 'offset': offset, if (inStock && locationId != null) 'in_stock': true,
    });
    return rows.map((p) => Product.fromJson(p as Map<String, dynamic>)).toList();
  }

  Future<Product> product(int id, {int? locationId}) async =>
      Product.fromJson(await api.get<Map<String, dynamic>>('$_shop/products/$id', query: {'location_id': locationId}));

  Future<List<CampaignBanner>> banners({int? locationId}) async {
    final rows = await api.get<List<dynamic>>('$_shop/banners', query: {
      if (locationId != null) 'location_id': locationId,
    });
    return rows.map((b) => CampaignBanner.fromJson(b as Map<String, dynamic>)).toList();
  }

  Future<void> recordProductView(int productId) async {
    try {
      await api.send('POST', '/customer/recently-viewed/$productId');
    } catch (_) {
      // Non-critical, swallow failures (e.g. offline)
    }
  }

  Future<List<Product>> recentlyViewed({int? locationId, int limit = 15}) async {
    try {
      final rows = await api.get<List<dynamic>>('/customer/recently-viewed', query: {
        if (locationId != null) 'location_id': locationId,
        'limit': limit,
      });
      return rows.map((p) => Product.fromJson(p as Map<String, dynamic>)).toList();
    } catch (_) {
      return [];
    }
  }

  Future<void> clearRecentlyViewed() async {
    try {
      await api.send('DELETE', '/customer/recently-viewed');
    } catch (_) {
      // Best effort
    }
  }

  Future<List<Product>> recommendations({int? locationId, int limit = 12}) async {
    try {
      final rows = await api.get<List<dynamic>>('$_shop/recommendations', query: {
        if (locationId != null) 'location_id': locationId,
        'limit': limit,
      });
      return rows.map((p) => Product.fromJson(p as Map<String, dynamic>)).toList();
    } catch (_) {
      return [];
    }
  }

  Future<List<SearchSuggestion>> searchSuggestions(String q, {int limit = 8}) async {
    if (q.trim().isEmpty) return const [];
    try {
      final res = await api.get<Map<String, dynamic>>('$_shop/search/suggestions', query: {
        'q': q.trim(),
        'limit': limit,
      });
      final list = res['suggestions'] as List<dynamic>? ?? const [];
      return list.map((s) => SearchSuggestion.fromJson(s as Map<String, dynamic>)).toList();
    } catch (_) {
      return const [];
    }
  }
}

class ProfileRepository {
  ProfileRepository(this.api);
  final ApiClient api;

  Future<List<Address>> addresses() async =>
      (await api.get<List<dynamic>>('/customer/addresses')).map((a) => Address.fromJson(a as Map<String, dynamic>)).toList();

  Future<void> addAddress(Map<String, dynamic> body) => api.send('POST', '/customer/addresses', body: body);
  Future<void> updateAddress(int id, Map<String, dynamic> body) => api.send('PUT', '/customer/addresses/$id', body: body);
  Future<void> deleteAddress(int id) => api.send('DELETE', '/customer/addresses/$id');
}

class CartRepository {
  CartRepository(this.api);
  final ApiClient api;

  Future<CartView> view() async => CartView.fromJson(await api.get<Map<String, dynamic>>('/customer/cart'));

  /// The server validates the store, the SKU, quantity limits and stock; the app never reserves stock.
  Future<CartView> add(int locationId, int skuId, int quantity) async {
    final cart = await view();
    if (cart.locationId != locationId) {
      await api.send('PUT', '/customer/cart/location', body: {'location_id': locationId});
    }
    return CartView.fromJson(await api.send<Map<String, dynamic>>('POST', '/customer/cart/items', body: {'sku_id': skuId, 'quantity': quantity}));
  }

  Future<CartView> remove(int skuId) async => CartView.fromJson(await api.send<Map<String, dynamic>>('DELETE', '/customer/cart/items/$skuId'));
}
