import 'dart:convert';
import 'dart:typed_data';

import 'package:dealsmart_customer/core/api.dart';
import 'package:dealsmart_customer/core/config.dart';
import 'package:dealsmart_customer/core/providers.dart';
import 'package:dio/dio.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:shared_preferences/shared_preferences.dart';

/// In-memory token store (the real one uses the platform keychain / keystore).
class MemoryTokens extends TokenStore {
  String? token;
  @override
  Future<String?> read() async => token;
  @override
  Future<void> write(String t) async => token = t;
  @override
  Future<void> clear() async => token = null;
}

/// Deterministic stand-in for the FastAPI endpoints the app uses (test fixtures only, never shipped).
class FakeBackend implements HttpClientAdapter {
  final users = <String, Map<String, dynamic>>{};
  final pending = <String, Map<String, dynamic>>{};      // sign-ups waiting for their e-mailed code
  static const signupCode = 'ABCD2345';
  static const registerMessage = 'Check your e-mail: we sent a code to finish creating your account.';
  String? validToken;
  bool failCatalog = false;
  /// No network at all (airplane mode): every request fails before reaching the server.
  bool offline = false;
  int requests = 0;
  final cart = <int, int>{};
  int? cartStore;
  final recentlyViewedIds = <int>[];
  /// Every request as (method, path, headers) for assertions (e.g. idempotency keys, no duplicate submissions).
  final log = <(String, String, Map<String, dynamic>)>[];
  final queries = <Map<String, dynamic>>[];
  /// Extra endpoints (commerce_fake.dart). Returns null to fall through to the routes below.
  ResponseBody? Function(String method, String path, Map body, Map<String, dynamic> query, bool authed, Map<String, dynamic> headers)? extra;

  final categories = [
    {'id': 1, 'name': 'Staples', 'slug': 'staples', 'parent_id': null},
    {'id': 2, 'name': 'Rice & Atta', 'slug': 'rice-atta', 'parent_id': 1},
    {'id': 3, 'name': 'Beverages', 'slug': 'beverages', 'parent_id': null},
  ];

  List<Map<String, dynamic>> products(int? store) => [
        {'id': 10, 'name': 'Basmati Rice 5kg', 'description': 'Long grain rice.', 'category_id': 2, 'tax_rate_pct': '5.00', 'skus': [
          {'id': 100, 'code': 'RICE-5', 'barcode': null, 'attributes': {'size': '5 kg'}, 'price': '640.00', 'availability': store == null ? 'unknown' : 'available'},
          {'id': 101, 'code': 'RICE-10', 'barcode': null, 'attributes': {'size': '10 kg'}, 'price': '1220.00', 'availability': store == null ? 'unknown' : 'out_of_stock'},
        ]},
        {'id': 11, 'name': 'Chakki Atta 10kg', 'description': null, 'category_id': 2, 'tax_rate_pct': '0.00', 'skus': [
          {'id': 110, 'code': 'ATTA-10', 'barcode': '890100', 'attributes': {}, 'price': '441.00', 'availability': store == null ? 'unknown' : 'available'},
        ]},
        {'id': 12, 'name': 'Masala Tea 250g', 'description': 'Assam blend.', 'category_id': 3, 'tax_rate_pct': '5.00', 'skus': [
          {'id': 120, 'code': 'TEA-250', 'barcode': null, 'attributes': {}, 'price': '180.00', 'availability': store == null ? 'unknown' : 'out_of_stock'},
        ]},
      ];

  ResponseBody json(Object body, [int status = 200]) => _json(body, status);

  ResponseBody _json(Object body, [int status = 200]) =>
      ResponseBody.fromString(jsonEncode(body), status, headers: {'content-type': ['application/json']});

  @override
  Future<ResponseBody> fetch(RequestOptions o, Stream<Uint8List>? _, Future<void>? _) async {
    requests++;
    if (offline) throw DioException(requestOptions: o, type: DioExceptionType.connectionError);
    final path = o.path.replaceFirst(RegExp(r'^.*/api/v1'), '');
    final q = o.queryParameters;
    final body = o.data is Map ? o.data as Map : (o.data is String && (o.data as String).isNotEmpty ? jsonDecode(o.data as String) as Map : const {});
    final authed = o.headers['Authorization'] == 'Bearer $validToken' && validToken != null;
    log.add((o.method, path, Map.of(o.headers)));
    queries.add(Map.of(q));
    final handled = extra?.call(o.method, path, body, q, authed, o.headers);
    if (handled != null) return handled;
    if (path.startsWith('/shop/') && failCatalog) return _json({'detail': 'Traceback: psycopg.OperationalError at db-host-01'}, 500);
    switch ((o.method, path)) {
      case ('GET', '/shop/DM/branches'):
        return _json([{'id': 7, 'name': 'Banjara Hills', 'city': 'Hyderabad', 'pickup': true, 'delivery': true, 'currency': 'INR'}]);
      case ('GET', '/shop/DM/banners'):
        return _json([
          {
            'id': 1,
            'title': 'Groceries for a Healthier Tomorrow',
            'subtitle': 'Fresh produce, daily essentials\nand more at great prices.',
            'tag': 'FRESHNESS DELIVERED',
            'cta_label': 'Shop Now',
            'destination_type': 'category',
            'destination_target': '2',
            'image_url': 'assets/banners/fresh_groceries.jpg',
            'badge_text': 'FEATURED',
            'is_active': true,
            'priority': 10,
          }
        ]);
      case ('GET', '/shop/DM/categories'):
        return _json(categories);
      case ('GET', '/shop/DM/recommendations'):
        var rows = products(q['location_id'] as int?);
        if (recentlyViewedIds.isNotEmpty) {
          final viewedCats = rows
              .where((p) => recentlyViewedIds.contains(p['id']))
              .map((p) => p['category_id'])
              .toSet();
          rows.sort((a, b) {
            final aMatch = viewedCats.contains(a['category_id']) ? 1 : 0;
            final bMatch = viewedCats.contains(b['category_id']) ? 1 : 0;
            return bMatch.compareTo(aMatch);
          });
        }
        final lim = q['limit'] as int? ?? 12;
        return _json(rows.take(lim).toList());
      case ('GET', '/shop/DM/search/suggestions'):
        final term = (q['q'] as String?)?.toLowerCase().trim() ?? '';
        final suggestions = <Map<String, dynamic>>[];
        for (final c in categories) {
          if ((c['name'] as String).toLowerCase().contains(term)) {
            suggestions.add({'id': c['id'], 'text': c['name'], 'type': 'category', 'category_id': c['id']});
          }
        }
        for (final p in products(q['location_id'] as int?)) {
          final name = (p['name'] as String).toLowerCase();
          if (name.contains(term) || (term.length >= 4 && term.endsWith('s') && name.contains(term.substring(0, term.length - 1)))) {
            suggestions.add({'id': p['id'], 'text': p['name'], 'type': 'product', 'category_id': p['category_id']});
          }
        }
        return _json({'query': term, 'suggestions': suggestions.take(8).toList()});
      case ('GET', '/shop/DM/products'):
        var rows = products(q['location_id'] as int?);
        final idsStr = q['ids'] as String?;
        if (idsStr != null && idsStr.isNotEmpty) {
          final idSet = idsStr.split(',').map((s) => int.tryParse(s.trim())).whereType<int>().toSet();
          rows = rows.where((p) => idSet.contains(p['id'])).toList();
        }
        final cat = q['category_id'];
        if (cat != null) {
          final ids = {cat, ...categories.where((c) => c['parent_id'] == cat).map((c) => c['id'])};
          rows = rows.where((p) => ids.contains(p['category_id'])).toList();
        }
        final term = (q['q'] as String?)?.toLowerCase();
        if (term != null) {
          rows = rows.where((p) {
            final name = (p['name'] as String).toLowerCase();
            if (name.contains(term)) return true;
            if (term.length >= 4 && term.endsWith('s') && name.contains(term.substring(0, term.length - 1))) return true;
            return false;
          }).toList();
        }
        final minP = q['min_price'] is num ? (q['min_price'] as num).toDouble() : (q['min_price'] != null ? double.tryParse('${q['min_price']}') : null);
        final maxP = q['max_price'] is num ? (q['max_price'] as num).toDouble() : (q['max_price'] != null ? double.tryParse('${q['max_price']}') : null);
        if (minP != null) {
          rows = rows.where((p) {
            final skus = p['skus'] as List<dynamic>? ?? const [];
            return skus.any((s) => (double.tryParse('${s['price']}') ?? 0) >= minP);
          }).toList();
        }
        if (maxP != null) {
          rows = rows.where((p) {
            final skus = p['skus'] as List<dynamic>? ?? const [];
            return skus.any((s) => (double.tryParse('${s['price']}') ?? 0) <= maxP);
          }).toList();
        }
        final off = q['offset'] as int? ?? 0, lim = q['limit'] as int? ?? 20;
        return _json(rows.skip(off).take(lim).toList());
      case ('POST', '/customer/auth/register'):
        // like the API: the same 202 for new and existing e-mails; a new one becomes a pending sign-up with an e-mailed code
        if (!users.containsKey(body['email'])) {
          pending[body['email'] as String] = {'id': users.length + pending.length + 1, 'full_name': body['full_name'], 'email': body['email'],
            'phone': body['phone'], 'email_verified': true, 'phone_verified': false, 'created_at': '2026-10-09T10:00:00Z'};
        }
        return _json({'status': 'accepted', 'message': registerMessage}, 202);
      case ('POST', '/customer/auth/register/confirm'):
        final p = pending[body['email']];
        if (p == null || body['code'] != signupCode) return _json({'detail': 'The code is invalid or has expired. Request a new one.'}, 400);
        users[body['email'] as String] = {...pending.remove(body['email'])!, 'password': body['password']};
        validToken = 'tok-${p['id']}';
        return _json({'access_token': validToken, 'token_type': 'bearer'});
      case ('POST', '/customer/auth/login'):
        final u = users[body['email']];
        if (u == null || u['password'] != body['password']) return _json({'detail': 'Invalid credentials'}, 401);
        validToken = 'tok-${u['id']}';
        return _json({'access_token': validToken, 'token_type': 'bearer'});
      case ('GET', '/customer/me'):
        if (!authed) return _json({'detail': 'Not authenticated'}, 401);
        return _json(Map.of(users.values.firstWhere((u) => 'tok-${u['id']}' == validToken))..remove('password'));
      case ('GET', '/customer/cart'):
        if (!authed) return _json({'detail': 'Not authenticated'}, 401);
        return _json({'location_id': cartStore, 'notice': 'Prices are estimates until checkout.', 'estimate': null,
          'items': [for (final e in cart.entries) {'sku_id': e.key, 'quantity': e.value, 'status': 'available'}]});
      case ('PUT', '/customer/cart/location'):
        if (!authed) return _json({'detail': 'Not authenticated'}, 401);
        cartStore = body['location_id'] as int;
        return _json({'location_id': cartStore, 'items': [], 'notice': ''});
      case ('POST', '/customer/cart/items'):
        if (!authed) return _json({'detail': 'Not authenticated'}, 401);
        cart.update(body['sku_id'] as int, (v) => v + (body['quantity'] as int), ifAbsent: () => body['quantity'] as int);
        return _json({'location_id': cartStore, 'notice': '', 'estimate': null,
          'items': [for (final e in cart.entries) {'sku_id': e.key, 'quantity': e.value, 'status': 'available'}]});
      case ('GET', '/customer/recently-viewed'):
        if (!authed) return _json({'detail': 'Not authenticated'}, 401);
        final prods = products(q['location_id'] as int?);
        final ordered = <Map<String, dynamic>>[];
        for (final id in recentlyViewedIds) {
          final match = prods.where((p) => p['id'] == id).firstOrNull;
          if (match != null) ordered.add(match);
        }
        return _json(ordered);
      case ('DELETE', '/customer/recently-viewed'):
        if (!authed) return _json({'detail': 'Not authenticated'}, 401);
        recentlyViewedIds.clear();
        return ResponseBody.fromString('', 204);
    }
    final rvMatch = RegExp(r'^/customer/recently-viewed/(\d+)$').firstMatch(path);
    if (o.method == 'POST' && rvMatch != null) {
      if (!authed) return _json({'detail': 'Not authenticated'}, 401);
      final id = int.parse(rvMatch.group(1)!);
      recentlyViewedIds.remove(id);
      recentlyViewedIds.insert(0, id);
      return _json({'status': 'ok'});
    }
    final m = RegExp(r'^/shop/DM/products/(\d+)$').firstMatch(path);
    if (o.method == 'GET' && m != null) {
      final p = products(q['location_id'] as int?).where((p) => p['id'] == int.parse(m.group(1)!));
      return p.isEmpty ? _json({'detail': 'Product not found'}, 404) : _json(p.first);
    }
    return _json({'detail': 'Not Found'}, 404);
  }

  @override
  void close({bool force = false}) {}
}

Future<List<Override>> testOverrides(FakeBackend backend, {MemoryTokens? tokens, Map<String, Object> prefs = const {}}) async {
  SharedPreferences.setMockInitialValues(prefs);
  final p = await SharedPreferences.getInstance();
  final t = tokens ?? MemoryTokens();
  const cfg = AppConfig(apiBaseUrl: 'http://localhost:8000', orgCode: 'DM');
  return [
    prefsProvider.overrideWithValue(p),
    configProvider.overrideWithValue(cfg),
    tokenStoreProvider.overrideWithValue(t),
    apiProvider.overrideWith((ref) => connectSession(ref, ApiClient(cfg, t, dio: Dio()..httpClientAdapter = backend))),
  ];
}
