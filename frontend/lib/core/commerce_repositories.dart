import 'api.dart';
import 'commerce_models.dart';
import 'models.dart';

/// Wrappers over the existing customer endpoints only (no invented APIs). Ownership, prices, stock, eligibility and
/// payment state are always decided by the server; these methods pass the user's choices through.
class CheckoutRepository {
  CheckoutRepository(this.api);
  final ApiClient api;

  Future<CartView> setQuantity(int skuId, int quantity) async =>
      CartView.fromJson(await api.send<Map<String, dynamic>>('PATCH', '/customer/cart/items/$skuId', body: {'quantity': quantity}));

  Future<CartView> clear() async => CartView.fromJson(await api.send<Map<String, dynamic>>('DELETE', '/customer/cart'));

  Future<CheckoutQuote> preview({required String fulfillment, int? addressId, required String paymentMethod, String? couponCode}) async =>
      CheckoutQuote.fromJson(await api.send<Map<String, dynamic>>('POST', '/customer/checkout/preview',
          body: {
            'fulfillment_type': fulfillment,
            'address_id': addressId,
            'payment_method': paymentMethod,
            if (couponCode != null && couponCode.trim().isNotEmpty) 'coupon_code': couponCode.trim(),
          }));

  Future<Order> placeOrder(CheckoutQuote q, {int? addressId, String? note, required String idempotencyKey}) async =>
      Order.fromJson(await api.send<Map<String, dynamic>>('POST', '/customer/orders', idempotencyKey: idempotencyKey, body: {
        'fulfillment_type': q.fulfillment,
        'address_id': addressId,
        'payment_method': q.paymentMethod,
        'checkout_token': q.checkoutToken,
        if (q.couponCode != null) 'coupon_code': q.couponCode,
        if (note != null && note.trim().isNotEmpty) 'note': note.trim(),
      }));
}

class OrderRepository {
  OrderRepository(this.api);
  final ApiClient api;

  Future<List<Order>> list({int limit = 20, int offset = 0}) async =>
      (await api.get<List<dynamic>>('/customer/orders', query: {'limit': limit, 'offset': offset}))
          .map((o) => Order.fromJson(o as Map<String, dynamic>)).toList();

  Future<Order> get(int id) async => Order.fromJson(await api.get<Map<String, dynamic>>('/customer/orders/$id'));

  Future<Order> cancel(int id, String reason) async =>
      Order.fromJson(await api.send<Map<String, dynamic>>('POST', '/customer/orders/$id/cancel', body: {'reason': reason}));

  Future<void> requestCancellation(int id, String reason) =>
      api.send('POST', '/customer/orders/$id/cancellation-request', body: {'reason': reason});

  Future<List<OrderHistoryEntry>> history(int id) async => (await api.get<List<dynamic>>('/customer/orders/$id/history'))
      .map((e) => OrderHistoryEntry.fromJson(e as Map<String, dynamic>)).toList();

  /// null when no driver has been assigned to the order.
  Future<OrderDeliveryView?> delivery(int id) async {
    final j = await api.get<Map<String, dynamic>?>('/customer/orders/$id/delivery');
    return j == null ? null : OrderDeliveryView.fromJson(j);
  }

  Future<PaymentStatusView> payment(int id) async =>
      PaymentStatusView.fromJson(await api.get<Map<String, dynamic>>('/customer/orders/$id/payment'));

  Future<List<Refund>> refunds(int id) async =>
      (await api.get<List<dynamic>>('/customer/orders/$id/refunds')).map((r) => Refund.fromJson(r as Map<String, dynamic>)).toList();

  Future<List<InvoiceBrief>> invoices() async =>
      (await api.get<List<dynamic>>('/customer/invoices')).map((i) => InvoiceBrief.fromJson(i as Map<String, dynamic>)).toList();

  Future<PaymentStart> startPayment(int id, {required String idempotencyKey}) async => PaymentStart.fromOrderJson(
      await api.send<Map<String, dynamic>>('POST', '/customer/orders/$id/payments', idempotencyKey: idempotencyKey));

  Future<PaymentStatusView> verifyPayment(int id, GatewayProof proof) async => PaymentStatusView.fromJson(
      await api.send<Map<String, dynamic>>('POST', '/customer/orders/$id/payments/verify', body: proof.toJson()));

  /// 1-Tap Reorder: Copies available items from a past order into active cart.
  Future<Map<String, dynamic>> reorder(int id) async =>
      api.send<Map<String, dynamic>>('POST', '/customer/orders/$id/reorder');
}

/// What Razorpay Checkout hands back on success. Only a claim: the server checks the signature and the payment itself.
class GatewayProof {
  const GatewayProof({required this.orderId, required this.paymentId, required this.signature});
  final String orderId;
  final String paymentId;
  final String signature;
  Map<String, String> toJson() => {'razorpay_order_id': orderId, 'razorpay_payment_id': paymentId, 'razorpay_signature': signature};
}

class MembershipRepository {
  MembershipRepository(this.api);
  final ApiClient api;
  String get _shop => '/shop/${api.org}';

  Future<List<Plan>> plans() async =>
      (await api.get<List<dynamic>>('$_shop/subscription-plans')).map((p) => Plan.fromJson(p as Map<String, dynamic>)).toList();

  Future<Membership> current() async => Membership.fromJson(await api.get<Map<String, dynamic>>('/customer/subscriptions/current'));

  Future<List<Subscription>> history() async =>
      (await api.get<List<dynamic>>('/customer/subscriptions')).map((s) => Subscription.fromJson(s as Map<String, dynamic>)).toList();

  Future<SubscriptionDetail> detail(int id) async =>
      SubscriptionDetail.fromJson(await api.get<Map<String, dynamic>>('/customer/subscriptions/$id'));

  /// Eligibility (one live membership, plan purchasable) is enforced by the server; a refusal comes back as ApiError.
  Future<(Subscription, PaymentStart)> subscribe(int planId, {required String idempotencyKey}) async {
    final j = await api.send<Map<String, dynamic>>('POST', '/customer/subscriptions', body: {'plan_id': planId}, idempotencyKey: idempotencyKey);
    return (Subscription.fromJson((j['subscription'] as Map).cast<String, dynamic>()), PaymentStart.fromSubscriptionJson(j));
  }

  Future<(Subscription, PaymentStart)> renew(int id, {required String idempotencyKey}) async {
    final j = await api.send<Map<String, dynamic>>('POST', '/customer/subscriptions/$id/renew', idempotencyKey: idempotencyKey);
    return (Subscription.fromJson((j['subscription'] as Map).cast<String, dynamic>()), PaymentStart.fromSubscriptionJson(j));
  }

  Future<Subscription> verify(int id, GatewayProof proof) async =>
      Subscription.fromJson(await api.send<Map<String, dynamic>>('POST', '/customer/subscriptions/$id/payments/verify', body: proof.toJson()));

  /// Interrupted payment: the server first reconciles earlier attempts with Razorpay, then returns the live attempt
  /// (or one new one). payment_status 'captured' = already paid, nothing to charge.
  Future<(Subscription, PaymentStart)> resumePayment(int id, {required String idempotencyKey}) async {
    final j = await api.send<Map<String, dynamic>>('POST', '/customer/subscriptions/$id/payments/resume', idempotencyKey: idempotencyKey);
    return (Subscription.fromJson((j['subscription'] as Map).cast<String, dynamic>()), PaymentStart.fromSubscriptionJson(j));
  }

  Future<Subscription> cancel(int id, {required String mode, required String reason}) async => Subscription.fromJson(
      await api.send<Map<String, dynamic>>('POST', '/customer/subscriptions/$id/cancel', body: {'mode': mode, 'reason': reason}));
}

class ReviewRepository {
  ReviewRepository(this.api);
  final ApiClient api;

  Future<ReviewSummary> forProduct(int productId, {int limit = 10, int offset = 0}) async => ReviewSummary.fromJson(
      await api.get<Map<String, dynamic>>('/shop/${api.org}/products/$productId/reviews', query: {'limit': limit, 'offset': offset}));

  Future<List<Review>> mine() async =>
      (await api.get<List<dynamic>>('/customer/reviews')).map((r) => Review.fromJson(r as Map<String, dynamic>)).toList();

  Future<Review> post(int productId, int rating, {String? title, String? body}) async => Review.fromJson(await api.send<Map<String, dynamic>>(
      'POST', '/customer/reviews', body: {'product_id': productId, 'rating': rating, 'title': _blank(title), 'body': _blank(body)}));

  Future<Review> edit(int id, {int? rating, String? title, String? body}) async => Review.fromJson(await api.send<Map<String, dynamic>>(
      'PATCH', '/customer/reviews/$id', body: {'rating': rating, 'title': _blank(title), 'body': _blank(body)}));

  Future<void> delete(int id) => api.send('DELETE', '/customer/reviews/$id');

  Future<void> report(int id, String reason, {String? note}) =>
      api.send('POST', '/customer/reviews/$id/report', body: {'reason': reason, 'note': _blank(note)});

  static String? _blank(String? v) => v == null || v.trim().isEmpty ? null : v.trim();
}

class AftersalesRepository {
  AftersalesRepository(this.api);
  final ApiClient api;

  Future<List<OrderFeedback>> feedback(int orderId) async =>
      (await api.get<List<dynamic>>('/customer/orders/$orderId/feedback')).map((f) => OrderFeedback.fromJson(f as Map<String, dynamic>)).toList();

  Future<OrderFeedback> postFeedback(int orderId, {required String kind, required String category, int? rating, required String comment}) async =>
      OrderFeedback.fromJson(await api.send<Map<String, dynamic>>('POST', '/customer/orders/$orderId/feedback',
          body: {'kind': kind, 'category': category, 'rating': rating, 'comment': comment.trim()}));

  Future<List<ReturnEligibility>> eligibility(int orderId) async => (await api.get<List<dynamic>>('/customer/orders/$orderId/return-eligibility'))
      .map((e) => ReturnEligibility.fromJson(e as Map<String, dynamic>)).toList();

  Future<ReturnRequest> requestReturn(int orderId, {required Map<int, int> quantities, required String reason, String? comment,
      List<String> imagesBase64 = const [], required String idempotencyKey}) async =>
      ReturnRequest.fromJson(await api.send<Map<String, dynamic>>('POST', '/customer/orders/$orderId/returns', idempotencyKey: idempotencyKey,
          body: {
            'items': [for (final e in quantities.entries) if (e.value > 0) {'order_item_id': e.key, 'quantity': e.value}],
            'reason': reason, 'comment': ReviewRepository._blank(comment), 'images_base64': imagesBase64,
          }));

  Future<List<ReturnRequest>> returns() async =>
      (await api.get<List<dynamic>>('/customer/returns')).map((r) => ReturnRequest.fromJson(r as Map<String, dynamic>)).toList();

  Future<ReturnRequest> returnDetail(int id) async => ReturnRequest.fromJson(await api.get<Map<String, dynamic>>('/customer/returns/$id'));

  Future<ReturnRequest> cancelReturn(int id) async =>
      ReturnRequest.fromJson(await api.send<Map<String, dynamic>>('POST', '/customer/returns/$id/cancel'));
}

/// Password recovery, e-mail verification and session security (existing customer token; staff MFA is separate).
class AccountRepository {
  AccountRepository(this.api);
  final ApiClient api;

  /// The server answers the same way whether or not the e-mail has an account.
  Future<String> requestPasswordReset(String email) async => (await api.send<Map<String, dynamic>>('POST', '/customer/auth/password-reset/request',
      body: {'org_code': api.org, 'email': email.trim()}))['message'] as String;

  Future<void> confirmPasswordReset(String email, String code, String newPassword) => api.send('POST', '/customer/auth/password-reset/confirm',
      body: {'org_code': api.org, 'email': email.trim(), 'code': code.trim().toUpperCase(), 'new_password': newPassword});

  Future<String> requestEmailVerification() async =>
      (await api.send<Map<String, dynamic>>('POST', '/customer/account/verify-email/request'))['message'] as String;

  Future<void> confirmEmailVerification(String code) =>
      api.send('POST', '/customer/account/verify-email/confirm', body: {'code': code.trim().toUpperCase()});

  /// Other sessions end; the new token for this device replaces the stored one.
  Future<void> changePassword(String current, String next) async {
    final r = await api.send<Map<String, dynamic>>('POST', '/customer/account/password', body: {'current_password': current, 'new_password': next});
    await api.tokens.write(r['access_token'] as String);
  }

  Future<void> signOutEverywhere() => api.send('POST', '/customer/account/sessions/revoke');

  Future<void> deleteAccount(String password) =>
      api.send('DELETE', '/customer/account', body: {'password': password});
}

class NotificationRepository {
  NotificationRepository(this.api);
  final ApiClient api;

  Future<NotificationPage> inbox({int limit = 50, int offset = 0}) async {
    final j = await api.get<Map<String, dynamic>>('/customer/notifications', query: {'limit': limit, 'offset': offset});
    return NotificationPage((j['items'] as List).map((n) => AppNotification.fromJson(n as Map<String, dynamic>)).toList(), j['unread'] as int);
  }

  Future<void> markRead(int id) => api.send('POST', '/customer/notifications/$id/read');
  Future<void> markAllRead() => api.send('POST', '/customer/notifications/read-all');
  Future<void> registerDevice(String token, String platform) => api.send('POST', '/customer/devices', body: {'token': token, 'platform': platform});
  Future<void> unregisterDevice(String token) => api.send('POST', '/customer/devices/unregister', body: {'token': token});
}

class SupportRepository {
  SupportRepository(this.api);
  final ApiClient api;

  Future<List<SupportTicket>> tickets() async =>
      (await api.get<List<dynamic>>('/customer/support/tickets')).map((t) => SupportTicket.fromJson(t as Map<String, dynamic>)).toList();

  Future<SupportTicket> ticket(int id) async => SupportTicket.fromJson(await api.get<Map<String, dynamic>>('/customer/support/tickets/$id'));

  Future<SupportTicket> create({required String category, required String subject, required String message, int? orderId,
      required String idempotencyKey}) async => SupportTicket.fromJson(await api.send<Map<String, dynamic>>('POST', '/customer/support/tickets',
      idempotencyKey: idempotencyKey, body: {'category': category, 'subject': subject.trim(), 'message': message.trim(), 'order_id': orderId}));

  Future<SupportTicket> reply(int id, String body) async =>
      SupportTicket.fromJson(await api.send<Map<String, dynamic>>('POST', '/customer/support/tickets/$id/messages', body: {'body': body.trim()}));

  Future<SupportTicket> close(int id) async =>
      SupportTicket.fromJson(await api.send<Map<String, dynamic>>('POST', '/customer/support/tickets/$id/close'));
}

class FamilyRepository {
  FamilyRepository(this.api);
  final ApiClient api;

  Future<Household?> getCurrentHousehold() async {
    final j = await api.get<Map<String, dynamic>?>('/customer/households/current');
    return j == null ? null : Household.fromJson(j);
  }

  Future<Household> createHousehold({
    required String name,
    int maxMembers = 10,
    String? monthlySpendingLimit,
    bool requireApprovalForMembers = false,
  }) async =>
      Household.fromJson(await api.send<Map<String, dynamic>>('POST', '/customer/households', body: {
        'name': name.trim(),
        'max_members': maxMembers,
        if (monthlySpendingLimit != null && monthlySpendingLimit.isNotEmpty)
          'monthly_spending_limit': monthlySpendingLimit,
        'require_approval_for_members': requireApprovalForMembers,
      }));

  Future<Household> updateHousehold(
    int id, {
    String? name,
    int? maxMembers,
    String? monthlySpendingLimit,
    bool? requireApprovalForMembers,
  }) async =>
      Household.fromJson(await api.send<Map<String, dynamic>>('PATCH', '/customer/households/$id', body: {
        if (name != null) 'name': name.trim(),
        if (maxMembers != null) 'max_members': maxMembers,
        if (monthlySpendingLimit != null) 'monthly_spending_limit': monthlySpendingLimit,
        if (requireApprovalForMembers != null) 'require_approval_for_members': requireApprovalForMembers,
      }));

  Future<HouseholdInvitation> inviteMember(
    int householdId, {
    required String email,
    String role = 'member',
  }) async =>
      HouseholdInvitation.fromJson(await api.send<Map<String, dynamic>>(
        'POST',
        '/customer/households/$householdId/invitations',
        body: {'email': email.trim().toLowerCase(), 'role': role},
      ));

  Future<HouseholdMember> acceptInvite(String inviteCode) async =>
      HouseholdMember.fromJson(await api.send<Map<String, dynamic>>(
        'POST',
        '/customer/households/invitations/accept',
        body: {'invite_code': inviteCode.trim().toUpperCase()},
      ));

  Future<HouseholdMember> updateMember(
    int householdId,
    int memberId, {
    String? role,
    String? nickname,
    String? spendingLimit,
    bool? canCheckout,
    bool? canManageMembers,
    bool? canViewAllOrders,
  }) async =>
      HouseholdMember.fromJson(await api.send<Map<String, dynamic>>(
        'PATCH',
        '/customer/households/$householdId/members/$memberId',
        body: {
          if (role != null) 'role': role,
          if (nickname != null) 'nickname': nickname.trim(),
          if (spendingLimit != null) 'spending_limit': spendingLimit,
          if (canCheckout != null) 'can_checkout': canCheckout,
          if (canManageMembers != null) 'can_manage_members': canManageMembers,
          if (canViewAllOrders != null) 'can_view_all_orders': canViewAllOrders,
        },
      ));

  Future<void> removeMember(int householdId, int memberId) =>
      api.send('DELETE', '/customer/households/$householdId/members/$memberId');

  Future<List<SharedCartItem>> getCartItems(int householdId) async =>
      (await api.get<List<dynamic>>('/customer/households/$householdId/cart'))
          .map((i) => SharedCartItem.fromJson(i as Map<String, dynamic>))
          .toList();

  Future<SharedCartItem> addCartItem(
    int householdId, {
    required int skuId,
    int quantity = 1,
    String? notes,
  }) async =>
      SharedCartItem.fromJson(await api.send<Map<String, dynamic>>(
        'POST',
        '/customer/households/$householdId/cart',
        body: {
          'sku_id': skuId,
          'quantity': quantity,
          if (notes != null && notes.trim().isNotEmpty) 'item_notes': notes.trim(),
        },
      ));

  Future<SharedCartItem> approveCartItem(
    int householdId,
    int itemId, {
    required String status,
  }) async =>
      SharedCartItem.fromJson(await api.send<Map<String, dynamic>>(
        'PATCH',
        '/customer/households/$householdId/cart/$itemId/approve',
        body: {'status': status},
      ));

  Future<void> removeCartItem(int householdId, int itemId) =>
      api.send('DELETE', '/customer/households/$householdId/cart/$itemId');

  Future<List<ShoppingList>> getShoppingLists(int householdId) async =>
      (await api.get<List<dynamic>>('/customer/households/$householdId/shopping-lists'))
          .map((l) => ShoppingList.fromJson(l as Map<String, dynamic>))
          .toList();

  Future<ShoppingListItem> addShoppingListItem(
    int householdId,
    int listId, {
    required String itemName,
    int quantity = 1,
    int? skuId,
    int? assignedToId,
  }) async =>
      ShoppingListItem.fromJson(await api.send<Map<String, dynamic>>(
        'POST',
        '/customer/households/$householdId/shopping-lists/$listId/items',
        body: {
          'item_name': itemName.trim(),
          'quantity': quantity,
          if (skuId != null) 'sku_id': skuId,
          if (assignedToId != null) 'assigned_to_id': assignedToId,
        },
      ));

  Future<ShoppingListItem> toggleShoppingListItem(int householdId, int itemId) async =>
      ShoppingListItem.fromJson(await api.send<Map<String, dynamic>>(
        'PATCH',
        '/customer/households/$householdId/shopping-lists/items/$itemId/toggle',
      ));

  Future<List<Order>> getHouseholdOrders(int householdId) async =>
      (await api.get<List<dynamic>>('/customer/households/$householdId/orders'))
          .map((o) => Order.fromJson(o as Map<String, dynamic>))
          .toList();
}

class ProductSubscriptionRepository {
  ProductSubscriptionRepository(this.api);
  final ApiClient api;

  Future<List<ProductSubSummary>> list() async =>
      (await api.get<List<dynamic>>('/customer/product-subscriptions'))
          .map((s) => ProductSubSummary.fromJson(s as Map<String, dynamic>))
          .toList();

  Future<ProductSubscription> get(int id) async =>
      ProductSubscription.fromJson(await api.get<Map<String, dynamic>>('/customer/product-subscriptions/$id'));

  Future<ProductSubscription> create({
    required int locationId,
    int? householdId,
    int? deliveryAddressId,
    required String frequency,
    int? deliveryDayOfWeek,
    int? deliveryDayOfMonth,
    String preferredTimeWindow = '07:00-09:00',
    String paymentMethod = 'cash_on_delivery',
    bool allowSubstitutions = true,
    String? notes,
    DateTime? startDate,
    required List<Map<String, dynamic>> items,
  }) async =>
      ProductSubscription.fromJson(await api.send<Map<String, dynamic>>(
        'POST',
        '/customer/product-subscriptions',
        body: {
          'location_id': locationId,
          if (householdId != null) 'household_id': householdId,
          if (deliveryAddressId != null) 'delivery_address_id': deliveryAddressId,
          'frequency': frequency,
          if (deliveryDayOfWeek != null) 'delivery_day_of_week': deliveryDayOfWeek,
          if (deliveryDayOfMonth != null) 'delivery_day_of_month': deliveryDayOfMonth,
          'preferred_time_window': preferredTimeWindow,
          'payment_method': paymentMethod,
          'allow_substitutions': allowSubstitutions,
          if (notes != null && notes.trim().isNotEmpty) 'notes': notes.trim(),
          if (startDate != null) 'start_date': startDate.toIso8601String().substring(0, 10),
          'items': items,
        },
      ));

  Future<ProductSubscription> update(
    int id, {
    String? frequency,
    int? deliveryDayOfWeek,
    int? deliveryDayOfMonth,
    String? preferredTimeWindow,
    int? deliveryAddressId,
    bool? allowSubstitutions,
    String? notes,
    List<Map<String, dynamic>>? items,
  }) async =>
      ProductSubscription.fromJson(await api.send<Map<String, dynamic>>(
        'PATCH',
        '/customer/product-subscriptions/$id',
        body: {
          if (frequency != null) 'frequency': frequency,
          if (deliveryDayOfWeek != null) 'delivery_day_of_week': deliveryDayOfWeek,
          if (deliveryDayOfMonth != null) 'delivery_day_of_month': deliveryDayOfMonth,
          if (preferredTimeWindow != null) 'preferred_time_window': preferredTimeWindow,
          if (deliveryAddressId != null) 'delivery_address_id': deliveryAddressId,
          if (allowSubstitutions != null) 'allow_substitutions': allowSubstitutions,
          if (notes != null) 'notes': notes.trim(),
          if (items != null) 'items': items,
        },
      ));

  Future<ProductSubscription> pause(int id, {DateTime? pausedUntil}) async =>
      ProductSubscription.fromJson(await api.send<Map<String, dynamic>>(
        'POST',
        '/customer/product-subscriptions/$id/pause',
        body: {
          if (pausedUntil != null) 'paused_until': pausedUntil.toIso8601String().substring(0, 10),
        },
      ));

  Future<ProductSubscription> resume(int id) async =>
      ProductSubscription.fromJson(await api.send<Map<String, dynamic>>(
        'POST',
        '/customer/product-subscriptions/$id/resume',
      ));

  Future<ScheduledDelivery> skip(int id, {required DateTime deliveryDate, String? reason}) async =>
      ScheduledDelivery.fromJson(await api.send<Map<String, dynamic>>(
        'POST',
        '/customer/product-subscriptions/$id/skip',
        body: {
          'delivery_date': deliveryDate.toIso8601String().substring(0, 10),
          if (reason != null && reason.trim().isNotEmpty) 'reason': reason.trim(),
        },
      ));

  Future<ProductSubscription> cancel(int id) async =>
      ProductSubscription.fromJson(await api.send<Map<String, dynamic>>(
        'DELETE',
        '/customer/product-subscriptions/$id',
      ));

  Future<List<SubscriptionCalendarEntry>> calendar({int daysAhead = 30}) async =>
      (await api.get<List<dynamic>>('/customer/product-subscriptions/calendar', query: {'days_ahead': daysAhead}))
          .map((e) => SubscriptionCalendarEntry.fromJson(e as Map<String, dynamic>))
          .toList();
}

