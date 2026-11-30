import 'dart:async';

import 'package:razorpay_flutter/razorpay_flutter.dart';

import 'api.dart';
import 'commerce_models.dart';
import 'commerce_repositories.dart';

/// Result of the Razorpay Checkout sheet. A success here is only the gateway's *claim*; the order counts as paid only
/// when the DealsMart API says so (signature verified server-side, or the webhook processed).
sealed class GatewayResult {
  const GatewayResult();
}

class GatewaySuccess extends GatewayResult {
  const GatewaySuccess(this.proof);
  final GatewayProof proof;
}

class GatewayFailure extends GatewayResult {
  const GatewayFailure(this.message, {this.cancelled = false});
  final String message;
  final bool cancelled;
}

/// The customer chose a wallet that completes outside the sheet; only the server can tell the outcome.
class GatewayExternalWallet extends GatewayResult {
  const GatewayExternalWallet(this.wallet);
  final String wallet;
}

abstract class PaymentGateway {
  Future<GatewayResult> open(PaymentStart start, {required String description});
}

/// Razorpay Standard Checkout through the official SDK. The key id, order id and amount come from the server's payment
/// attempt (never from the app); no card / UPI data passes through DealsMart code.
class RazorpayGateway implements PaymentGateway {
  @override
  Future<GatewayResult> open(PaymentStart start, {required String description}) {
    final rp = Razorpay();
    final done = Completer<GatewayResult>();
    void finish(GatewayResult r) {
      if (!done.isCompleted) done.complete(r);
    }

    rp.on(Razorpay.EVENT_PAYMENT_SUCCESS, (PaymentSuccessResponse r) {
      if (r.orderId == null || r.paymentId == null || r.signature == null) {
        finish(const GatewayFailure('The payment response was incomplete'));
      } else {
        finish(GatewaySuccess(GatewayProof(orderId: r.orderId!, paymentId: r.paymentId!, signature: r.signature!)));
      }
    });
    rp.on(Razorpay.EVENT_PAYMENT_ERROR, (PaymentFailureResponse r) => finish(GatewayFailure(
        r.code == Razorpay.PAYMENT_CANCELLED ? 'Payment cancelled' : 'The payment did not go through',
        cancelled: r.code == Razorpay.PAYMENT_CANCELLED)));
    rp.on(Razorpay.EVENT_EXTERNAL_WALLET, (ExternalWalletResponse r) => finish(GatewayExternalWallet(r.walletName ?? 'wallet')));
    try {
      rp.open({
        'key': start.keyId, 'order_id': start.providerOrderId, 'amount': start.amountMinor, 'currency': start.currency,
        'name': start.merchantName, 'description': description,
        'prefill': {for (final e in start.prefill.entries) if (e.value != null) e.key: '${e.value}'},
        'retry': {'enabled': true, 'max_count': 2},
      });
    } catch (_) {
      finish(const GatewayFailure('Could not open the payment screen'));
    }
    return done.future.whenComplete(rp.clear);
  }
}

enum PayOutcome { paid, pending, failed, cancelled }

class PayResult {
  const PayResult(this.outcome, this.message);
  final PayOutcome outcome;
  final String message;
}

/// One payment run: open Checkout for a server-created attempt, send the proof to the server, then read the server's
/// status until it is final (or report "still confirming"). Never reports success from the gateway alone.
class PaymentRunner {
  PaymentRunner(this.gateway, {this.pollInterval = const Duration(seconds: 2), this.pollAttempts = 5});
  final PaymentGateway gateway;
  final Duration pollInterval;
  final int pollAttempts;

  /// [verify] sends the gateway proof; [check] reads the server state: true = paid, false = failed for good, null = not final.
  Future<PayResult> run({required PaymentStart start, required String description, required Future<void> Function(GatewayProof) verify,
      required Future<bool?> Function() check}) async {
    if (start.status == 'captured') {
      return _confirm(check);              // the server already holds the money (recovered attempt): never charge again
    }
    if (!start.canOpenCheckout) {
      return PayResult(PayOutcome.failed, start.failureReason ?? 'Online payment could not be started. Please try again.');
    }
    final r = await gateway.open(start, description: description);
    switch (r) {
      case GatewaySuccess(:final proof):
        try {
          await verify(proof);
        } on ApiError {
          // the webhook may still confirm it; fall through to reading the server state
        }
        return _confirm(check);
      case GatewayExternalWallet():
        return _confirm(check);
      case GatewayFailure(:final message, :final cancelled):
        final state = await _safe(check);
        if (state == true) return const PayResult(PayOutcome.paid, 'Payment received');
        return PayResult(cancelled ? PayOutcome.cancelled : PayOutcome.failed, message);
    }
  }

  Future<PayResult> _confirm(Future<bool?> Function() check) async {
    for (var i = 0; i < pollAttempts; i++) {
      final state = await _safe(check);
      if (state == true) return const PayResult(PayOutcome.paid, 'Payment received');
      if (state == false) return const PayResult(PayOutcome.failed, 'The payment was not completed');
      if (i < pollAttempts - 1) await Future<void>.delayed(pollInterval);
    }
    return const PayResult(PayOutcome.pending,
        'We are confirming your payment with the bank. This order updates automatically once it is confirmed; you are not charged twice.');
  }

  static Future<bool?> _safe(Future<bool?> Function() check) async {
    try {
      return await check();
    } on ApiError {
      return null;
    }
  }
}

/// Order payment: server-created attempt -> Checkout -> server verification / status.
Future<PayResult> payOrder(OrderRepository orders, PaymentRunner runner, Order order, {required String idempotencyKey}) async {
  final start = await orders.startPayment(order.id, idempotencyKey: idempotencyKey);
  return runner.run(
    start: start, description: 'Order ${order.reference}',
    verify: (p) => orders.verifyPayment(order.id, p),
    check: () async {
      final s = await orders.payment(order.id);
      if (s.paid) return true;
      return s.isFinal || s.paymentStatus == 'cancelled' ? false : null;
    },
  );
}

/// Membership payment (new or renewal): counted only when the server has captured that term's payment.
Future<PayResult> payMembership(MembershipRepository repo, PaymentRunner runner, Subscription sub, PaymentStart start) => runner.run(
      start: start, description: 'Membership ${sub.planName}',
      verify: (p) => repo.verify(sub.id, p),
      check: () async {
        final d = await repo.detail(sub.id);
        if (d.payments.isEmpty) return null;
        final latest = d.payments.reduce((a, b) => a.id > b.id ? a : b);
        if (latest.status == 'captured') return true;
        return latest.status == 'failed' || latest.status == 'expired' ? false : null;
      },
    );
