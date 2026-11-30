import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';

import '../../core/api.dart';
import '../../core/commerce_models.dart';
import '../../core/idempotency.dart';
import '../../core/models.dart';
import '../../core/providers.dart';
import '../../core/theme.dart';
import '../../core/ui.dart';
import '../../core/widgets.dart';
import '../profile/account_screens.dart' show addressesProvider;

Branch? branchById(WidgetRef ref, int? id) {
  for (final b in ref.watch(branchesProvider).valueOrNull ?? const <Branch>[]) {
    if (b.id == id) return b;
  }
  return null;
}

String stockLabel(String status) => switch (status) {
      'available' => 'In stock',
      'insufficient' => 'Only part of this quantity is in stock',
      'out_of_stock' => 'Out of stock at this store',
      'choose_store' => 'Choose a store to check stock',
      'store_unavailable' => 'This store is not taking orders right now',
      _ => humanize(status),
    };

class CartScreen extends ConsumerStatefulWidget {
  const CartScreen({super.key});
  @override
  ConsumerState<CartScreen> createState() => _CartScreenState();
}

class _CartScreenState extends ConsumerState<CartScreen> {
  final _busy = <int>{};

  @override
  void initState() {
    super.initState();
    Future.microtask(() => ref.invalidate(cartProvider)); // always the server's current cart (and detects expiry)
  }

  Future<void> _mutate(int skuId, Future<CartView> Function() call) async {
    setState(() => _busy.add(skuId));
    try {
      await call();
    } on ApiError catch (e) {
      if (mounted) toast(context, e.message);
    } finally {
      ref.invalidate(cartProvider);
      if (mounted) setState(() => _busy.remove(skuId));
    }
  }

  @override
  Widget build(BuildContext context) {
    final cart = ref.watch(cartProvider);
    final c = cart.valueOrNull;
    final branch = branchById(ref, c?.locationId);
    final blocked = c == null || c.items.isEmpty || c.items.any((i) => !i.sellable || i.status == 'out_of_stock' || i.status == 'choose_store');
    return Scaffold(
      appBar: AppBar(title: const Text('Your cart'), actions: [
        IconButton(
          icon: const Icon(Icons.group_outlined),
          tooltip: 'Family Shared Cart',
          onPressed: () => context.push('/family/cart'),
        ),
        if (c != null && c.items.isNotEmpty)
          TextButton(onPressed: () async {
            final ok = await _confirm(context, 'Empty your cart?', 'All items will be removed.', 'Empty cart');
            if (ok) await _mutate(-1, () => ref.read(checkoutRepoProvider).clear());
          }, child: const Text('Clear')),
      ]),
      bottomNavigationBar: c == null || c.items.isEmpty ? null : SafeArea(child: Padding(
        padding: const EdgeInsets.fromLTRB(16, 8, 16, 12),
        child: FilledButton(
          key: const Key('go-checkout'),
          onPressed: blocked || _busy.isNotEmpty ? null : () => context.push('/checkout'),
          child: Text(c.estimateTotal == null ? 'Checkout' : 'Checkout · ${money(c.estimateTotal, c.currency ?? 'INR')}'),
        ),
      )),
      body: cart.when(
        loading: () => const Center(child: CircularProgressIndicator()),
        error: (e, _) => StateMessage.error(e, () => ref.invalidate(cartProvider)),
        data: (c) {
          if (c == null || c.items.isEmpty) {
            return StateMessage(icon: Icons.shopping_bag_outlined, title: 'Your cart is empty', message: 'Products you add appear here.',
                action: 'Browse products', onAction: () => context.go('/home'));
          }
          final currency = c.currency ?? branch?.currency ?? 'INR';
          return RefreshIndicator(
            onRefresh: () async => ref.invalidate(cartProvider),
            child: ListView(padding: const EdgeInsets.all(16), children: [
              if (branch != null)
                Padding(padding: const EdgeInsets.only(bottom: 12), child: Row(children: [
                  const Icon(Icons.storefront_rounded, color: DM.blue, size: 20), const SizedBox(width: 8),
                  Expanded(child: Text('From ${branch.name}, ${branch.city}', style: const TextStyle(fontWeight: FontWeight.w700))),
                ])),
              for (final i in c.items)
                Panel(
                  padding: const EdgeInsets.all(12),
                  child: Row(
                    crossAxisAlignment: CrossAxisAlignment.center,
                    children: [
                      // Product Image Thumbnail
                      GestureDetector(
                        onTap: i.productId != null ? () => context.push('/product/${i.productId}') : null,
                        child: ClipRRect(
                          borderRadius: BorderRadius.circular(12),
                          child: Container(
                            width: 64,
                            height: 64,
                            color: const Color(0xFFF8FAFC),
                            child: i.imageUrl != null && i.imageUrl!.isNotEmpty
                                ? Image.network(
                                    ref.watch(apiProvider).mediaUrl(i.imageUrl!),
                                    fit: BoxFit.cover,
                                    errorBuilder: (context, error, stackTrace) => _cartFallbackArt(i),
                                  )
                                : _cartFallbackArt(i),
                          ),
                        ),
                      ),
                      const SizedBox(width: 12),
                      Expanded(
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            GestureDetector(
                              onTap: i.productId != null ? () => context.push('/product/${i.productId}') : null,
                              child: Text(
                                i.productName ?? 'Item ${i.skuId}',
                                style: const TextStyle(fontWeight: FontWeight.w800, fontSize: 14),
                                maxLines: 2,
                                overflow: TextOverflow.ellipsis,
                              ),
                            ),
                            const SizedBox(height: 2),
                            if (i.skuCode != null)
                              Text(i.skuCode!, style: const TextStyle(color: DM.ink3, fontSize: 11)),
                            if (i.unitPrice != null)
                              Text('${money(i.unitPrice, currency)} each', style: const TextStyle(color: DM.ink2, fontSize: 12.5)),
                            if (i.status.isNotEmpty && i.status != 'available')
                              Padding(
                                padding: const EdgeInsets.only(top: 4),
                                child: StatusPill(stockLabel(i.status),
                                    tone: i.status == 'insufficient' ? Tone.warn : Tone.crit),
                              ),
                          ],
                        ),
                      ),
                      const SizedBox(width: 8),
                      Column(
                        crossAxisAlignment: CrossAxisAlignment.end,
                        children: [
                          Text(money(i.lineTotal, currency), style: const TextStyle(fontWeight: FontWeight.w900, fontSize: 15)),
                          const SizedBox(height: 4),
                          _busy.contains(i.skuId)
                              ? const Padding(
                                  padding: EdgeInsets.all(12),
                                  child: SizedBox(width: 20, height: 20, child: CircularProgressIndicator(strokeWidth: 2)),
                                )
                              : QtyStepper(
                                  qty: i.quantity,
                                  label: i.productName ?? 'item',
                                  onChanged: (q) => _mutate(
                                    i.skuId,
                                    () => q == 0
                                        ? ref.read(cartRepoProvider).remove(i.skuId)
                                        : ref.read(checkoutRepoProvider).setQuantity(i.skuId, q),
                                  ),
                                ),
                        ],
                      ),
                    ],
                  ),
                ),
              Panel(child: Column(children: [
                AmountRow('Estimated total', money(c.estimateTotal, currency), strong: true),
                const SizedBox(height: 4),
                Text(c.notice.isEmpty ? 'Delivery fee and final prices are confirmed at checkout.' : '${c.notice} Delivery fee is added at checkout.',
                    style: const TextStyle(color: DM.ink3, fontSize: 12)),
              ])),
            ]),
          );
        },
      ),
    );
  }
}

Widget _cartFallbackArt(CartLine i) => Container(
      color: const Color(0xFFF1F5F9),
      child: const Center(
        child: Icon(Icons.shopping_bag_outlined, color: DM.ink3, size: 28),
      ),
    );

class QtyStepper extends StatelessWidget {
  const QtyStepper({super.key, required this.qty, required this.onChanged, required this.label, this.max = 99});
  final int qty;
  final int max;
  final String label;
  final ValueChanged<int> onChanged;
  @override
  Widget build(BuildContext context) => Container(
        decoration: BoxDecoration(color: DM.canvas, borderRadius: BorderRadius.circular(12)),
        child: Row(mainAxisSize: MainAxisSize.min, children: [
          IconButton(visualDensity: VisualDensity.compact, tooltip: qty == 1 ? 'Remove $label' : 'Decrease quantity of $label',
              onPressed: () => onChanged(qty - 1), icon: Icon(qty == 1 ? Icons.delete_outline_rounded : Icons.remove_rounded, size: 20)),
          Text('$qty', semanticsLabel: 'Quantity $qty', style: const TextStyle(fontWeight: FontWeight.w800)),
          IconButton(visualDensity: VisualDensity.compact, tooltip: 'Increase quantity of $label',
              onPressed: qty < max ? () => onChanged(qty + 1) : null, icon: const Icon(Icons.add_rounded, size: 20)),
        ]),
      );
}

Future<bool> _confirm(BuildContext context, String title, String body, String action) async =>
    await showDialog<bool>(context: context, builder: (ctx) => AlertDialog(title: Text(title), content: Text(body), actions: [
      TextButton(onPressed: () => Navigator.pop(ctx, false), child: const Text('Keep')),
      FilledButton(style: FilledButton.styleFrom(minimumSize: const Size(0, 44)), onPressed: () => Navigator.pop(ctx, true), child: Text(action)),
    ])) ?? false;

// --- checkout ---------------------------------------------------------------------------------------------------------

const paymentLabels = {'online': 'Pay online (UPI, cards, netbanking)', 'cash_on_delivery': 'Cash on delivery', 'pay_at_pickup': 'Pay at the store'};

class CheckoutScreen extends ConsumerStatefulWidget {
  const CheckoutScreen({super.key});
  @override
  ConsumerState<CheckoutScreen> createState() => _CheckoutScreenState();
}

class _CheckoutScreenState extends ConsumerState<CheckoutScreen> {
  String? fulfillment;
  String paymentMethod = 'online';
  int? addressId;
  final _note = TextEditingController();
  final _couponController = TextEditingController();
  String? couponCode;
  bool applyingCoupon = false;
  String? couponError;
  CheckoutQuote? quote;
  String? quoteError;
  bool quoting = false, placing = false;
  int _quoteSeq = 0;
  // one key per quote: retrying "Place order" for the same quote can never create a second order
  String? _orderKey;
  String? _keyForToken;

  @override
  void dispose() {
    _note.dispose();
    _couponController.dispose();
    super.dispose();
  }

  List<String> _methods() => fulfillment == 'pickup' ? ['online', 'pay_at_pickup'] : ['online', 'cash_on_delivery'];

  Future<void> _requote() async {
    if (fulfillment == null || (fulfillment == 'delivery' && addressId == null)) {
      setState(() => quote = null);
      return;
    }
    final seq = ++_quoteSeq;
    setState(() {
      quoting = true;
      quoteError = null;
    });
    try {
      final q = await ref.read(checkoutRepoProvider).preview(fulfillment: fulfillment!, addressId: fulfillment == 'delivery' ? addressId : null,
          paymentMethod: paymentMethod, couponCode: couponCode);
      if (!mounted || seq != _quoteSeq) return;
      setState(() => quote = q);
    } on ApiError catch (e) {
      if (!mounted || seq != _quoteSeq) return;
      setState(() {
        quote = null;
        quoteError = e.message;
      });
    } finally {
      if (mounted && seq == _quoteSeq) setState(() => quoting = false);
    }
  }

  Future<void> _applyCoupon([String? code]) async {
    final clean = (code ?? _couponController.text).trim().toUpperCase();
    if (clean.isEmpty) return;
    if (fulfillment == null || (fulfillment == 'delivery' && addressId == null)) {
      toast(context, 'Please select a delivery address first');
      return;
    }
    setState(() {
      applyingCoupon = true;
      couponError = null;
    });
    try {
      final q = await ref.read(checkoutRepoProvider).preview(
          fulfillment: fulfillment!,
          addressId: fulfillment == 'delivery' ? addressId : null,
          paymentMethod: paymentMethod,
          couponCode: clean);
      if (mounted) {
        setState(() {
          couponCode = clean;
          _couponController.text = clean;
          quote = q;
        });
        toast(context, 'Coupon $clean applied!');
      }
    } on ApiError catch (e) {
      if (mounted) {
        setState(() => couponError = e.message);
        toast(context, e.message);
      }
    } finally {
      if (mounted) setState(() => applyingCoupon = false);
    }
  }

  void _removeCoupon() {
    setState(() {
      couponCode = null;
      _couponController.clear();
      couponError = null;
    });
    _requote();
  }

  Future<void> _place() async {
    final q = quote;
    if (q == null || placing) return;
    if (_keyForToken != q.checkoutToken) {
      _orderKey = newIdempotencyKey('order');
      _keyForToken = q.checkoutToken;
    }
    setState(() => placing = true);
    try {
      final order = await ref.read(checkoutRepoProvider).placeOrder(q, addressId: q.fulfillment == 'delivery' ? addressId : null,
          note: _note.text, idempotencyKey: _orderKey!);
      ref.invalidate(cartProvider);
      ref.invalidate(ordersProvider);
      if (!mounted) return;
      context.pushReplacement('/orders/${order.id}?${order.awaitingPayment ? 'pay=1' : 'placed=1'}');
    } on ApiError catch (e) {
      if (!mounted) return;
      toast(context, e.message);
      if (e.status == 409 || e.status == 422) await _requote();   // quote expired or prices / stock changed: show the new quote
    } finally {
      if (mounted) setState(() => placing = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final cart = ref.watch(cartProvider).valueOrNull;
    final branch = branchById(ref, cart?.locationId);
    final addresses = ref.watch(addressesProvider);
    final membership = ref.watch(membershipProvider).valueOrNull;
    if (fulfillment == null && branch != null) {
      fulfillment = branch.delivery ? 'delivery' : branch.pickup ? 'pickup' : null;
      if (fulfillment != null) Future.microtask(_requote);
    }
    final rows = addresses.valueOrNull ?? const <Address>[];
    if (fulfillment == 'delivery' && addressId == null && rows.isNotEmpty) {
      addressId = (rows.where((a) => a.isDefault).firstOrNull ?? rows.first).id;
      Future.microtask(_requote);
    }
    final currency = quote?.currency ?? branch?.currency ?? 'INR';
    return Scaffold(
      appBar: AppBar(title: const Text('Checkout')),
      bottomNavigationBar: SafeArea(child: Padding(
        padding: const EdgeInsets.fromLTRB(16, 8, 16, 12),
        child: FilledButton(
          key: const Key('place-order'),
          onPressed: quote != null && quote!.canPlaceOrder && !quoting && !placing ? _place : null,
          child: placing
              ? const SizedBox(width: 22, height: 22, child: CircularProgressIndicator(strokeWidth: 2.5, color: Colors.white))
              : Text(quote == null ? 'Place order' : paymentMethod == 'online'
                  ? 'Place order & pay ${money(quote!.grandTotal, currency)}' : 'Place order · ${money(quote!.grandTotal, currency)}'),
        ),
      )),
      body: branch == null
          ? const Center(child: CircularProgressIndicator())
          : ListView(padding: const EdgeInsets.all(16), children: [
              Panel(title: 'How do you want it?', child: Column(children: [
                if (!branch.delivery && !branch.pickup)
                  const Text('This store is not accepting orders right now.', style: TextStyle(color: DM.crit)),
                Row(children: [
                  if (branch.delivery)
                    Expanded(child: _Choice(icon: Icons.delivery_dining_rounded, label: 'Home delivery', selected: fulfillment == 'delivery',
                        onTap: () {
                          setState(() {
                            fulfillment = 'delivery';
                            paymentMethod = 'online';
                          });
                          _requote();
                        })),
                  if (branch.delivery && branch.pickup) const SizedBox(width: 10),
                  if (branch.pickup)
                    Expanded(child: _Choice(icon: Icons.store_rounded, label: 'Store pickup', selected: fulfillment == 'pickup',
                        onTap: () {
                          setState(() {
                            fulfillment = 'pickup';
                            paymentMethod = 'online';
                          });
                          _requote();
                        })),
                ]),
                if (fulfillment == 'pickup')
                  Padding(padding: const EdgeInsets.only(top: 10), child: Text('Collect from ${branch.name}, ${branch.city}',
                      style: const TextStyle(color: DM.ink2))),
              ])),
              if (fulfillment == 'delivery')
                Panel(title: 'Deliver to', trailing: TextButton(onPressed: () async {
                  await context.push('/profile/addresses');
                  ref.invalidate(addressesProvider);
                }, child: Text(rows.isEmpty ? 'Add' : 'Manage')), child: addresses.when(
                  loading: () => const LinearProgressIndicator(),
                  error: (e, _) => InlineError(e, () => ref.invalidate(addressesProvider)),
                  data: (rows) => rows.isEmpty
                      ? const Text('Add a delivery address to continue.', style: TextStyle(color: DM.ink2))
                      : RadioGroup<int>(
                          groupValue: addressId,
                          onChanged: (v) {
                            setState(() => addressId = v);
                            _requote();
                          },
                          child: Column(children: [
                            for (final a in rows)
                              RadioListTile<int>(value: a.id, contentPadding: EdgeInsets.zero,
                                  title: Text(a.label, style: const TextStyle(fontWeight: FontWeight.w700)),
                                  subtitle: Text('${a.recipientName} · ${a.oneLine}')),
                          ]),
                        ),
                )),
              Panel(title: 'Payment', child: RadioGroup<String>(
                groupValue: paymentMethod,
                onChanged: (v) {
                  setState(() => paymentMethod = v!);
                  _requote();
                },
                child: Column(children: [
                  for (final m in _methods())
                    RadioListTile<String>(value: m, contentPadding: EdgeInsets.zero, title: Text(paymentLabels[m]!),
                        secondary: Icon(m == 'online' ? Icons.lock_rounded : Icons.payments_outlined, color: DM.blue)),
                ]),
              )),
              if (quoteError != null)
                Panel(child: Row(children: [
                  const Icon(Icons.info_outline_rounded, color: DM.crit), const SizedBox(width: 10),
                  Expanded(child: Text(quoteError!, key: const Key('quote-error'), style: const TextStyle(color: DM.crit))),
                ])),
              if (quoting && quote == null) const Padding(padding: EdgeInsets.all(24), child: Center(child: CircularProgressIndicator())),
              if (quote != null) _QuoteSummary(q: quote!, membershipActive: membership?.subscription?.isActive ?? false, updating: quoting),
              if (quote != null)
                Panel(
                  title: 'Coupons & Offers',
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      if (couponCode != null)
                        Container(
                          padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
                          decoration: BoxDecoration(
                            color: const Color(0xFFDCFCE7),
                            borderRadius: BorderRadius.circular(12),
                            border: Border.all(color: const Color(0xFF86EFAC)),
                          ),
                          child: Row(
                            children: [
                              const Icon(Icons.check_circle_rounded, color: Color(0xFF16A34A), size: 22),
                              const SizedBox(width: 10),
                              Expanded(
                                child: Column(
                                  crossAxisAlignment: CrossAxisAlignment.start,
                                  children: [
                                    Text(
                                      couponCode!,
                                      style: const TextStyle(fontWeight: FontWeight.w800, color: Color(0xFF15803D), fontSize: 14),
                                    ),
                                    Text(
                                      quote?.couponTitle ?? 'Promo code applied',
                                      style: const TextStyle(color: Color(0xFF166534), fontSize: 12),
                                    ),
                                  ],
                                ),
                              ),
                              TextButton(
                                key: const Key('remove-coupon-button'),
                                onPressed: _removeCoupon,
                                child: const Text('Remove', style: TextStyle(color: DM.crit, fontWeight: FontWeight.w700)),
                              ),
                            ],
                          ),
                        )
                      else ...[
                        Row(
                          children: [
                            Expanded(
                              child: TextField(
                                key: const Key('coupon-input'),
                                controller: _couponController,
                                textCapitalization: TextCapitalization.characters,
                                decoration: const InputDecoration(
                                  hintText: 'Enter promo code',
                                  prefixIcon: Icon(Icons.local_offer_outlined, color: DM.blue, size: 20),
                                  isDense: true,
                                ),
                              ),
                            ),
                            const SizedBox(width: 8),
                            FilledButton(
                              key: const Key('apply-coupon-button'),
                              style: FilledButton.styleFrom(
                                minimumSize: Size.zero,
                                padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 14),
                              ),
                              onPressed: applyingCoupon ? null : () => _applyCoupon(_couponController.text),
                              child: applyingCoupon
                                  ? const SizedBox(width: 16, height: 16, child: CircularProgressIndicator(strokeWidth: 2, color: Colors.white))
                                  : const Text('Apply'),
                            ),
                          ],
                        ),
                        if (couponError != null)
                          Padding(
                            padding: const EdgeInsets.only(top: 6),
                            child: Text(couponError!, style: const TextStyle(color: DM.crit, fontSize: 12)),
                          ),
                        const SizedBox(height: 10),
                        SingleChildScrollView(
                          scrollDirection: Axis.horizontal,
                          child: Row(
                            children: [
                              _PromoChip(code: 'WELCOME50', label: 'WELCOME50 (₹50 OFF)', onSelect: _applyCoupon),
                              const SizedBox(width: 6),
                              _PromoChip(code: 'DEAL10', label: 'DEAL10 (10% OFF)', onSelect: _applyCoupon),
                              const SizedBox(width: 6),
                              _PromoChip(code: 'FREESHIP', label: 'FREESHIP (Free Delivery)', onSelect: _applyCoupon),
                            ],
                          ),
                        ),
                      ],
                    ],
                  ),
                ),
              if (quote != null)
                Panel(title: 'Note for the store (optional)', child: TextField(controller: _note, maxLength: 500, maxLines: 2,
                    decoration: const InputDecoration(hintText: 'e.g. ring the bell twice'))),
            ]),
    );
  }
}

class _Choice extends StatelessWidget {
  const _Choice({required this.icon, required this.label, required this.selected, required this.onTap});
  final IconData icon;
  final String label;
  final bool selected;
  final VoidCallback onTap;
  @override
  Widget build(BuildContext context) => Semantics(
        selected: selected,
        button: true,
        child: InkWell(
          onTap: onTap,
          borderRadius: BorderRadius.circular(16),
          child: AnimatedContainer(
            duration: const Duration(milliseconds: 220),
            padding: const EdgeInsets.symmetric(vertical: 14, horizontal: 12),
            decoration: BoxDecoration(
              gradient: selected ? DM.heroGradient : null,
              color: selected ? null : DM.canvas,
              borderRadius: BorderRadius.circular(16),
              border: Border.all(color: selected ? Colors.transparent : DM.line),
            ),
            child: Column(children: [
              Icon(icon, color: selected ? Colors.white : DM.blue, size: 28),
              const SizedBox(height: 6),
              Text(label, style: TextStyle(fontWeight: FontWeight.w800, color: selected ? Colors.white : DM.navy)),
            ]),
          ),
        ),
      );
}

class _QuoteSummary extends ConsumerWidget {
  const _QuoteSummary({required this.q, required this.membershipActive, required this.updating});
  final CheckoutQuote q;
  final bool membershipActive;
  final bool updating;

  @override
  Widget build(BuildContext context, WidgetRef ref) => AnimatedOpacity(
        opacity: updating ? 0.5 : 1,
        duration: const Duration(milliseconds: 200),
        child: Panel(
          title: 'Order summary',
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              for (final l in q.lines)
                Padding(
                  padding: const EdgeInsets.symmetric(vertical: 6),
                  child: Row(
                    crossAxisAlignment: CrossAxisAlignment.center,
                    children: [
                      ClipRRect(
                        borderRadius: BorderRadius.circular(8),
                        child: Container(
                          width: 44,
                          height: 44,
                          color: const Color(0xFFF8FAFC),
                          child: l.imageUrl != null && l.imageUrl!.isNotEmpty
                              ? Image.network(
                                  ref.watch(apiProvider).mediaUrl(l.imageUrl!),
                                  fit: BoxFit.cover,
                                  errorBuilder: (context, error, stackTrace) => const Icon(Icons.shopping_bag_outlined, size: 20, color: DM.ink3),
                                )
                              : const Icon(Icons.shopping_bag_outlined, size: 20, color: DM.ink3),
                        ),
                      ),
                      const SizedBox(width: 10),
                      Expanded(
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Text(
                              '${l.quantity} × ${l.productName ?? l.skuCode ?? 'Item'}',
                              style: const TextStyle(fontWeight: FontWeight.w700, fontSize: 13.5),
                            ),
                            if (l.status != 'available')
                              Text(stockLabel(l.status), style: const TextStyle(color: DM.crit, fontSize: 12)),
                          ],
                        ),
                      ),
                      const SizedBox(width: 8),
                      Text(money(l.lineTotal, q.currency), style: const TextStyle(fontWeight: FontWeight.w800, fontSize: 14)),
                    ],
                  ),
                ),
              const Divider(height: 20),
              AmountRow('Subtotal', money(q.subtotal, q.currency)),
              if (num.tryParse(q.discountTotal) != null && num.parse(q.discountTotal) > 0)
                AmountRow(
                  q.hasCoupon ? 'Discount (${q.couponCode})' : 'Discount',
                  '- ${money(q.discountTotal, q.currency)}',
                  color: DM.ok,
                ),
              AmountRow(q.pricesIncludeTax ? 'Tax (included)' : 'Tax', money(q.taxTotal, q.currency)),
              if (q.fulfillment == 'delivery')
                AmountRow('Delivery', q.freeDeliveryApplied ? 'Free' : money(q.deliveryFee, q.currency),
                    color: q.freeDeliveryApplied ? DM.ok : null),
              const SizedBox(height: 4),
              AmountRow('Total', money(q.grandTotal, q.currency), strong: true),
              if (q.hasCoupon)
                Padding(
                  padding: const EdgeInsets.only(top: 8),
                  child: StatusPill(
                    'Coupon applied: ${q.couponTitle ?? q.couponCode} · Saved ${money(q.discountTotal, q.currency)}',
                    tone: Tone.ok,
                    icon: Icons.local_offer_rounded,
                  ),
                ),
              if (q.freeDeliveryApplied)
                const Padding(
                  padding: EdgeInsets.only(top: 8),
                  child: StatusPill('Membership benefit: free delivery',
                      tone: Tone.ok, icon: Icons.workspace_premium_rounded),
                ),
              if (!q.freeDeliveryApplied && q.membershipNote != null)
                Padding(
                  padding: const EdgeInsets.only(top: 8),
                  child: Text(q.membershipNote!, style: const TextStyle(color: DM.amberInk, fontSize: 12)),
                ),
              if (q.issues.isNotEmpty) ...[
                const SizedBox(height: 10),
                const Text('Some items cannot be ordered right now. Update your cart to continue.',
                    style: TextStyle(color: DM.crit, fontWeight: FontWeight.w700)),
              ],
              if (q.expiresAt != null)
                Padding(
                  padding: const EdgeInsets.only(top: 8),
                  child: Text('Prices held until ${TimeOfDay.fromDateTime(q.expiresAt!).format(context)}',
                      style: const TextStyle(color: DM.ink3, fontSize: 12)),
                ),
            ],
          ),
        ),
      );
}

class _PromoChip extends StatelessWidget {
  const _PromoChip({required this.code, required this.label, required this.onSelect});
  final String code;
  final String label;
  final ValueChanged<String> onSelect;

  @override
  Widget build(BuildContext context) {
    return ActionChip(
      avatar: const Icon(Icons.local_offer_rounded, size: 14, color: DM.blue),
      label: Text(label),
      labelStyle: const TextStyle(fontSize: 11.5, fontWeight: FontWeight.w700, color: DM.navy),
      backgroundColor: const Color(0xFFF1F5F9),
      side: const BorderSide(color: Color(0xFFE2E8F0)),
      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(20)),
      onPressed: () => onSelect(code),
    );
  }
}
