import 'dart:ui';

import 'package:flutter/material.dart';
import 'package:intl/intl.dart';

import 'models.dart';
import 'theme.dart';

class BrandLogo extends StatelessWidget {
  const BrandLogo({super.key, this.height = 44, this.mark = false});
  final double height;
  final bool mark;
  @override
  // the approved DealsMart artwork (brand/dealsmart-logo.png); the mark is its shopping bag with the "D"
  Widget build(BuildContext context) => Image.asset(mark ? 'assets/brand/mark.png' : 'assets/brand/logo.png', height: height,
      fit: BoxFit.contain, filterQuality: FilterQuality.medium, semanticLabel: 'DealsMart');
}

/// Formats a server decimal string. Display only: totals are always computed by the server.
String money(String? value, [String currency = 'INR']) {
  if (value == null) return '—';
  final n = num.tryParse(value);
  if (n == null) return value;
  final symbol = currency == 'INR' ? '₹' : '$currency ';
  return '$symbol${NumberFormat('#,##,##0.00', 'en_IN').format(n)}';
}

class AvailabilityChip extends StatelessWidget {
  const AvailabilityChip(this.availability, {super.key, this.compact = false});
  final Availability availability;
  final bool compact;
  @override
  Widget build(BuildContext context) {
    final (label, fg, bg) = switch (availability) {
      Availability.available => ('In stock', DM.ok, DM.okSoft),
      Availability.outOfStock => ('Out of stock', DM.crit, DM.critSoft),
      Availability.unknown => ('Choose a store', DM.ink3, DM.line),
    };
    return Container(
      padding: EdgeInsets.symmetric(horizontal: compact ? 8 : 10, vertical: compact ? 3 : 5),
      decoration: BoxDecoration(color: bg, borderRadius: BorderRadius.circular(99)),
      child: Text(label, style: TextStyle(color: fg, fontSize: compact ? 11 : 12, fontWeight: FontWeight.w700)),
    );
  }
}

/// Designed placeholder for products without photos. The backend has no product images yet, so this is
/// clearly an illustration (category icon + "No photo yet"), never presented as a real product photo.
class ProductArt extends StatelessWidget {
  const ProductArt({super.key, required this.seed, this.categoryName, this.big = false});
  final int seed;
  final String? categoryName;
  final bool big;

  static const _palettes = [
    [Color(0xFFE8F3FC), Color(0xFFCDE7FA), DM.blue],
    [Color(0xFFFFF5E0), Color(0xFFFFE3A8), DM.amberInk],
    [Color(0xFFE6FAFD), Color(0xFFBDEFF8), Color(0xFF0E7490)],
    [Color(0xFFF1F5FF), Color(0xFFDDE6FF), Color(0xFF3446A8)],
  ];

  static IconData iconFor(String? name) {
    final n = (name ?? '').toLowerCase();
    if (RegExp('rice|atta|flour|grain|dal|pulse|staple').hasMatch(n)) return Icons.grass_rounded;
    if (RegExp('oil|ghee').hasMatch(n)) return Icons.water_drop_rounded;
    if (RegExp('drink|beverage|juice|tea|coffee').hasMatch(n)) return Icons.local_cafe_rounded;
    if (RegExp('snack|biscuit|chips').hasMatch(n)) return Icons.cookie_rounded;
    if (RegExp('dairy|milk|curd|paneer').hasMatch(n)) return Icons.egg_alt_rounded;
    if (RegExp('fruit|veg|fresh').hasMatch(n)) return Icons.eco_rounded;
    if (RegExp('clean|home|house').hasMatch(n)) return Icons.cleaning_services_rounded;
    if (RegExp('care|beauty|soap|personal').hasMatch(n)) return Icons.spa_rounded;
    if (RegExp('shoe|sneaker|footwear|sandal|boot').hasMatch(n)) return Icons.hiking_rounded;
    return Icons.shopping_bag_rounded;
  }

  @override
  Widget build(BuildContext context) {
    final p = _palettes[seed.abs() % _palettes.length];
    return Semantics(
      label: 'Illustration, no product photo available',
      child: Container(
        decoration: BoxDecoration(gradient: LinearGradient(colors: [p[0], p[1]], begin: Alignment.topLeft, end: Alignment.bottomRight)),
        child: Stack(children: [
          Positioned(right: -18, bottom: -18, child: Icon(iconFor(categoryName), size: big ? 220 : 110, color: (p[2]).withValues(alpha: 0.08))),
          Center(child: Icon(iconFor(categoryName), size: big ? 84 : 42, color: p[2])),
          Positioned(left: 10, bottom: 8, child: Text('No photo yet', style: TextStyle(fontSize: big ? 12 : 10, color: (p[2]).withValues(alpha: 0.75),
              fontWeight: FontWeight.w600))),
        ]),
      ),
    );
  }
}

class Glass extends StatelessWidget {
  const Glass({super.key, required this.child, this.padding = const EdgeInsets.all(16), this.radius = DM.radius});
  final Widget child;
  final EdgeInsets padding;
  final double radius;
  @override
  Widget build(BuildContext context) => ClipRRect(
        borderRadius: BorderRadius.circular(radius),
        child: BackdropFilter(
          filter: ImageFilter.blur(sigmaX: 14, sigmaY: 14),
          child: Container(
            padding: padding,
            decoration: BoxDecoration(color: Colors.white.withValues(alpha: 0.18), borderRadius: BorderRadius.circular(radius),
                border: Border.all(color: Colors.white.withValues(alpha: 0.35))),
            child: child,
          ),
        ),
      );
}

class Skeleton extends StatefulWidget {
  const Skeleton({super.key, this.height = 16, this.width, this.radius = 10});
  final double height;
  final double? width;
  final double radius;
  @override
  State<Skeleton> createState() => _SkeletonState();
}

class _SkeletonState extends State<Skeleton> with SingleTickerProviderStateMixin {
  late final _c = AnimationController(vsync: this, duration: const Duration(milliseconds: 1100))..repeat(reverse: true);
  @override
  void dispose() {
    _c.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => FadeTransition(
        opacity: Tween(begin: 0.45, end: 1.0).animate(_c),
        child: Container(height: widget.height, width: widget.width,
            decoration: BoxDecoration(color: DM.line, borderRadius: BorderRadius.circular(widget.radius))),
      );
}

class StateMessage extends StatelessWidget {
  const StateMessage({super.key, required this.icon, required this.title, this.message, this.action, this.onAction});
  final IconData icon;
  final String title;
  final String? message;
  final String? action;
  final VoidCallback? onAction;

  factory StateMessage.error(Object error, VoidCallback retry) =>
      StateMessage(icon: Icons.wifi_tethering_error_rounded, title: 'Could not load', message: '$error', action: 'Retry', onAction: retry);

  @override
  Widget build(BuildContext context) => Center(
        child: Padding(
          padding: const EdgeInsets.all(28),
          child: Column(mainAxisSize: MainAxisSize.min, children: [
            Container(padding: const EdgeInsets.all(18), decoration: const BoxDecoration(color: DM.blueSoft, shape: BoxShape.circle),
                child: Icon(icon, color: DM.blue, size: 30)),
            const SizedBox(height: 14),
            Text(title, textAlign: TextAlign.center, style: Theme.of(context).textTheme.titleMedium),
            if (message != null) ...[
              const SizedBox(height: 6),
              Text(message!, textAlign: TextAlign.center, style: const TextStyle(color: DM.ink3)),
            ],
            if (action != null) ...[
              const SizedBox(height: 16),
              OutlinedButton(onPressed: onAction, style: OutlinedButton.styleFrom(minimumSize: const Size(140, 44)), child: Text(action!)),
            ],
          ]),
        ),
      );
}

class SectionHeader extends StatelessWidget {
  const SectionHeader(this.title, {super.key, this.action, this.onAction, this.subtitle});
  final String title;
  final String? subtitle;
  final String? action;
  final VoidCallback? onAction;
  @override
  Widget build(BuildContext context) => Padding(
        padding: const EdgeInsets.fromLTRB(16, 22, 16, 10),
        child: Row(crossAxisAlignment: CrossAxisAlignment.end, children: [
          Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text(title, style: const TextStyle(fontFamily: 'serif', fontSize: 20, fontWeight: FontWeight.w900, color: Color(0xFF0F172A), letterSpacing: -0.3)),
            if (subtitle != null) ...[
              const SizedBox(height: 2),
              Text(subtitle!, style: const TextStyle(color: Color(0xFF64748B), fontSize: 12, fontWeight: FontWeight.w500)),
            ],
          ])),
          if (action != null)
            InkWell(
              onTap: onAction,
              borderRadius: BorderRadius.circular(8),
              child: Padding(
                padding: const EdgeInsets.symmetric(horizontal: 4, vertical: 4),
                child: Row(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    Text(action!, style: const TextStyle(color: Color(0xFF2563EB), fontSize: 13.5, fontWeight: FontWeight.w700)),
                    const SizedBox(width: 3),
                    const Icon(Icons.arrow_forward_ios_rounded, color: Color(0xFF2563EB), size: 12),
                  ],
                ),
              ),
            ),
        ]),
      );
}

/// Compact error for horizontal rails / fixed-height rows (the full StateMessage would not fit).
class InlineError extends StatelessWidget {
  const InlineError(this.error, this.retry, {super.key});
  final Object error;
  final VoidCallback retry;
  @override
  Widget build(BuildContext context) => Padding(
        padding: const EdgeInsets.symmetric(horizontal: 20),
        child: Row(children: [
          const Icon(Icons.wifi_tethering_error_rounded, color: DM.crit),
          const SizedBox(width: 10),
          Expanded(child: Text('Could not load. $error', maxLines: 3, overflow: TextOverflow.ellipsis, style: const TextStyle(color: DM.ink2))),
          TextButton(onPressed: retry, child: const Text('Retry')),
        ]),
      );
}
