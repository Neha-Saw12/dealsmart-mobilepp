/// DTOs for checkout, orders, payments, memberships, reviews, feedback and returns. They mirror the FastAPI schemas
/// (OrderOut, CheckoutPaymentOut, SubscriptionOut, ReviewOut, ReturnOut, ...). Money stays as the server's decimal
/// strings or integer minor units; the app formats it but never computes totals, prices, refunds or eligibility.
library;

String? _s(Object? v) => v?.toString();
/// ISO-8601 strings, or epoch seconds (the checkout quote's expires_at).
DateTime? _d(Object? v) => switch (v) {
      null => null,
      int() => DateTime.fromMillisecondsSinceEpoch(v * 1000),
      _ => DateTime.tryParse('$v')?.toLocal(),
    };
List<Map<String, dynamic>> _list(Object? v) => (v as List? ?? const []).cast<Map<String, dynamic>>();

/// Minor units (paise) -> decimal string for display, e.g. 12345 -> "123.45".
String minorToDecimal(int minor) => '${minor ~/ 100}.${(minor.abs() % 100).toString().padLeft(2, '0')}';

String humanize(String v) => v.isEmpty ? v : (v[0].toUpperCase() + v.substring(1)).replaceAll('_', ' ');

class QuoteLine {
  const QuoteLine({
    required this.skuId,
    required this.quantity,
    this.productId,
    this.skuCode,
    this.productName,
    this.imageUrl,
    this.unitPrice,
    this.lineTotal,
    required this.status,
    required this.sellable,
  });
  final int skuId;
  final int quantity;
  final int? productId;
  final String? skuCode;
  final String? productName;
  final String? imageUrl;
  final String? unitPrice;
  final String? lineTotal;
  final String status;
  final bool sellable;

  factory QuoteLine.fromJson(Map<String, dynamic> j) => QuoteLine(
        skuId: j['sku_id'] as int,
        quantity: j['quantity'] as int,
        productId: j['product_id'] as int?,
        skuCode: _s(j['sku_code']),
        productName: _s(j['product_name']),
        imageUrl: _s(j['image_url']),
        unitPrice: _s(j['unit_price']),
        lineTotal: _s(j['line_total']),
        status: _s(j['status']) ?? '',
        sellable: j['sellable'] as bool? ?? true,
      );
}

/// Server-priced checkout quote (POST /customer/checkout/preview). `checkoutToken` binds the order to exactly this quote.
class CheckoutQuote {
  const CheckoutQuote({required this.locationId, required this.fulfillment, required this.paymentMethod, required this.lines,
      required this.subtotal, required this.taxTotal, this.discountTotal = '0.00', required this.deliveryFee, required this.grandTotal, required this.currency,
      required this.pricesIncludeTax, required this.canPlaceOrder, required this.issues, required this.checkoutToken,
      this.expiresAt, this.membershipBenefit, this.coupon, this.couponCode});
  final int locationId;
  final String fulfillment;
  final String paymentMethod;
  final List<QuoteLine> lines;
  final String subtotal;
  final String taxTotal;
  final String discountTotal;
  final String deliveryFee;
  final String grandTotal;
  final String currency;
  final bool pricesIncludeTax;
  final bool canPlaceOrder;
  final List<String> issues;
  final String checkoutToken;
  final DateTime? expiresAt;
  final Map<String, dynamic>? membershipBenefit;
  final Map<String, dynamic>? coupon;
  final String? couponCode;

  bool get freeDeliveryApplied => membershipBenefit?['applied'] == true;
  String? get membershipNote => membershipBenefit?['reason'] as String?;
  bool get hasCoupon => (couponCode != null && couponCode!.isNotEmpty) || (coupon != null && coupon!['valid'] == true);
  String? get couponTitle => coupon?['title'] as String?;
  String? get couponDescription => coupon?['description'] as String?;

  factory CheckoutQuote.fromJson(Map<String, dynamic> j) => CheckoutQuote(
        locationId: j['location_id'] as int, fulfillment: '${j['fulfillment_type']}', paymentMethod: '${j['payment_method']}',
        lines: _list(j['lines']).map(QuoteLine.fromJson).toList(), subtotal: '${j['subtotal']}', taxTotal: '${j['tax_total']}',
        discountTotal: '${j['discount_total'] ?? '0.00'}',
        deliveryFee: '${j['delivery_fee']}', grandTotal: '${j['grand_total']}', currency: '${j['currency']}',
        pricesIncludeTax: j['prices_include_tax'] as bool? ?? false, canPlaceOrder: j['can_place_order'] as bool? ?? false,
        issues: (j['issues'] as List? ?? const []).map((e) => '$e').toList(), checkoutToken: '${j['checkout_token']}',
        expiresAt: _d(j['expires_at']), membershipBenefit: (j['membership_benefit'] as Map?)?.cast<String, dynamic>(),
        coupon: (j['coupon'] as Map?)?.cast<String, dynamic>(), couponCode: j['coupon_code'] as String?,
      );
}

class OrderItem {
  const OrderItem({required this.id, required this.skuId, required this.skuCode, required this.productName, required this.quantity,
      required this.unitPrice, required this.lineTotal});
  final int? id;
  final int skuId;
  final String skuCode;
  final String productName;
  final int quantity;
  final String unitPrice;
  final String lineTotal;

  factory OrderItem.fromJson(Map<String, dynamic> j) => OrderItem(id: j['id'] as int?, skuId: j['sku_id'] as int,
      skuCode: '${j['sku_code']}', productName: '${j['product_name']}', quantity: j['quantity'] as int,
      unitPrice: '${j['unit_price']}', lineTotal: '${j['line_total']}');
}

class Order {
  const Order({required this.id, required this.reference, required this.locationId, required this.fulfillment, required this.status,
      required this.paymentMethod, required this.paymentStatus, required this.subtotal, required this.taxTotal, required this.discountTotal,
      required this.deliveryFee, required this.grandTotal, required this.currency, required this.pricesIncludeTax, required this.items,
      required this.createdAt, required this.updatedAt, this.deliveryAddress, this.cancelReason, this.customerNote, this.refundRequired = false,
      this.reservationExpiresAt, this.membershipBenefit, this.openExceptions = 0});
  final int id;
  final String reference;
  final int locationId;
  final String fulfillment;
  final String status;
  final String paymentMethod;
  final String paymentStatus;
  final String subtotal;
  final String taxTotal;
  final String discountTotal;
  final String deliveryFee;
  final String grandTotal;
  final String currency;
  final bool pricesIncludeTax;
  final List<OrderItem> items;
  final DateTime createdAt;
  final DateTime updatedAt;
  final Map<String, dynamic>? deliveryAddress;
  final String? cancelReason;
  final String? customerNote;
  final bool refundRequired;
  final DateTime? reservationExpiresAt;
  final Map<String, dynamic>? membershipBenefit;
  final int openExceptions;

  bool get isOnline => paymentMethod == 'online';
  bool get isClosed => status == 'delivered' || status == 'cancelled';
  /// Online order still waiting for money: the app may (re)start a payment; the server decides whether it is allowed.
  bool get awaitingPayment => isOnline && status != 'cancelled' && (paymentStatus == 'pending' || paymentStatus == 'failed');
  int get itemCount => items.fold(0, (a, i) => a + i.quantity);

  factory Order.fromJson(Map<String, dynamic> j) => Order(
        id: j['id'] as int, reference: '${j['reference']}', locationId: j['location_id'] as int, fulfillment: '${j['fulfillment_type']}',
        status: '${j['status']}', paymentMethod: '${j['payment_method']}', paymentStatus: '${j['payment_status']}',
        subtotal: '${j['subtotal']}', taxTotal: '${j['tax_total']}', discountTotal: '${j['discount_total']}', deliveryFee: '${j['delivery_fee']}',
        grandTotal: '${j['grand_total']}', currency: '${j['currency']}', pricesIncludeTax: j['prices_include_tax'] as bool? ?? false,
        items: _list(j['items']).map(OrderItem.fromJson).toList(), createdAt: _d(j['created_at'])!, updatedAt: _d(j['updated_at'])!,
        deliveryAddress: (j['delivery_address'] as Map?)?.cast<String, dynamic>(), cancelReason: _s(j['cancel_reason']),
        customerNote: _s(j['customer_note']), refundRequired: j['refund_required'] as bool? ?? false,
        reservationExpiresAt: _d(j['reservation_expires_at']), membershipBenefit: (j['membership_benefit'] as Map?)?.cast<String, dynamic>(),
        openExceptions: j['open_exceptions'] as int? ?? 0,
      );
}

/// Razorpay order created by the server (POST .../payments). The app hands these values to Razorpay Checkout as-is.
class PaymentStart {
  const PaymentStart({required this.status, required this.keyId, required this.providerOrderId, required this.amountMinor,
      required this.currency, required this.merchantName, required this.reference, this.prefill = const {}, this.failureReason});
  final String status;
  final String? keyId;
  final String? providerOrderId;
  final int amountMinor;
  final String currency;
  final String merchantName;
  final String reference;
  final Map<String, dynamic> prefill;
  final String? failureReason;

  bool get canOpenCheckout => keyId != null && providerOrderId != null && status != 'failed';

  factory PaymentStart.fromOrderJson(Map<String, dynamic> j) => PaymentStart(status: '${j['status']}', keyId: _s(j['key_id']),
      providerOrderId: _s(j['provider_order_id']), amountMinor: j['amount_minor'] as int, currency: '${j['currency']}',
      merchantName: _s(j['merchant_name']) ?? 'DealsMart', reference: _s(j['order_reference']) ?? '',
      prefill: (j['prefill'] as Map?)?.cast<String, dynamic>() ?? const {}, failureReason: _s(j['failure_reason']));

  factory PaymentStart.fromSubscriptionJson(Map<String, dynamic> j) => PaymentStart(status: '${j['payment_status']}', keyId: _s(j['key_id']),
      providerOrderId: _s(j['provider_order_id']), amountMinor: j['amount_minor'] as int, currency: '${j['currency']}',
      merchantName: 'DealsMart', reference: (j['subscription'] as Map?)?['plan_name']?.toString() ?? 'Membership',
      failureReason: _s(j['failure_reason']));
}

class Refund {
  const Refund({required this.id, required this.amountMinor, required this.currency, required this.reason, required this.status,
      required this.createdAt, this.processedAt});
  final int id;
  final int amountMinor;
  final String currency;
  final String reason;
  final String status;
  final DateTime createdAt;
  final DateTime? processedAt;

  factory Refund.fromJson(Map<String, dynamic> j) => Refund(id: j['id'] as int, amountMinor: j['amount_minor'] as int,
      currency: '${j['currency']}', reason: '${j['reason']}', status: '${j['status']}', createdAt: _d(j['created_at'])!,
      processedAt: _d(j['processed_at']));
}

/// GET /customer/orders/{id}/payment: the backend's view of the payment (the only source of "paid").
class PaymentStatusView {
  const PaymentStatusView({required this.paymentStatus, required this.isFinal, required this.amountMinor, required this.currency,
      required this.refunds, this.lastFailure});
  final String paymentStatus;
  final bool isFinal;
  final int amountMinor;
  final String currency;
  final List<Refund> refunds;
  final String? lastFailure;

  bool get paid => paymentStatus == 'paid' || paymentStatus == 'partially_refunded' || paymentStatus == 'refunded' ||
      paymentStatus == 'refund_pending';

  factory PaymentStatusView.fromJson(Map<String, dynamic> j) {
    final attempts = _list(j['attempts']);
    return PaymentStatusView(paymentStatus: '${j['payment_status']}', isFinal: j['final'] as bool? ?? false,
        amountMinor: j['amount_minor'] as int, currency: '${j['currency']}', refunds: _list(j['refunds']).map(Refund.fromJson).toList(),
        lastFailure: attempts.isEmpty ? null : _s(attempts.last['failure_reason']));
  }
}

class InvoiceBrief {
  const InvoiceBrief({required this.id, required this.orderId, required this.kind, required this.number, required this.issuedAt,
      required this.grandTotal, required this.currency});
  final int id;
  final int orderId;
  final String kind;
  final String number;
  final DateTime issuedAt;
  final String grandTotal;
  final String currency;

  factory InvoiceBrief.fromJson(Map<String, dynamic> j) => InvoiceBrief(id: j['id'] as int, orderId: j['order_id'] as int,
      kind: '${j['kind']}', number: '${j['number']}', issuedAt: _d(j['issued_at'])!, grandTotal: '${j['grand_total']}', currency: '${j['currency']}');
}

// --- memberships ------------------------------------------------------------------------------------------------------

class Benefit {
  const Benefit({required this.kind, required this.title, this.config = const {}});
  final String kind;
  final String title;
  final Map<String, dynamic> config;

  String? get minOrder => config['min_order_value']?.toString();

  factory Benefit.fromJson(Map<String, dynamic> j) => Benefit(kind: '${j['kind']}', title: _s(j['title']) ?? humanize('${j['kind']}'),
      config: (j['config'] as Map?)?.cast<String, dynamic>() ?? const {});
}

class Plan {
  const Plan({required this.id, required this.name, required this.durationMonths, required this.price, required this.currency,
      required this.pricesIncludeTax, required this.taxRatePct, required this.benefits, required this.purchasable,
      required this.refundWindowDays, this.description});
  final int id;
  final String name;
  final String? description;
  final int durationMonths;
  final String price;
  final String currency;
  final bool pricesIncludeTax;
  final String taxRatePct;
  final List<Benefit> benefits;
  final bool purchasable;
  final int refundWindowDays;

  factory Plan.fromJson(Map<String, dynamic> j) => Plan(id: j['id'] as int, name: '${j['name']}', description: _s(j['description']),
      durationMonths: j['duration_months'] as int, price: '${j['price']}', currency: '${j['currency']}',
      pricesIncludeTax: j['prices_include_tax'] as bool? ?? true, taxRatePct: '${j['tax_rate_pct']}',
      benefits: _list(j['benefits']).map(Benefit.fromJson).toList(), purchasable: j['purchasable'] as bool? ?? false,
      refundWindowDays: j['refund_window_days'] as int? ?? 0);
}

class Subscription {
  const Subscription({required this.id, required this.planId, required this.planName, required this.status, required this.durationMonths,
      required this.currency, required this.priceMinor, required this.benefits, required this.renewalOpen, required this.renewalDue,
      required this.cancelAtPeriodEnd, required this.cancellationRequested, required this.createdAt, this.startedAt, this.periodStart,
      this.periodEnd});
  final int id;
  final int planId;
  final String planName;
  final String status;
  final int durationMonths;
  final String currency;
  final int priceMinor;
  final List<Benefit> benefits;
  final bool renewalOpen;
  final bool renewalDue;
  final bool cancelAtPeriodEnd;
  final bool cancellationRequested;
  final DateTime createdAt;
  final DateTime? startedAt;
  final DateTime? periodStart;
  final DateTime? periodEnd;

  bool get isActive => status == 'active';
  bool get awaitingPayment => status == 'pending_payment';

  factory Subscription.fromJson(Map<String, dynamic> j) => Subscription(
        id: j['id'] as int, planId: j['plan_id'] as int, planName: '${j['plan_name']}', status: '${j['status']}',
        durationMonths: j['duration_months'] as int, currency: '${j['currency']}', priceMinor: j['price_minor'] as int,
        benefits: (j['benefits'] as List? ?? const []).whereType<Map>().map((b) => Benefit.fromJson(b.cast<String, dynamic>())).toList(),
        renewalOpen: j['renewal_open'] as bool? ?? false, renewalDue: j['renewal_due'] as bool? ?? false,
        cancelAtPeriodEnd: j['cancel_at_period_end'] as bool? ?? false, cancellationRequested: j['cancellation_requested'] as bool? ?? false,
        createdAt: _d(j['created_at'])!, startedAt: _d(j['started_at']), periodStart: _d(j['current_period_start']),
        periodEnd: _d(j['current_period_end']),
      );
}

/// GET /customer/subscriptions/current: the live membership (if any) and the benefits in force right now.
class Membership {
  const Membership({this.subscription, this.activeBenefits = const []});
  final Subscription? subscription;
  final List<Benefit> activeBenefits;

  factory Membership.fromJson(Map<String, dynamic> j) => Membership(
      subscription: j['subscription'] == null ? null : Subscription.fromJson((j['subscription'] as Map).cast<String, dynamic>()),
      activeBenefits: (j['benefits'] as List? ?? const []).whereType<Map>().map((b) => Benefit.fromJson(b.cast<String, dynamic>())).toList());
}

class SubscriptionEvent {
  const SubscriptionEvent({required this.event, required this.createdAt, this.toStatus});
  final String event;
  final String? toStatus;
  final DateTime createdAt;
  factory SubscriptionEvent.fromJson(Map<String, dynamic> j) =>
      SubscriptionEvent(event: '${j['event']}', toStatus: _s(j['to_status']), createdAt: _d(j['created_at'])!);
}

class SubscriptionPayment {
  const SubscriptionPayment({required this.id, required this.kind, required this.amountMinor, required this.currency, required this.status,
      required this.createdAt, this.failureReason, this.capturedAt});
  final int id;
  final String kind;
  final int amountMinor;
  final String currency;
  final String status;
  final DateTime createdAt;
  final String? failureReason;
  final DateTime? capturedAt;
  factory SubscriptionPayment.fromJson(Map<String, dynamic> j) => SubscriptionPayment(id: j['id'] as int, kind: '${j['kind']}',
      amountMinor: j['amount_minor'] as int, currency: '${j['currency']}', status: '${j['status']}', createdAt: _d(j['created_at'])!,
      failureReason: _s(j['failure_reason']), capturedAt: _d(j['captured_at']));
}

class SubscriptionDetail {
  const SubscriptionDetail({required this.subscription, required this.payments, required this.refunds, required this.events,
      required this.refundEligibility});
  final Subscription subscription;
  final List<SubscriptionPayment> payments;
  final List<Refund> refunds;
  final List<SubscriptionEvent> events;
  final String refundEligibility;

  factory SubscriptionDetail.fromJson(Map<String, dynamic> j) => SubscriptionDetail(
        subscription: Subscription.fromJson((j['subscription'] as Map).cast<String, dynamic>()),
        payments: _list(j['payments']).map(SubscriptionPayment.fromJson).toList(),
        refunds: _list(j['refunds']).map((r) => Refund.fromJson({...r, 'reason': r['reason'] ?? ''})).toList(),
        events: _list(j['events']).map(SubscriptionEvent.fromJson).toList(), refundEligibility: '${j['refund_eligibility'] ?? ''}',
      );
}

// --- reviews, feedback, returns ---------------------------------------------------------------------------------------

class Review {
  const Review({required this.id, required this.productId, required this.rating, required this.status, required this.author,
      required this.verifiedPurchase, required this.createdAt, this.productName, this.title, this.body, this.adminResponse, this.editCount = 0});
  final int id;
  final int productId;
  final String? productName;
  final int rating;
  final String? title;
  final String? body;
  final String status;
  final String author;
  final bool verifiedPurchase;
  final DateTime createdAt;
  final String? adminResponse;
  final int editCount;

  factory Review.fromJson(Map<String, dynamic> j) => Review(id: j['id'] as int, productId: j['product_id'] as int,
      productName: _s(j['product_name']), rating: j['rating'] as int, title: _s(j['title']), body: _s(j['body']), status: '${j['status']}',
      author: _s(j['author']) ?? 'Customer', verifiedPurchase: j['verified_purchase'] as bool? ?? false, createdAt: _d(j['created_at'])!,
      adminResponse: _s(j['admin_response']), editCount: j['edit_count'] as int? ?? 0);
}

class ReviewSummary {
  const ReviewSummary({required this.ratingAvg, required this.ratingCount, required this.distribution, required this.reviews});
  final double? ratingAvg;
  final int ratingCount;
  final Map<int, int> distribution;
  final List<Review> reviews;

  factory ReviewSummary.fromJson(Map<String, dynamic> j) => ReviewSummary(
        ratingAvg: (j['rating_avg'] as num?)?.toDouble(), ratingCount: j['rating_count'] as int? ?? 0,
        distribution: {for (final e in ((j['distribution'] as Map?) ?? const {}).entries) int.parse('${e.key}'): (e.value as num).toInt()},
        reviews: _list(j['reviews']).map(Review.fromJson).toList(),
      );
}

class OrderFeedback {
  const OrderFeedback({required this.id, required this.kind, required this.category, required this.comment, required this.status,
      required this.createdAt, this.rating, this.adminResponse});
  final int id;
  final String kind;
  final String category;
  final int? rating;
  final String comment;
  final String status;
  final String? adminResponse;
  final DateTime createdAt;

  factory OrderFeedback.fromJson(Map<String, dynamic> j) => OrderFeedback(id: j['id'] as int, kind: '${j['kind']}', category: '${j['category']}',
      rating: j['rating'] as int?, comment: '${j['comment']}', status: '${j['status']}', adminResponse: _s(j['admin_response']),
      createdAt: _d(j['created_at'])!);
}

class ReturnEligibility {
  const ReturnEligibility({required this.orderItemId, required this.productName, required this.skuCode, required this.quantity,
      required this.returnableQuantity, required this.eligible, required this.requiresImages, this.reason, this.deadline});
  final int orderItemId;
  final String productName;
  final String skuCode;
  final int quantity;
  final int returnableQuantity;
  final bool eligible;
  final bool requiresImages;
  final String? reason;
  final DateTime? deadline;

  factory ReturnEligibility.fromJson(Map<String, dynamic> j) => ReturnEligibility(orderItemId: j['order_item_id'] as int,
      productName: '${j['product_name']}', skuCode: '${j['sku_code']}', quantity: j['quantity'] as int,
      returnableQuantity: j['returnable_quantity'] as int, eligible: j['eligible'] as bool, requiresImages: j['requires_images'] as bool? ?? false,
      reason: _s(j['reason']), deadline: _d(j['deadline']));
}

class ReturnItem {
  const ReturnItem({required this.productName, required this.skuCode, required this.quantity, required this.acceptedQuantity});
  final String productName;
  final String skuCode;
  final int quantity;
  final int acceptedQuantity;
  factory ReturnItem.fromJson(Map<String, dynamic> j) => ReturnItem(productName: '${j['product_name']}', skuCode: '${j['sku_code']}',
      quantity: j['quantity'] as int, acceptedQuantity: j['accepted_quantity'] as int? ?? 0);
}

class ReturnEvent {
  const ReturnEvent({required this.event, required this.createdAt, this.toStatus});
  final String event;
  final String? toStatus;
  final DateTime createdAt;
  factory ReturnEvent.fromJson(Map<String, dynamic> j) =>
      ReturnEvent(event: '${j['event']}', toStatus: _s(j['to_status']), createdAt: _d(j['created_at'])!);
}

class ReturnRequest {
  const ReturnRequest({required this.id, required this.reference, required this.orderId, required this.orderNumber, required this.status,
      required this.reason, required this.currency, required this.itemsRefundMinor, required this.shippingRefundMinor, required this.items,
      required this.events, required this.createdAt, this.comment, this.refundStatus, this.refundMethod, this.decisionNote,
      this.pickupCarrier, this.pickupTrackingRef, this.pickupDate, this.imageIds = const []});
  final int id;
  final String reference;
  final int orderId;
  final String orderNumber;
  final String status;
  final String reason;
  final String? comment;
  final String currency;
  final int itemsRefundMinor;
  final int shippingRefundMinor;
  final String? refundStatus;
  final String? refundMethod;
  final String? decisionNote;
  final String? pickupCarrier;
  final String? pickupTrackingRef;
  final DateTime? pickupDate;
  final List<ReturnItem> items;
  final List<ReturnEvent> events;
  final DateTime createdAt;
  final List<int> imageIds;
  int get imageCount => imageIds.length;

  int get refundTotalMinor => itemsRefundMinor + shippingRefundMinor;
  bool get cancellable => status == 'requested' || status == 'approved';   // server re-checks (customer_cancel)

  factory ReturnRequest.fromJson(Map<String, dynamic> j) => ReturnRequest(
        id: j['id'] as int, reference: '${j['reference']}', orderId: j['order_id'] as int, orderNumber: '${j['order_number']}',
        status: '${j['status']}', reason: '${j['reason']}', comment: _s(j['comment']), currency: '${j['currency']}',
        itemsRefundMinor: j['items_refund_minor'] as int? ?? 0, shippingRefundMinor: j['shipping_refund_minor'] as int? ?? 0,
        refundStatus: _s(j['refund_status']), refundMethod: _s(j['refund_method']), decisionNote: _s(j['decision_note']),
        pickupCarrier: _s(j['pickup_carrier']), pickupTrackingRef: _s(j['pickup_tracking_ref']), pickupDate: _d(j['pickup_date']),
        items: _list(j['items']).map(ReturnItem.fromJson).toList(), events: _list(j['events']).map(ReturnEvent.fromJson).toList(),
        createdAt: _d(j['created_at'])!, imageIds: (j['image_ids'] as List? ?? const []).cast<int>(),
      );
}

// --- notifications, support, order history -----------------------------------------------------------------------------

class AppNotification {
  const AppNotification({required this.id, required this.kind, required this.title, required this.body, required this.data,
      required this.createdAt, this.readAt});
  final int id;
  final String kind;
  final String title;
  final String body;
  final Map<String, dynamic> data;
  final DateTime createdAt;
  final DateTime? readAt;

  bool get unread => readAt == null;

  String? get route => routeForNotificationData(data);

  factory AppNotification.fromJson(Map<String, dynamic> j) => AppNotification(id: j['id'] as int, kind: '${j['kind']}', title: '${j['title']}',
      body: '${j['body']}', data: (j['data'] as Map?)?.cast<String, dynamic>() ?? const {}, createdAt: _d(j['created_at'])!, readAt: _d(j['read_at']));
}

class NotificationPage {
  const NotificationPage(this.items, this.unread);
  final List<AppNotification> items;
  final int unread;
}

class SupportMessage {
  const SupportMessage({required this.id, required this.authorType, required this.body, required this.createdAt, this.authorName});
  final int id;
  final String authorType;
  final String? authorName;
  final String body;
  final DateTime createdAt;
  bool get mine => authorType == 'customer';
  factory SupportMessage.fromJson(Map<String, dynamic> j) => SupportMessage(id: j['id'] as int, authorType: '${j['author_type']}',
      authorName: _s(j['author_name']), body: '${j['body']}', createdAt: _d(j['created_at'])!);
}

class SupportTicket {
  const SupportTicket({required this.id, required this.reference, required this.category, required this.subject, required this.status,
      required this.createdAt, required this.updatedAt, this.orderId, this.orderReference, this.messages = const []});
  final int id;
  final String reference;
  final String category;
  final String subject;
  final String status;
  final int? orderId;
  final String? orderReference;
  final DateTime createdAt;
  final DateTime updatedAt;
  final List<SupportMessage> messages;

  bool get closed => status == 'closed';

  factory SupportTicket.fromJson(Map<String, dynamic> j) => SupportTicket(id: j['id'] as int, reference: '${j['reference']}',
      category: '${j['category']}', subject: '${j['subject']}', status: '${j['status']}', orderId: j['order_id'] as int?,
      orderReference: _s(j['order_reference']), createdAt: _d(j['created_at'])!, updatedAt: _d(j['updated_at'])!,
      messages: _list(j['messages']).map(SupportMessage.fromJson).toList());
}

class OrderHistoryEntry {
  const OrderHistoryEntry({required this.status, required this.event, required this.at});
  final String status;
  final String event;
  final DateTime at;
  factory OrderHistoryEntry.fromJson(Map<String, dynamic> j) =>
      OrderHistoryEntry(status: '${j['status']}', event: '${j['event']}', at: _d(j['at'])!);
}

/// In-app destination for a notification / push payload (ids only; the target screen loads and authorizes the data).
/// Only digits are accepted as ids, so a crafted payload cannot inject another route.
String? routeForNotificationData(Map<String, dynamic> data) {
  String? id(String k) {
    final v = '${data[k] ?? ''}';
    return RegExp(r'^\d{1,12}$').hasMatch(v) ? v : null;
  }
  if (id('ticket_id') != null) return '/support/${id('ticket_id')}';
  if (id('return_id') != null) return '/returns/${id('return_id')}';
  if (id('order_id') != null) {
    final status = '${data['status'] ?? data['event'] ?? ''}';
    final shouldTrack = data['track'] == true ||
        data['track'] == 'true' ||
        data['type'] == 'delivery_update' ||
        status == 'out_for_delivery' ||
        status == 'dispatched' ||
        data['action'] == 'track';
    if (shouldTrack) return '/orders/${id('order_id')}/track';
    return '/orders/${id('order_id')}';
  }
  if (id('subscription_id') != null) return '/membership';
  return null;
}


/// Home delivery of the customer's own order (GET /customer/orders/{id}/delivery). Only recorded times; a location only
/// while the order is out for delivery and the driver's last fix is fresh (never a route, history or arrival estimate).
class OrderDeliveryView {
  const OrderDeliveryView({
    required this.status,
    required this.attempt,
    this.driverFirstName,
    this.pickedUpAt,
    this.outForDeliveryAt,
    this.deliveredAt,
    required this.failed,
    this.receivedBy,
    this.cashCollected,
    required this.locationStatus,
    this.lat,
    this.lng,
    this.locationAt,
    this.orderId,
    this.deliveryId,
    this.accuracyM,
    this.headingDeg,
    this.speedKmh,
    this.trackingActive = false,
    this.isTerminal = false,
    this.canTrack = false,
    this.serverTime,
  });

  final String status;
  final int attempt;
  final String? driverFirstName;
  final DateTime? pickedUpAt;
  final DateTime? outForDeliveryAt;
  final DateTime? deliveredAt;
  final bool failed;
  final String? receivedBy;
  final String? cashCollected;
  final String locationStatus; // live | stale | no_signal | not_shared
  final double? lat;
  final double? lng;
  final DateTime? locationAt;
  final int? orderId;
  final int? deliveryId;
  final double? accuracyM;
  final double? headingDeg;
  final double? speedKmh;
  final bool trackingActive;
  final bool isTerminal;
  final bool canTrack;
  final DateTime? serverTime;

  bool get liveLocation => locationStatus == 'live' && lat != null && lng != null;
  bool get isEligibleActive => !isTerminal && (status == 'assigned' || status == 'picked_up' || status == 'out_for_delivery');

  factory OrderDeliveryView.fromJson(Map<String, dynamic> j) {
    final loc = j['location'] as Map<String, dynamic>?;
    return OrderDeliveryView(
      status: j['status'] as String,
      attempt: j['attempt'] as int? ?? 1,
      driverFirstName: j['driver_first_name'] as String?,
      pickedUpAt: _d(j['picked_up_at']),
      outForDeliveryAt: _d(j['out_for_delivery_at']),
      deliveredAt: _d(j['delivered_at']),
      failed: j['failed'] as bool? ?? false,
      receivedBy: j['received_by'] as String?,
      cashCollected: j['cash_collected']?.toString(),
      locationStatus: j['location_status'] as String? ?? 'not_shared',
      lat: double.tryParse('${loc?['lat']}'),
      lng: double.tryParse('${loc?['lng']}'),
      locationAt: _d(loc?['recorded_at']),
      orderId: j['order_id'] as int?,
      deliveryId: j['delivery_id'] as int?,
      accuracyM: double.tryParse('${loc?['accuracy_m']}'),
      headingDeg: double.tryParse('${loc?['heading_deg']}'),
      speedKmh: double.tryParse('${loc?['speed_kmh']}'),
      trackingActive: j['tracking_active'] as bool? ?? false,
      isTerminal: j['is_terminal'] as bool? ?? false,
      canTrack: j['can_track'] as bool? ?? false,
      serverTime: _d(j['server_time']),
    );
  }
}

// ============================================================================
// Phase 2: Family Accounts & Household Shopping Models
// ============================================================================

class HouseholdMember {
  const HouseholdMember({
    required this.id,
    required this.customerId,
    required this.fullName,
    required this.email,
    this.phone,
    required this.role,
    this.nickname,
    this.spendingLimit,
    required this.canCheckout,
    required this.canManageMembers,
    required this.canViewAllOrders,
    required this.status,
    required this.joinedAt,
  });

  final int id;
  final int customerId;
  final String fullName;
  final String email;
  final String? phone;
  final String role; // owner, adult, member, teen
  final String? nickname;
  final String? spendingLimit;
  final bool canCheckout;
  final bool canManageMembers;
  final bool canViewAllOrders;
  final String status;
  final DateTime joinedAt;

  bool get isOwner => role == 'owner';
  bool get isAdult => role == 'adult';
  bool get isTeen => role == 'teen';
  bool get isRegularMember => role == 'member';

  factory HouseholdMember.fromJson(Map<String, dynamic> j) => HouseholdMember(
        id: j['id'] as int,
        customerId: j['customer_id'] as int,
        fullName: _s(j['full_name']) ?? '',
        email: _s(j['email']) ?? '',
        phone: _s(j['phone']),
        role: _s(j['role']) ?? 'member',
        nickname: _s(j['nickname']),
        spendingLimit: _s(j['spending_limit']),
        canCheckout: j['can_checkout'] as bool? ?? false,
        canManageMembers: j['can_manage_members'] as bool? ?? false,
        canViewAllOrders: j['can_view_all_orders'] as bool? ?? false,
        status: _s(j['status']) ?? 'active',
        joinedAt: _d(j['joined_at']) ?? DateTime.now(),
      );
}

class HouseholdInvitation {
  const HouseholdInvitation({
    required this.id,
    required this.householdId,
    required this.email,
    required this.role,
    required this.inviteCode,
    required this.status,
    required this.expiresAt,
    required this.createdAt,
  });

  final int id;
  final int householdId;
  final String email;
  final String role;
  final String inviteCode;
  final String status;
  final DateTime expiresAt;
  final DateTime createdAt;

  factory HouseholdInvitation.fromJson(Map<String, dynamic> j) => HouseholdInvitation(
        id: j['id'] as int,
        householdId: j['household_id'] as int,
        email: _s(j['email']) ?? '',
        role: _s(j['role']) ?? 'member',
        inviteCode: _s(j['invite_code']) ?? '',
        status: _s(j['status']) ?? 'pending',
        expiresAt: _d(j['expires_at']) ?? DateTime.now(),
        createdAt: _d(j['created_at']) ?? DateTime.now(),
      );
}

class Household {
  const Household({
    required this.id,
    required this.name,
    required this.ownerId,
    required this.ownerName,
    required this.maxMembers,
    required this.memberCount,
    this.monthlySpendingLimit,
    required this.currentMonthSpent,
    required this.requireApprovalForMembers,
    required this.isActive,
    required this.userRole,
    required this.createdAt,
    required this.updatedAt,
    this.members = const [],
    this.pendingInvitations = const [],
  });

  final int id;
  final String name;
  final int ownerId;
  final String ownerName;
  final int maxMembers;
  final int memberCount;
  final String? monthlySpendingLimit;
  final String currentMonthSpent;
  final bool requireApprovalForMembers;
  final bool isActive;
  final String userRole;
  final DateTime createdAt;
  final DateTime updatedAt;
  final List<HouseholdMember> members;
  final List<HouseholdInvitation> pendingInvitations;

  bool get isOwner => userRole == 'owner';
  bool get isAdultOrOwner => userRole == 'owner' || userRole == 'adult';

  factory Household.fromJson(Map<String, dynamic> j) {
    final rawMembers = j['members'] as List? ?? const [];
    final rawInvites = j['pending_invitations'] as List? ?? const [];
    return Household(
      id: j['id'] as int,
      name: _s(j['name']) ?? '',
      ownerId: j['owner_id'] as int,
      ownerName: _s(j['owner_name']) ?? '',
      maxMembers: j['max_members'] as int? ?? 10,
      memberCount: j['member_count'] as int? ?? (rawMembers.isNotEmpty ? rawMembers.length : 1),
      monthlySpendingLimit: _s(j['monthly_spending_limit']),
      currentMonthSpent: _s(j['current_month_spent']) ?? '0.00',
      requireApprovalForMembers: j['require_approval_for_members'] as bool? ?? false,
      isActive: j['is_active'] as bool? ?? true,
      userRole: _s(j['user_role']) ?? 'member',
      createdAt: _d(j['created_at']) ?? DateTime.now(),
      updatedAt: _d(j['updated_at']) ?? DateTime.now(),
      members: rawMembers.map((m) => HouseholdMember.fromJson(m as Map<String, dynamic>)).toList(),
      pendingInvitations: rawInvites.map((i) => HouseholdInvitation.fromJson(i as Map<String, dynamic>)).toList(),
    );
  }
}

class SharedCartItem {
  const SharedCartItem({
    required this.id,
    required this.skuId,
    required this.skuCode,
    required this.productName,
    required this.quantity,
    required this.unitPrice,
    required this.lineTotal,
    required this.addedById,
    required this.addedByName,
    this.itemNotes,
    required this.status,
    this.approvedById,
    this.approvedByName,
    this.approvedAt,
    required this.createdAt,
  });

  final int id;
  final int skuId;
  final String skuCode;
  final String productName;
  final int quantity;
  final String unitPrice;
  final String lineTotal;
  final int addedById;
  final String addedByName;
  final String? itemNotes;
  final String status; // pending_approval, approved, rejected
  final int? approvedById;
  final String? approvedByName;
  final DateTime? approvedAt;
  final DateTime createdAt;

  bool get isApproved => status == 'approved';
  bool get isPending => status == 'pending_approval';
  bool get isRejected => status == 'rejected';

  factory SharedCartItem.fromJson(Map<String, dynamic> j) => SharedCartItem(
        id: j['id'] as int,
        skuId: j['sku_id'] as int,
        skuCode: _s(j['sku_code']) ?? '',
        productName: _s(j['product_name']) ?? '',
        quantity: j['quantity'] as int? ?? 1,
        unitPrice: _s(j['unit_price']) ?? '0.00',
        lineTotal: _s(j['line_total']) ?? '0.00',
        addedById: j['added_by_id'] as int,
        addedByName: _s(j['added_by_name']) ?? '',
        itemNotes: _s(j['item_notes']),
        status: _s(j['status']) ?? 'pending_approval',
        approvedById: j['approved_by_id'] as int?,
        approvedByName: _s(j['approved_by_name']),
        approvedAt: _d(j['approved_at']),
        createdAt: _d(j['created_at']) ?? DateTime.now(),
      );
}

class ShoppingListItem {
  const ShoppingListItem({
    required this.id,
    required this.listId,
    required this.itemName,
    required this.quantity,
    this.skuId,
    required this.addedById,
    required this.addedByName,
    this.assignedToId,
    this.assignedToName,
    required this.isChecked,
    this.checkedById,
    this.checkedAt,
    required this.createdAt,
  });

  final int id;
  final int listId;
  final String itemName;
  final int quantity;
  final int? skuId;
  final int addedById;
  final String addedByName;
  final int? assignedToId;
  final String? assignedToName;
  final bool isChecked;
  final int? checkedById;
  final DateTime? checkedAt;
  final DateTime createdAt;

  factory ShoppingListItem.fromJson(Map<String, dynamic> j) => ShoppingListItem(
        id: j['id'] as int,
        listId: j['list_id'] as int,
        itemName: _s(j['item_name']) ?? '',
        quantity: j['quantity'] as int? ?? 1,
        skuId: j['sku_id'] as int?,
        addedById: j['added_by_id'] as int,
        addedByName: _s(j['added_by_name']) ?? '',
        assignedToId: j['assigned_to_id'] as int?,
        assignedToName: _s(j['assigned_to_name']),
        isChecked: j['is_checked'] as bool? ?? false,
        checkedById: j['checked_by_id'] as int?,
        checkedAt: _d(j['checked_at']),
        createdAt: _d(j['created_at']) ?? DateTime.now(),
      );
}

class ShoppingList {
  const ShoppingList({
    required this.id,
    required this.householdId,
    required this.name,
    required this.isDefault,
    required this.createdById,
    required this.items,
    required this.createdAt,
  });

  final int id;
  final int householdId;
  final String name;
  final bool isDefault;
  final int createdById;
  final List<ShoppingListItem> items;
  final DateTime createdAt;

  factory ShoppingList.fromJson(Map<String, dynamic> j) => ShoppingList(
        id: j['id'] as int,
        householdId: j['household_id'] as int,
        name: _s(j['name']) ?? '',
        isDefault: j['is_default'] as bool? ?? false,
        createdById: j['created_by_id'] as int,
        items: _list(j['items']).map(ShoppingListItem.fromJson).toList(),
        createdAt: _d(j['created_at']) ?? DateTime.now(),
      );
}

// ============================================================================
// Phase 2: Product Subscriptions Models
// ============================================================================

class ProductSubItem {
  const ProductSubItem({
    required this.id,
    required this.skuId,
    required this.skuCode,
    required this.productName,
    required this.quantity,
    required this.estimatedUnitPrice,
    required this.estimatedLineTotal,
  });

  final int id;
  final int skuId;
  final String skuCode;
  final String productName;
  final int quantity;
  final String estimatedUnitPrice;
  final String estimatedLineTotal;

  factory ProductSubItem.fromJson(Map<String, dynamic> j) => ProductSubItem(
        id: j['id'] as int,
        skuId: j['sku_id'] as int,
        skuCode: _s(j['sku_code']) ?? '',
        productName: _s(j['product_name']) ?? '',
        quantity: j['quantity'] as int? ?? 1,
        estimatedUnitPrice: _s(j['estimated_unit_price']) ?? '0.00',
        estimatedLineTotal: _s(j['estimated_line_total']) ?? '0.00',
      );
}

class ScheduledDelivery {
  const ScheduledDelivery({
    required this.id,
    required this.scheduledDate,
    required this.status,
    this.skipReason,
    this.orderId,
    this.orderReference,
    this.failureReason,
  });

  final int id;
  final DateTime scheduledDate;
  final String status; // pending, processing, completed, skipped, failed
  final String? skipReason;
  final int? orderId;
  final String? orderReference;
  final String? failureReason;

  bool get isSkipped => status == 'skipped';
  bool get isCompleted => status == 'completed';
  bool get isPending => status == 'pending';

  factory ScheduledDelivery.fromJson(Map<String, dynamic> j) => ScheduledDelivery(
        id: j['id'] as int,
        scheduledDate: _d(j['scheduled_date']) ?? DateTime.now(),
        status: _s(j['status']) ?? 'pending',
        skipReason: _s(j['skip_reason']),
        orderId: j['order_id'] as int?,
        orderReference: _s(j['order_reference']),
        failureReason: _s(j['failure_reason']),
      );
}

class ProductSubscription {
  const ProductSubscription({
    required this.id,
    required this.customerId,
    required this.customerName,
    this.householdId,
    this.householdName,
    required this.locationId,
    required this.locationName,
    required this.status,
    required this.frequency,
    this.deliveryDayOfWeek,
    this.deliveryDayOfMonth,
    required this.preferredTimeWindow,
    required this.paymentMethod,
    required this.allowSubstitutions,
    this.notes,
    this.nextDeliveryDate,
    this.pausedUntil,
    required this.items,
    required this.estimatedSubtotal,
    required this.estimatedDeliveryFee,
    required this.estimatedGrandTotal,
    required this.upcomingDeliveries,
    required this.createdAt,
    required this.updatedAt,
  });

  final int id;
  final int customerId;
  final String customerName;
  final int? householdId;
  final String? householdName;
  final int locationId;
  final String locationName;
  final String status; // active, paused, cancelled, completed
  final String frequency; // daily, weekly, fortnightly, monthly
  final int? deliveryDayOfWeek;
  final int? deliveryDayOfMonth;
  final String preferredTimeWindow;
  final String paymentMethod;
  final bool allowSubstitutions;
  final String? notes;
  final DateTime? nextDeliveryDate;
  final DateTime? pausedUntil;
  final List<ProductSubItem> items;
  final String estimatedSubtotal;
  final String estimatedDeliveryFee;
  final String estimatedGrandTotal;
  final List<ScheduledDelivery> upcomingDeliveries;
  final DateTime createdAt;
  final DateTime updatedAt;

  bool get isActive => status == 'active';
  bool get isPaused => status == 'paused';
  bool get isCancelled => status == 'cancelled';

  factory ProductSubscription.fromJson(Map<String, dynamic> j) => ProductSubscription(
        id: j['id'] as int,
        customerId: j['customer_id'] as int,
        customerName: _s(j['customer_name']) ?? '',
        householdId: j['household_id'] as int?,
        householdName: _s(j['household_name']),
        locationId: j['location_id'] as int,
        locationName: _s(j['location_name']) ?? '',
        status: _s(j['status']) ?? 'active',
        frequency: _s(j['frequency']) ?? 'weekly',
        deliveryDayOfWeek: j['delivery_day_of_week'] as int?,
        deliveryDayOfMonth: j['delivery_day_of_month'] as int?,
        preferredTimeWindow: _s(j['preferred_time_window']) ?? '07:00-09:00',
        paymentMethod: _s(j['payment_method']) ?? 'cash_on_delivery',
        allowSubstitutions: j['allow_substitutions'] as bool? ?? true,
        notes: _s(j['notes']),
        nextDeliveryDate: _d(j['next_delivery_date']),
        pausedUntil: _d(j['paused_until']),
        items: _list(j['items']).map(ProductSubItem.fromJson).toList(),
        estimatedSubtotal: _s(j['estimated_subtotal']) ?? '0.00',
        estimatedDeliveryFee: _s(j['estimated_delivery_fee']) ?? '0.00',
        estimatedGrandTotal: _s(j['estimated_grand_total']) ?? '0.00',
        upcomingDeliveries: _list(j['upcoming_deliveries']).map(ScheduledDelivery.fromJson).toList(),
        createdAt: _d(j['created_at']) ?? DateTime.now(),
        updatedAt: _d(j['updated_at']) ?? DateTime.now(),
      );
}

class ProductSubSummary {
  const ProductSubSummary({
    required this.id,
    required this.customerId,
    required this.customerName,
    this.householdId,
    required this.status,
    required this.frequency,
    this.nextDeliveryDate,
    required this.itemCount,
    required this.estimatedTotal,
    required this.createdAt,
  });

  final int id;
  final int customerId;
  final String customerName;
  final int? householdId;
  final String status;
  final String frequency;
  final DateTime? nextDeliveryDate;
  final int itemCount;
  final String estimatedTotal;
  final DateTime createdAt;

  bool get isActive => status == 'active';
  bool get isPaused => status == 'paused';

  factory ProductSubSummary.fromJson(Map<String, dynamic> j) => ProductSubSummary(
        id: j['id'] as int,
        customerId: j['customer_id'] as int,
        customerName: _s(j['customer_name']) ?? '',
        householdId: j['household_id'] as int?,
        status: _s(j['status']) ?? 'active',
        frequency: _s(j['frequency']) ?? 'weekly',
        nextDeliveryDate: _d(j['next_delivery_date']),
        itemCount: j['item_count'] as int? ?? 0,
        estimatedTotal: _s(j['estimated_total']) ?? '0.00',
        createdAt: _d(j['created_at']) ?? DateTime.now(),
      );
}

class SubscriptionCalendarEntry {
  const SubscriptionCalendarEntry({
    required this.date,
    required this.subscriptionId,
    required this.customerName,
    required this.status,
    required this.frequency,
    required this.preferredTimeWindow,
    required this.itemCount,
    required this.estimatedTotal,
  });

  final DateTime date;
  final int subscriptionId;
  final String customerName;
  final String status;
  final String frequency;
  final String preferredTimeWindow;
  final int itemCount;
  final String estimatedTotal;

  factory SubscriptionCalendarEntry.fromJson(Map<String, dynamic> j) => SubscriptionCalendarEntry(
        date: _d(j['date']) ?? DateTime.now(),
        subscriptionId: j['subscription_id'] as int,
        customerName: _s(j['customer_name']) ?? '',
        status: _s(j['status']) ?? 'active',
        frequency: _s(j['frequency']) ?? 'weekly',
        preferredTimeWindow: _s(j['preferred_time_window']) ?? '',
        itemCount: j['item_count'] as int? ?? 0,
        estimatedTotal: _s(j['estimated_total']) ?? '0.00',
      );
}

class CampaignBanner {
  const CampaignBanner({
    required this.id,
    required this.title,
    this.subtitle,
    this.tag,
    this.ctaLabel = 'Shop Now',
    this.destinationType = 'category',
    this.destinationTarget,
    this.imageUrl,
    this.badgeText,
    this.isActive = true,
    this.priority = 0,
    this.locationId,
    this.regionId,
    this.startAt,
    this.endAt,
  });

  final int id;
  final String title;
  final String? subtitle;
  final String? tag;
  final String ctaLabel;
  final String destinationType;
  final String? destinationTarget;
  final String? imageUrl;
  final String? badgeText;
  final bool isActive;
  final int priority;
  final int? locationId;
  final int? regionId;
  final DateTime? startAt;
  final DateTime? endAt;

  factory CampaignBanner.fromJson(Map<String, dynamic> j) => CampaignBanner(
        id: j['id'] as int,
        title: _s(j['title']) ?? '',
        subtitle: _s(j['subtitle']),
        tag: _s(j['tag']),
        ctaLabel: _s(j['cta_label']) ?? 'Shop Now',
        destinationType: _s(j['destination_type']) ?? 'category',
        destinationTarget: _s(j['destination_target']),
        imageUrl: _s(j['image_url']),
        badgeText: _s(j['badge_text']),
        isActive: j['is_active'] as bool? ?? true,
        priority: j['priority'] as int? ?? 0,
        locationId: j['location_id'] as int?,
        regionId: j['region_id'] as int?,
        startAt: _d(j['start_at']),
        endAt: _d(j['end_at']),
      );
}

class SearchSuggestion {
  const SearchSuggestion({
    required this.id,
    required this.text,
    required this.type,
    this.categoryId,
  });
  final int id;
  final String text;
  final String type; // "product" or "category"
  final int? categoryId;

  factory SearchSuggestion.fromJson(Map<String, dynamic> j) => SearchSuggestion(
        id: j['id'] as int,
        text: _s(j['text']) ?? '',
        type: _s(j['type']) ?? 'product',
        categoryId: j['category_id'] as int?,
      );
}


