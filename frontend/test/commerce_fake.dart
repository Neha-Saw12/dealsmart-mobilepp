import 'dart:async';
import 'dart:convert';

import 'package:dealsmart_customer/core/commerce_models.dart';
import 'package:dealsmart_customer/core/commerce_repositories.dart';
import 'package:dealsmart_customer/core/payments.dart';
import 'package:dio/dio.dart';


import 'fake_backend.dart';

/// Test-only stand-in for the commerce endpoints (checkout, orders, payments, memberships, reviews, feedback, returns).
/// Response shapes follow the FastAPI schemas (OrderOut, CheckoutPaymentOut, SubscriptionOut, ReturnOut ...). Never shipped.
class CommerceFake {
  CommerceFake(this.b) {
    b.extra = _handle;
  }
  final FakeBackend b;

  final orders = <int, Map<String, dynamic>>{};
  /// GET /customer/orders/{id}/delivery (null when no driver is assigned, like the API)
  final orderDeliveries = <int, Map<String, dynamic>>{};
  final orderKeys = <String, int>{};
  final addresses = <Map<String, dynamic>>[
    {'id': 3, 'label': 'Home', 'recipient_name': 'Asha Rao', 'phone': '+919000000001', 'line1': '12 Road No 2', 'line2': null,
      'city': 'Hyderabad', 'state': 'TS', 'postal_code': '500034', 'is_default': true},
  ];
  /// What the server's payment state becomes after a verify call ('paid' = signature accepted).
  String verifyResult = 'paid';
  bool verifyFails = false;
  int paymentStarts = 0;
  final plans = [
    {'id': 1, 'code': 'GOLD-3', 'name': 'Gold 3 months', 'description': 'Free delivery and points', 'duration_months': 3, 'currency': 'INR',
      'price': '299.00', 'tax_rate_pct': '18.00', 'prices_include_tax': true, 'amount_minor': 29900, 'tax_minor': 4561, 'status': 'active',
      'effective_from': null, 'effective_until': null, 'grace_days': 0, 'refund_window_days': 7,
      'benefits': [{'kind': 'free_delivery', 'title': 'Free delivery', 'config': {'min_order_value': '199.00'}}, {'kind': 'loyalty', 'title': 'Member points', 'config': {}}],
      'purchasable': true, 'live_subscribers': null, 'created_at': null, 'updated_at': null},
  ];
  Map<String, dynamic>? sub;
  final subPayments = <Map<String, dynamic>>[];
  final reviews = <Map<String, dynamic>>[
    {'id': 50, 'product_id': 10, 'product_name': 'Basmati Rice 5kg', 'rating': 4, 'title': 'Good grain', 'body': 'Cooks well.', 'status': 'published',
      'author': 'Ravi K.', 'verified_purchase': true, 'edit_count': 0, 'edited_at': null, 'report_count': null, 'moderation_note': null,
      'admin_response': null, 'responded_at': null, 'created_at': '2026-10-01T10:00:00Z'},
  ];
  final feedback = <Map<String, dynamic>>[];
  final returns = <Map<String, dynamic>>[];
  final returnBodies = <Map>[];
  final notifications = <Map<String, dynamic>>[];
  final devices = <Map>[];
  final tickets = <Map<String, dynamic>>[];
  final ticketKeys = <String, int>{};
  String? resetCode;                 // what the "e-mail" would contain
  int resumeCalls = 0;
  String resumeStatus = 'created';
  bool emailVerified = false;

  Map<String, dynamic> _sku(int id) {
    for (final p in b.products(7)) {
      for (final s in p['skus'] as List) {
        if (s['id'] == id) return {...(s as Map<String, dynamic>), 'product_name': p['name']};
      }
    }
    throw StateError('unknown sku $id');
  }

  List<Map<String, dynamic>> _lines() => [
        for (final e in b.cart.entries)
          () {
            final s = _sku(e.key);
            final total = (double.parse(s['price'] as String) * e.value).toStringAsFixed(2);
            return {'sku_id': e.key, 'sku_code': s['code'], 'product_name': s['product_name'], 'quantity': e.value, 'unit_price': s['price'],
              'tax_rate_pct': '0', 'line_subtotal': total, 'line_tax': '0.00', 'line_discount': '0.00', 'line_total': total,
              'status': s['availability'] == 'available' ? 'available' : 'out_of_stock', 'sellable': true};
          }(),
      ];

  String _sum(List<Map<String, dynamic>> lines) => lines.fold(0.0, (a, l) => a + double.parse(l['line_total'] as String)).toStringAsFixed(2);

  Map<String, dynamic> _quote(Map body) {
    final lines = _lines();
    final delivery = body['fulfillment_type'] == 'delivery';
    final member = sub?['status'] == 'active' && delivery;
    final cCode = (body['coupon_code'] as String?)?.toUpperCase().trim();
    double discount = 0.0;
    Map<String, dynamic>? couponInfo;
    if (cCode == 'WELCOME50') {
      discount = 50.0;
      couponInfo = {'valid': true, 'code': 'WELCOME50', 'title': 'Flat ₹50 OFF', 'description': 'Flat ₹50 off on orders of ₹199 or more', 'discount': '50.00'};
    } else if (cCode == 'DEAL10') {
      final subtotal = double.parse(_sum(lines));
      discount = (subtotal * 0.10).clamp(0.0, 100.0);
      couponInfo = {'valid': true, 'code': 'DEAL10', 'title': '10% OFF', 'description': '10% off up to ₹100', 'discount': discount.toStringAsFixed(2)};
    } else if (cCode == 'FREESHIP') {
      couponInfo = {'valid': true, 'code': 'FREESHIP', 'title': 'Free Delivery', 'description': 'Free Delivery', 'discount': '0.00', 'waive_delivery_fee': true};
    }
    final fee = (delivery && !member && couponInfo?['waive_delivery_fee'] != true) ? 40.0 : 0.0;
    final grand = (double.parse(_sum(lines)) - discount + fee).clamp(0.0, double.infinity).toStringAsFixed(2);
    final ok = lines.every((l) => l['status'] == 'available');
    return {
      'location_id': 7, 'fulfillment_type': body['fulfillment_type'], 'payment_method': body['payment_method'], 'delivery_address': null,
      'lines': lines, 'subtotal': _sum(lines), 'tax_total': '0.00', 'discount_total': discount.toStringAsFixed(2), 'delivery_fee': fee.toStringAsFixed(2),
      'grand_total': grand, 'currency': 'INR', 'prices_include_tax': true, 'can_place_order': ok,
      'issues': [for (final l in lines) if (l['status'] != 'available') '${l['sku_code']}: ${l['status']}'],
      'checkout_token': 'tok-${lines.length}-$grand-${body['payment_method']}', 'expires_at': 1791798000,   // epoch seconds, like the API
      'membership_benefit': member ? {'subscription_id': sub!['id'], 'applied': true, 'benefit': 'free_delivery'} : null,
      'coupon': couponInfo, 'coupon_code': cCode,
    };
  }

  Map<String, dynamic> makeOrder(int id, {String status = 'placed', String method = 'cash_on_delivery', String pay = 'pending',
      String fulfillment = 'delivery'}) {
    final lines = _lines().isEmpty ? [
      {'sku_id': 110, 'sku_code': 'ATTA-10', 'product_name': 'Chakki Atta 10kg', 'quantity': 2, 'unit_price': '441.00', 'tax_rate_pct': '0',
        'line_subtotal': '882.00', 'line_tax': '0.00', 'line_discount': '0.00', 'line_total': '882.00', 'status': 'available', 'sellable': true}
    ] : _lines();
    final o = {
      'id': id, 'reference': 'DM-HYD-${1000 + id}', 'channel': 'app', 'location_id': 7, 'fulfillment_type': fulfillment, 'status': status,
      'payment_method': method, 'payment_status': pay, 'payment_reference': null, 'refund_required': false, 'subtotal': _sum(lines),
      'tax_total': '0.00', 'discount_total': '0.00', 'delivery_fee': fulfillment == 'delivery' ? '40.00' : '0.00',
      'grand_total': (double.parse(_sum(lines)) + (fulfillment == 'delivery' ? 40 : 0)).toStringAsFixed(2), 'currency': 'INR',
      'prices_include_tax': true, 'reservation_state': 'held', 'reservation_expires_at': '2026-10-12T13:00:00Z', 'customer_id': 1,
      'customer_name': 'Asha Rao', 'customer_email': 'asha@example.com', 'customer_phone': null,
      'delivery_address': fulfillment == 'delivery' ? {'recipient_name': 'Asha Rao', 'line1': '12 Road No 2', 'city': 'Hyderabad', 'postal_code': '500034'} : null,
      'customer_note': null, 'cancel_reason': null,
      'items': [for (final (i, l) in lines.indexed) {...l, 'id': 900 + i, 'picked_quantity': 0}],
      'open_exceptions': 0, 'created_at': '2026-10-12T09:00:00Z', 'updated_at': '2026-10-12T09:05:00Z', 'version': 1, 'membership_benefit': null,
    };
    orders[id] = o;
    return o;
  }

  Map<String, dynamic> _cartView() {
    final lines = _lines();
    return {'location_id': b.cartStore, 'notice': 'Prices are estimates until checkout.', 'items': lines,
      'estimate': lines.isEmpty ? null : {'subtotal': _sum(lines), 'tax_total': '0.00', 'discount_total': '0.00', 'delivery_fee': '0.00',
        'grand_total': _sum(lines), 'currency': 'INR'}};
  }

  Map<String, dynamic> _paymentView(Map<String, dynamic> o) => {
        'order_id': o['id'], 'payment_method': o['payment_method'], 'payment_status': o['payment_status'], 'amount_minor': 92200,
        'currency': 'INR', 'attempts': const [], 'refunds': const [], 'final': o['payment_status'] == 'paid' || o['payment_status'] == 'cancelled',
      };

  Map<String, dynamic> _sub() => sub!;

  ResponseBody? _handle(String m, String path, Map body, Map<String, dynamic> q, bool authed, Map<String, dynamic> headers) {
    final j = b.json;
    if (path.startsWith('/customer') && !path.startsWith('/customer/auth') && !authed) return j({'detail': 'Not authenticated'}, 401);
    String? idem() => headers['Idempotency-Key'] as String?;
    final id = int.tryParse(RegExp(r'/(\d+)').firstMatch(path)?.group(1) ?? '');
    switch ((m, path)) {
      case ('GET', '/customer/cart'):
        return j(_cartView());
      case ('DELETE', '/customer/cart'):
        b.cart.clear();
        return j(_cartView());
      case ('GET', '/customer/addresses'):
        return j(addresses);
      case ('POST', '/customer/addresses'):
        final a = {...body.cast<String, dynamic>(), 'id': 3 + addresses.length};
        if (a['is_default'] == true) {
          for (final x in addresses) {
            x['is_default'] = false;
          }
        }
        addresses.add(a);
        return j(a, 201);
      case ('POST', '/customer/checkout/preview'):
        if (body['fulfillment_type'] == 'delivery' && body['payment_method'] == 'pay_at_pickup') {
          return j({'detail': 'Delivery orders are paid online or on delivery'}, 422);
        }
        return j(_quote(body));
      case ('POST', '/customer/orders'):
        final key = idem();
        if (key == null) return j({'detail': [{'loc': ['header', 'Idempotency-Key'], 'msg': 'Field required'}]}, 422);
        if (orderKeys.containsKey(key)) return j(orders[orderKeys[key]]!, 200);
        final oid = 40 + orders.length;
        final o = makeOrder(oid, method: body['payment_method'] as String, fulfillment: body['fulfillment_type'] as String);
        orderKeys[key] = oid;
        b.cart.clear();
        return j(o, 201);
      case ('GET', '/customer/orders'):
        return j(orders.values.toList().reversed.toList());
      case ('GET', '/customer/invoices'):
        return j(const []);
      case ('GET', '/customer/subscriptions/current'):
        final s = sub;
        return j({'subscription': s, 'benefits': s != null && s['status'] == 'active' ? s['benefits'] : const []});
      case ('GET', '/customer/subscriptions'):
        return j([?sub]);
      case ('POST', '/customer/subscriptions'):
        if (idem() == null) return j({'detail': 'Idempotency-Key required'}, 422);
        if (sub != null) return j({'detail': {'message': 'You already have a membership; renew or cancel it instead'}}, 409);
        final p = plans.first;
        sub = {'id': 5, 'customer_id': 1, 'customer_name': null, 'customer_email': null, 'plan_id': p['id'], 'plan_name': p['name'],
          'status': 'pending_payment', 'duration_months': 3, 'currency': 'INR', 'price_minor': 29900, 'tax_minor': 4561, 'benefits': p['benefits'],
          'started_at': null, 'current_period_start': null, 'current_period_end': null, 'cancel_at_period_end': false, 'cancellation_requested': false,
          'cancel_reason': null, 'cancelled_at': null, 'renewals': 0, 'grace_days': 0, 'refund_window_days': 7, 'renewal_open': false,
          'renewal_due': false, 'created_at': '2026-10-12T09:00:00Z'};
        subPayments.add({'id': 70, 'kind': 'initial', 'amount_minor': 29900, 'currency': 'INR', 'provider': 'razorpay', 'provider_order_id': 'order_S1',
          'provider_payment_id': null, 'status': 'created', 'method': null, 'failure_code': null, 'failure_reason': null,
          'expires_at': '2026-10-12T09:30:00Z', 'captured_at': null, 'applied_at': null, 'period_start': null, 'period_end': null,
          'created_at': '2026-10-12T09:00:00Z'});
        return j({'subscription': sub, 'payment_id': 70, 'payment_status': 'created', 'provider': 'razorpay', 'key_id': 'rzp_test_x',
          'provider_order_id': 'order_S1', 'amount_minor': 29900, 'currency': 'INR', 'expires_at': '2026-10-12T09:30:00Z', 'failure_reason': null}, 201);
    }
    if (m == 'GET' && RegExp(r'^/shop/DM/subscription-plans$').hasMatch(path)) return j(plans);
    // account recovery (public: same answer for any e-mail)
    if (path == '/customer/auth/password-reset/request' && m == 'POST') {
      if (b.users.containsKey(body['email'])) resetCode = 'ABCD2345';
      return j({'status': 'accepted', 'message': 'If an account exists for this e-mail, we have sent a reset code. It expires in 15 minutes.'}, 202);
    }
    if (path == '/customer/auth/password-reset/confirm' && m == 'POST') {
      if (resetCode == null || body['code'] != resetCode) return j({'detail': 'The code is invalid or has expired. Request a new one.'}, 400);
      b.users[body['email']]!['password'] = body['new_password'];
      resetCode = null;
      b.validToken = null;                      // sessions end
      return ResponseBody.fromString('', 204);
    }
    if (path == '/customer/account/verify-email/request' && m == 'POST') {
      return j({'status': 'accepted', 'message': 'We sent a verification code to asha@example.com.'}, 202);
    }
    if (path == '/customer/account/verify-email/confirm' && m == 'POST') {
      if (body['code'] != 'VERIFY23') return j({'detail': 'The code is invalid or has expired. Request a new one.'}, 400);
      b.users.values.first['email_verified'] = true;
      return j(Map.of(b.users.values.first)..remove('password'));
    }
    if (path == '/customer/account/password' && m == 'POST') {
      b.validToken = 'tok-rotated';
      return j({'access_token': 'tok-rotated', 'token_type': 'bearer'});
    }
    if (path == '/customer/account/sessions/revoke' && m == 'POST') {
      b.validToken = null;
      return ResponseBody.fromString('', 204);
    }
    if (path == '/customer/account' && m == 'DELETE') {
      b.validToken = null;
      b.users.clear();
      return ResponseBody.fromString('', 204);
    }
    if (path == '/customer/notifications' && m == 'GET') {
      return j({'items': notifications.reversed.toList(), 'unread': notifications.where((n) => n['read_at'] == null).length});
    }
    if (path == '/customer/notifications/read-all' && m == 'POST') {
      for (final n in notifications) {
        n['read_at'] = '2026-10-12T12:00:00Z';
      }
      return ResponseBody.fromString('', 204);
    }
    final readOne = RegExp(r'^/customer/notifications/(\d+)/read$').firstMatch(path);
    if (readOne != null && m == 'POST') {
      notifications.firstWhere((n) => n['id'] == int.parse(readOne.group(1)!))['read_at'] = '2026-10-12T12:00:00Z';
      return ResponseBody.fromString('', 204);
    }
    if (path == '/customer/devices' && m == 'POST') {
      devices.add(body);
      return ResponseBody.fromString('', 204);
    }
    if (path == '/customer/support/tickets' && m == 'GET') return j(tickets.reversed.toList());
    if (path == '/customer/support/tickets' && m == 'POST') {
      final key = idem();
      if (key == null) return j({'detail': 'Idempotency-Key required'}, 422);
      if (ticketKeys.containsKey(key)) return j(tickets.firstWhere((t) => t['id'] == ticketKeys[key]));
      final t = {'id': 60 + tickets.length, 'reference': 'SUP-20261012-0000${60 + tickets.length}', 'category': body['category'], 'subject': body['subject'],
        'status': 'open', 'order_id': body['order_id'], 'order_reference': body['order_id'] == null ? null : orders[body['order_id']]?['reference'],
        'location_id': 7, 'created_at': '2026-10-12T10:00:00Z', 'updated_at': '2026-10-12T10:00:00Z', 'last_customer_message_at': null,
        'last_staff_message_at': null, 'resolved_at': null, 'closed_at': null,
        'messages': [{'id': 1, 'author_type': 'customer', 'author_name': 'You', 'body': body['message'], 'internal': false, 'created_at': '2026-10-12T10:00:00Z'}]};
      tickets.add(t);
      ticketKeys[key] = t['id'] as int;
      return j(t, 201);
    }
    final tk = RegExp(r'^/customer/support/tickets/(\d+)(/messages|/close)?$').firstMatch(path);
    if (tk != null) {
      final t = tickets.where((x) => x['id'] == int.parse(tk.group(1)!)).firstOrNull;
      if (t == null) return j({'detail': 'Support request not found'}, 404);
      if (tk.group(2) == '/messages' && m == 'POST') {
        (t['messages'] as List).add({'id': (t['messages'] as List).length + 1, 'author_type': 'customer', 'author_name': 'You', 'body': body['body'],
          'internal': false, 'created_at': '2026-10-12T11:00:00Z'});
      }
      if (tk.group(2) == '/close' && m == 'POST') t['status'] = 'closed';
      return j(t);
    }
    final dlv = RegExp(r'^/customer/orders/(\d+)/delivery$').firstMatch(path);
    if (dlv != null && m == 'GET') {
      final id = int.parse(dlv.group(1)!);
      if (orders[id] == null) return j({'detail': 'Order not found'}, 404);
      return ResponseBody.fromString(jsonEncode(orderDeliveries[id]), 200, headers: {'content-type': ['application/json']});
    }
    final hist = RegExp(r'^/customer/orders/(\d+)/history$').firstMatch(path);
    if (hist != null && m == 'GET') {
      final o = orders[int.parse(hist.group(1)!)];
      if (o == null) return j({'detail': 'Order not found'}, 404);
      return j([{'status': 'placed', 'event': 'placed', 'at': '2026-10-12T09:00:00Z'},
        if (o['status'] != 'placed') {'status': 'confirmed', 'event': 'status', 'at': '2026-10-12T09:20:00Z'}]);
    }
    if (sub != null && path == '/customer/subscriptions/${sub!['id']}/payments/resume' && m == 'POST') {
      if (idem() == null) return j({'detail': 'Idempotency-Key required'}, 422);
      resumeCalls++;
      if (resumeStatus == 'captured') {
        subPayments.last['status'] = 'captured';
        sub!['status'] = 'active';
      }
      return j({'subscription': sub, 'payment_id': 70, 'payment_status': resumeStatus, 'provider': 'razorpay', 'key_id': 'rzp_test_x',
        'provider_order_id': 'order_S1', 'amount_minor': 29900, 'currency': 'INR', 'expires_at': '2026-10-12T09:30:00Z', 'failure_reason': null});
    }
    final addr = RegExp(r'^/customer/addresses/(\d+)$').firstMatch(path);
    if (addr != null && m == 'PUT') {
      final a = addresses.firstWhere((x) => x['id'] == int.parse(addr.group(1)!));
      if (body['is_default'] == true) {
        for (final x in addresses) {
          x['is_default'] = false;
        }
      }
      a.addAll(body.cast<String, dynamic>());
      return j(a);
    }
    final cartItem = RegExp(r'^/customer/cart/items/(\d+)$').firstMatch(path);
    if (cartItem != null) {
      final sku = int.parse(cartItem.group(1)!);
      if (m == 'DELETE') b.cart.remove(sku);
      if (m == 'PATCH') b.cart[sku] = body['quantity'] as int;
      return j(_cartView());
    }
    if (m == 'GET' && RegExp(r'^/shop/DM/products/\d+/reviews$').hasMatch(path)) {
      final rows = reviews.where((r) => r['product_id'] == id && r['status'] == 'published').toList();
      final avg = rows.isEmpty ? null : rows.fold<int>(0, (a, r) => a + (r['rating'] as int)) / rows.length;
      return j({'product_id': id, 'rating_avg': avg, 'rating_count': rows.length,
        'distribution': {for (var s = 1; s <= 5; s++) '$s': rows.where((r) => r['rating'] == s).length}, 'reviews': rows});
    }
    if (path == '/customer/reviews' && m == 'GET') return j(reviews.where((r) => r['author'] == 'Asha R.').toList());
    if (path == '/customer/reviews' && m == 'POST') {
      final r = {...reviews.first, 'id': 51, 'product_id': body['product_id'], 'rating': body['rating'], 'title': body['title'], 'body': body['body'],
        'author': 'Asha R.', 'verified_purchase': false};
      reviews.add(r);
      return j(r, 201);
    }
    final order = id == null ? null : orders[id];
    if (path.startsWith('/customer/orders/') && order == null) return j({'detail': 'Order not found'}, 404);
    if (m == 'GET' && path == '/customer/orders/$id') return j(order!);
    if (m == 'GET' && path == '/customer/orders/$id/payment') return j(_paymentView(order!));
    if (m == 'GET' && path == '/customer/orders/$id/feedback') return j(feedback.where((f) => f['order_id'] == id).toList());
    if (m == 'POST' && path == '/customer/orders/$id/payments') {
      if (idem() == null) return j({'detail': 'Idempotency-Key required'}, 422);
      paymentStarts++;
      return j({'attempt_id': paymentStarts, 'status': 'created', 'provider': 'razorpay', 'key_id': 'rzp_test_x', 'provider_order_id': 'order_P$paymentStarts',
        'amount_minor': 92200, 'currency': 'INR', 'order_id': id, 'order_reference': order!['reference'], 'merchant_name': 'DealsMart',
        'prefill': {'email': 'asha@example.com'}, 'expires_at': '2026-10-12T13:00:00Z', 'failure_code': null, 'failure_reason': null}, 201);
    }
    if (m == 'POST' && path == '/customer/orders/$id/payments/verify') {
      if (verifyFails) return j({'detail': 'Payment signature mismatch'}, 400);
      order!['payment_status'] = verifyResult;
      return j(_paymentView(order));
    }
    if (m == 'POST' && path == '/customer/orders/$id/reorder') {
      if (order == null) return j({'detail': 'Order not found'}, 404);
      final items = order['items'] as List<dynamic>? ?? [];
      for (final item in items) {
        final m = item as Map<String, dynamic>;
        b.cart[m['sku_id'] as int] = (b.cart[m['sku_id'] as int] ?? 0) + (m['quantity'] as int);
      }
      final cart = _cartView();
      cart['reorder_summary'] = {'added_count': items.length, 'skipped_count': 0};
      return j(cart);
    }
    if (m == 'POST' && path == '/customer/orders/$id/cancel') {
      if (order!['status'] != 'placed' && order['status'] != 'confirmed') return j({'detail': 'This order can no longer be cancelled'}, 409);
      order['status'] = 'cancelled';
      order['cancel_reason'] = body['reason'];
      return j(order);
    }
    if (m == 'POST' && path == '/customer/orders/$id/feedback') {
      final f = {'id': feedback.length + 1, 'order_id': id, 'order_number': order!['reference'], 'location_id': 7, 'customer_name': 'Asha Rao',
        'kind': body['kind'], 'category': body['category'], 'rating': body['rating'], 'comment': body['comment'],
        'status': body['kind'] == 'complaint' ? 'open' : 'received', 'admin_response': null, 'responded_at': null, 'resolved_at': null,
        'created_at': '2026-10-12T10:00:00Z'};
      feedback.add(f);
      return j(f, 201);
    }
    if (m == 'GET' && path == '/customer/orders/$id/return-eligibility') {
      return j([for (final i in order!['items'] as List) {'order_item_id': i['id'], 'sku_id': i['sku_id'], 'sku_code': i['sku_code'],
        'product_name': i['product_name'], 'quantity': i['quantity'], 'returnable_quantity': i['quantity'], 'eligible': order['status'] == 'delivered',
        'reason': order['status'] == 'delivered' ? null : 'Order not delivered', 'deadline': '2026-10-19T09:00:00Z', 'requires_images': true}]);
    }
    if (m == 'POST' && path == '/customer/orders/$id/returns') {
      returnBodies.add({...body, '_key': idem()});
      final r = {'id': 30, 'reference': 'RMA-30', 'order_id': id, 'order_number': order!['reference'], 'customer_id': 1, 'customer_name': 'Asha Rao',
        'location_id': 7, 'status': 'requested', 'reason': body['reason'], 'comment': body['comment'], 'currency': 'INR', 'payment_method': 'cash_on_delivery',
        'items_refund_minor': 44100, 'shipping_refund_minor': 0, 'refund_method': null, 'refund_request_id': null, 'refund_status': null,
        'offline_refund_reference': null, 'pickup_carrier': null, 'pickup_tracking_ref': null, 'pickup_date': null, 'decision_note': null,
        'decided_at': null, 'received_at': null, 'inspected_at': null, 'refunded_at': null, 'created_at': '2026-10-12T11:00:00Z',
        'items': [{'id': 1, 'order_item_id': 900, 'sku_id': 110, 'sku_code': 'ATTA-10', 'product_name': 'Chakki Atta 10kg', 'quantity': 1,
          'unit_refund_minor': 44100, 'accepted_quantity': 0, 'restocked_quantity': 0, 'condition': null, 'inspection_note': null}],
        'image_ids': [for (var i = 0; i < (body['images_base64'] as List).length; i++) i + 1],
        'events': [{'id': 1, 'event': 'requested', 'from_status': null, 'to_status': 'requested', 'actor': 'customer', 'details': {}, 'created_at': '2026-10-12T11:00:00Z'}]};
      returns.add(r);
      return j(r, 201);
    }
    if (m == 'GET' && path == '/customer/returns') return j(returns);
    if (m == 'GET' && RegExp(r'^/customer/returns/\d+$').hasMatch(path)) return j(returns.firstWhere((r) => r['id'] == id));
    if (sub != null && path == '/customer/subscriptions/${sub!['id']}' && m == 'GET') {
      return j({'subscription': _sub(), 'payments': subPayments, 'refunds': const [], 'events': const [], 'refund_eligibility': 'eligible',
        'active_benefits': const []});
    }
    if (sub != null && path == '/customer/subscriptions/${sub!['id']}/payments/verify' && m == 'POST') {
      if (verifyFails) return j({'detail': 'Payment signature mismatch'}, 400);
      subPayments.last['status'] = 'captured';
      sub!['status'] = 'active';
      sub!['current_period_end'] = '2027-01-12T09:00:00Z';
      return j(_sub());
    }
    return null;
  }
}

/// Plays the part of Razorpay Checkout: returns whatever the test scripted (never contacts Razorpay).
class ScriptedGateway implements PaymentGateway {
  ScriptedGateway(this.next);
  GatewayResult Function(PaymentStart start) next;
  final opened = <PaymentStart>[];
  @override
  Future<GatewayResult> open(PaymentStart start, {required String description}) async {
    opened.add(start);
    return next(start);
  }

  static GatewayResult success(PaymentStart s) =>
      GatewaySuccess(GatewayProof(orderId: s.providerOrderId!, paymentId: 'pay_TEST1', signature: 'sig-from-gateway'));
}

PaymentRunner fastRunner(PaymentGateway g) => PaymentRunner(g, pollInterval: const Duration(milliseconds: 1), pollAttempts: 3);

Future<void> noop() async {}
