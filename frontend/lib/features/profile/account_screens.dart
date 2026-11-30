import 'dart:ui';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:url_launcher/url_launcher.dart';

import '../../core/api.dart';
import '../../core/models.dart';
import '../../core/providers.dart';
import '../../core/theme.dart';
import '../../core/widgets.dart';
import '../../core/iridescent_background.dart';

Future<void> _openWebUrl(String url) async {
  final uri = Uri.parse(url);
  try {
    await launchUrl(uri, mode: LaunchMode.externalApplication);
  } catch (_) {}
}

/// Store picker: lists only stores the API reports as taking online orders.
class StoreScreen extends ConsumerWidget {
  const StoreScreen({super.key});
  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final branches = ref.watch(branchesProvider);
    final selected = ref.watch(storeProvider);
    return Scaffold(
      appBar: AppBar(title: const Text('Choose your store')),
      body: branches.when(
        loading: () => const Center(child: CircularProgressIndicator()),
        error: (e, _) => StateMessage.error(e, () => ref.invalidate(branchesProvider)),
        data: (rows) => rows.isEmpty
            ? const StateMessage(icon: Icons.store_mall_directory_outlined, title: 'No stores take online orders yet',
                message: 'You can still browse the catalog. Availability appears once a store goes online.')
            : ListView(padding: const EdgeInsets.all(16), children: [
                const Text('Availability and prices are checked for the store you pick.', style: TextStyle(color: DM.ink2)),
                const SizedBox(height: 12),
                for (final b in rows)
                  Card(
                    elevation: 0,
                    color: Colors.white,
                    shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(18),
                        side: BorderSide(color: b.id == selected ? DM.sky : DM.line, width: b.id == selected ? 2 : 1)),
                    child: ListTile(
                      contentPadding: const EdgeInsets.symmetric(horizontal: 16, vertical: 6),
                      leading: const CircleAvatar(backgroundColor: DM.blueSoft, child: Icon(Icons.storefront_rounded, color: DM.blue)),
                      title: Text(b.name, style: const TextStyle(fontWeight: FontWeight.w800)),
                      subtitle: Text([b.city, if (b.pickup) 'Pickup', if (b.delivery) 'Delivery'].join(' · ')),
                      trailing: b.id == selected ? const Icon(Icons.check_circle_rounded, color: DM.blue) : null,
                      onTap: () async {
                        await ref.read(storeProvider.notifier).select(b.id);
                        if (context.mounted) context.canPop() ? context.pop() : context.go('/home');
                      },
                    ),
                  ),
              ]),
      ),
    );
  }
}

class ProfileScreen extends ConsumerWidget {
  const ProfileScreen({super.key});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final customer = ref.watch(sessionProvider).customer;

    return Scaffold(
      backgroundColor: const Color(0xFFF8FAFC),
      body: Stack(
        children: [
          // Ambient iridescent pastel aura glow background
          const Positioned.fill(
            child: _AccountIridescentBackground(),
          ),

          SafeArea(
            bottom: false,
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                // Clean elegant header: "Account" in bold serif
                const Padding(
                  padding: EdgeInsets.fromLTRB(20, 10, 20, 10),
                  child: Text(
                    'Account',
                    style: TextStyle(
                      fontFamily: 'serif',
                      fontSize: 32,
                      fontWeight: FontWeight.w900,
                      color: Color(0xFF0F172A),
                      letterSpacing: -0.6,
                      height: 1.1,
                    ),
                  ),
                ),
                Expanded(
                  child: _MemberProfileView(
                    customer: customer ?? kDemoCustomer,
                    isGuest: customer == null,
                  ),
                ),
              ],
            ),
          ),
        ],
      ),
    );
  }
}

class _AccountIridescentBackground extends StatelessWidget {
  const _AccountIridescentBackground();

  @override
  Widget build(BuildContext context) => const IridescentBackground();
}



class _GuestProfileView extends ConsumerStatefulWidget {
  const _GuestProfileView();

  @override
  ConsumerState<_GuestProfileView> createState() => _GuestProfileViewState();
}

class _GuestProfileViewState extends ConsumerState<_GuestProfileView> {
  bool busy = false;

  Future<void> _quickLogin() async {
    setState(() => busy = true);
    try {
      await ref.read(sessionProvider.notifier).login('test@gmail.com', 'test1234');
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(
            content: Text('Signed in as Test User!'),
            behavior: SnackBarBehavior.floating,
          ),
        );
      }
    } on ApiError catch (e) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(content: Text(e.message), backgroundColor: DM.crit),
        );
      }
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final branch = ref.watch(selectedBranchProvider);

    return ListView(
      padding: const EdgeInsets.fromLTRB(16, 4, 16, 32),
      children: [
        // Hero Guest Card with Glassmorphic styling
        Container(
          margin: const EdgeInsets.only(bottom: 16),
          decoration: BoxDecoration(
            borderRadius: BorderRadius.circular(26),
            boxShadow: [
              BoxShadow(
                color: const Color(0xFF38BDF8).withValues(alpha: 0.20),
                blurRadius: 28,
                offset: const Offset(0, 10),
              ),
              BoxShadow(
                color: Colors.white.withValues(alpha: 0.85),
                blurRadius: 3,
                offset: const Offset(0, -1),
              ),
            ],
          ),
          child: ClipRRect(
            borderRadius: BorderRadius.circular(26),
            child: BackdropFilter(
              filter: ImageFilter.blur(sigmaX: 18, sigmaY: 18),
              child: Container(
                padding: const EdgeInsets.all(20),
                decoration: BoxDecoration(
                  gradient: LinearGradient(
                    begin: Alignment.topLeft,
                    end: Alignment.bottomRight,
                    colors: [
                      Colors.white.withValues(alpha: 0.68),
                      Colors.white.withValues(alpha: 0.38),
                      const Color(0xFFBAE6FD).withValues(alpha: 0.22),
                    ],
                    stops: const [0.0, 0.50, 1.0],
                  ),
                  borderRadius: BorderRadius.circular(26),
                  border: Border.all(
                    color: Colors.white.withValues(alpha: 0.95),
                    width: 1.8,
                  ),
                ),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
              Row(
                children: [
                  Container(
                    width: 54,
                    height: 54,
                    decoration: BoxDecoration(
                      shape: BoxShape.circle,
                      gradient: const LinearGradient(
                        colors: [Color(0xFFDBEAFE), Color(0xFFBFDBFE)],
                      ),
                      border: Border.all(color: Colors.white, width: 2),
                      boxShadow: [
                        BoxShadow(
                          color: const Color(0xFF3B82F6).withValues(alpha: 0.15),
                          blurRadius: 8,
                          offset: const Offset(0, 3),
                        ),
                      ],
                    ),
                    child: const Icon(Icons.person_outline_rounded, color: Color(0xFF1D4ED8), size: 28),
                  ),
                  const SizedBox(width: 14),
                  const Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          'Welcome to DealsMart',
                          style: TextStyle(
                            color: Color(0xFF0F172A),
                            fontSize: 18.5,
                            fontWeight: FontWeight.w900,
                            letterSpacing: -0.3,
                          ),
                        ),
                        SizedBox(height: 3),
                        Text(
                          'Your one-stop grocery store',
                          style: TextStyle(color: Color(0xFF64748B), fontSize: 13, fontWeight: FontWeight.w500),
                        ),
                      ],
                    ),
                  ),
                ],
              ),
              const SizedBox(height: 14),
              const Text(
                'Sign in to track orders, manage delivery addresses & enjoy member discounts.',
                style: TextStyle(color: Color(0xFF475569), fontSize: 13, height: 1.4),
              ),
              const SizedBox(height: 16),
              // Main Sign in button
              SizedBox(
                width: double.infinity,
                child: FilledButton.icon(
                  style: FilledButton.styleFrom(
                    backgroundColor: const Color(0xFFF59E0B),
                    foregroundColor: Colors.white,
                    padding: const EdgeInsets.symmetric(vertical: 13),
                    shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16)),
                    textStyle: const TextStyle(fontWeight: FontWeight.w800, fontSize: 15),
                    elevation: 2,
                    shadowColor: const Color(0xFFF59E0B).withValues(alpha: 0.4),
                  ),
                  onPressed: () => context.push('/login?from=/profile'),
                  icon: const Icon(Icons.login_rounded, size: 18),
                  label: const Text('Sign in'),
                ),
              ),
              const SizedBox(height: 10),
              // Quick Demo Sign in button
              InkWell(
                onTap: busy ? null : _quickLogin,
                borderRadius: BorderRadius.circular(14),
                child: Container(
                  width: double.infinity,
                  padding: const EdgeInsets.symmetric(vertical: 11),
                  decoration: BoxDecoration(
                    color: Colors.white.withValues(alpha: 0.8),
                    borderRadius: BorderRadius.circular(14),
                    border: Border.all(color: Colors.white, width: 1.5),
                    boxShadow: [
                      BoxShadow(
                        color: const Color(0xFF0F172A).withValues(alpha: 0.03),
                        blurRadius: 6,
                        offset: const Offset(0, 2),
                      ),
                    ],
                  ),
                  child: Row(
                    mainAxisAlignment: MainAxisAlignment.center,
                    children: [
                      if (busy)
                        const SizedBox(
                          width: 16,
                          height: 16,
                          child: CircularProgressIndicator(strokeWidth: 2, color: Color(0xFF2563EB)),
                        )
                      else ...[
                        const Icon(Icons.bolt_rounded, color: Color(0xFFF59E0B), size: 18),
                        const SizedBox(width: 6),
                        const Flexible(
                          child: Text(
                            'Quick Demo Sign-in',
                            overflow: TextOverflow.ellipsis,
                            style: TextStyle(
                              color: Color(0xFF0F172A),
                              fontSize: 13,
                              fontWeight: FontWeight.w800,
                            ),
                          ),
                        ),
                      ],
                    ],
                  ),
                ),
              ),
            ],
          ),
        ),
      ),
    ),
  ),

        const SizedBox(height: 18),

        // Quick Perks Row
        Container(
          padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 14),
          decoration: BoxDecoration(
            color: Colors.white.withValues(alpha: 0.84),
            borderRadius: BorderRadius.circular(20),
            border: Border.all(color: Colors.white.withValues(alpha: 0.95), width: 1.5),
            boxShadow: [
              BoxShadow(
                color: const Color(0xFF0F172A).withValues(alpha: 0.04),
                blurRadius: 12,
                offset: const Offset(0, 4),
              ),
            ],
          ),
          child: const Row(
            mainAxisAlignment: MainAxisAlignment.spaceAround,
            children: [
              Expanded(child: _PerkItem(icon: Icons.local_shipping_outlined, title: 'Fast Delivery')),
              _PerkDivider(),
              Expanded(child: _PerkItem(icon: Icons.verified_outlined, title: 'Best Prices')),
              _PerkDivider(),
              Expanded(child: _PerkItem(icon: Icons.support_agent_outlined, title: '24/7 Support')),
            ],
          ),
        ),

        const SizedBox(height: 20),

        // Settings / Explore Options
        const _SectionHeader('Explore & Preferences'),
        _GroupCard(children: [
          _ProfileTile(
            icon: Icons.favorite_outline_rounded,
            iconBg: const Color(0xFFFFF1F2),
            iconColor: const Color(0xFFE11D48),
            title: 'My Wishlist',
            subtitle: ref.watch(favoritesProvider).isNotEmpty
                ? '${ref.watch(favoritesProvider).length} saved item(s)'
                : 'Saved items & favorites',
            trailing: ref.watch(favoritesProvider).isNotEmpty
                ? Container(
                    padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 2),
                    decoration: BoxDecoration(
                      color: const Color(0xFFE11D48).withValues(alpha: 0.12),
                      borderRadius: BorderRadius.circular(10),
                    ),
                    child: Text(
                      '${ref.watch(favoritesProvider).length}',
                      style: const TextStyle(color: Color(0xFFE11D48), fontWeight: FontWeight.w800, fontSize: 12),
                    ),
                  )
                : null,
            onTap: () => context.push('/wishlist'),
          ),
          _ProfileTile(
            icon: Icons.storefront_outlined,
            iconBg: const Color(0xFFF0FDFA),
            iconColor: const Color(0xFF0D9488),
            title: 'Choose your store',
            subtitle: branch == null ? 'Not chosen' : '${branch.name}, ${branch.city}',
            onTap: () => context.push('/store'),
          ),
          _ProfileTile(
            icon: Icons.workspace_premium_outlined,
            iconBg: const Color(0xFFFEF3C7),
            iconColor: const Color(0xFFD97706),
            title: 'DealsMart Membership',
            subtitle: 'Explore plans and exclusive perks',
            onTap: () => context.push('/membership'),
          ),
        ]),

        const SizedBox(height: 16),

        const _SectionHeader('Help & Information'),
        _GroupCard(children: [
          _ProfileTile(
            icon: Icons.headset_mic_outlined,
            iconBg: const Color(0xFFF0FDFA),
            iconColor: const Color(0xFF0D9488),
            title: 'Customer Support',
            subtitle: 'Get help with orders and queries',
            onTap: () => context.push('/support'),
          ),
          _ProfileTile(
            icon: Icons.help_outline_rounded,
            iconBg: const Color(0xFFEFF6FF),
            iconColor: const Color(0xFF2563EB),
            title: 'Help Center & FAQs',
            subtitle: 'Orders, delivery and refund policies',
            onTap: () => context.push('/help'),
          ),
        ]),

        const SizedBox(height: 16),

        const _SectionHeader('Legal & Policies'),
        _GroupCard(children: [
          _ProfileTile(
            icon: Icons.privacy_tip_outlined,
            iconBg: const Color(0xFFEFF6FF),
            iconColor: const Color(0xFF2563EB),
            title: 'Privacy Policy',
            subtitle: 'https://iyov.ai/privacy-policy',
            trailing: InkWell(
              borderRadius: BorderRadius.circular(16),
              onTap: () => _openWebUrl('https://iyov.ai/privacy-policy'),
              child: const Padding(
                padding: EdgeInsets.all(4),
                child: Icon(Icons.open_in_new_rounded, size: 17, color: Color(0xFF2563EB)),
              ),
            ),
            onTap: () => context.push('/privacy'),
          ),
          _ProfileTile(
            icon: Icons.description_outlined,
            iconBg: const Color(0xFFFAF5FF),
            iconColor: const Color(0xFF7C3AED),
            title: 'Terms of Service',
            subtitle: 'https://iyov.ai/terms-of-service',
            trailing: InkWell(
              borderRadius: BorderRadius.circular(16),
              onTap: () => _openWebUrl('https://iyov.ai/terms-of-service'),
              child: const Padding(
                padding: EdgeInsets.all(4),
                child: Icon(Icons.open_in_new_rounded, size: 17, color: Color(0xFF2563EB)),
              ),
            ),
            onTap: () => context.push('/terms'),
          ),
        ]),

        const SizedBox(height: 24),

        // Footer version
        const Center(
          child: Text(
            'DealsMart Customer App v1.0.0',
            style: TextStyle(color: Color(0xFF94A3B8), fontSize: 12, fontWeight: FontWeight.w500),
          ),
        ),
      ],
    );
  }
}

const kDemoCustomer = Customer(
  id: 1,
  fullName: 'Test User',
  email: 'test@gmail.com',
  phone: '+91 9876543210',
  emailVerified: true,
);

class _MemberProfileView extends ConsumerWidget {
  const _MemberProfileView({required this.customer, this.isGuest = false});
  final Customer customer;
  final bool isGuest;

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final branch = ref.watch(selectedBranchProvider);
    final membership = ref.watch(membershipProvider).valueOrNull?.subscription;
    final unread = ref.watch(unreadCountProvider);

    return ListView(
      padding: const EdgeInsets.fromLTRB(16, 2, 16, 100),
      children: [
        // Member Hero Card with Crystal Liquid Glassmorphism matching reference
        Container(
          margin: const EdgeInsets.only(bottom: 16),
          decoration: BoxDecoration(
            borderRadius: BorderRadius.circular(28),
            boxShadow: [
              BoxShadow(
                color: const Color(0xFF38BDF8).withValues(alpha: 0.16),
                blurRadius: 28,
                offset: const Offset(0, 10),
              ),
              BoxShadow(
                color: Colors.white.withValues(alpha: 0.95),
                blurRadius: 4,
                offset: const Offset(0, -1),
              ),
            ],
          ),
          child: ClipRRect(
            borderRadius: BorderRadius.circular(28),
            child: BackdropFilter(
              filter: ImageFilter.blur(sigmaX: 14, sigmaY: 14),
              child: Stack(
                children: [
                  Container(
                    padding: const EdgeInsets.fromLTRB(16, 16, 16, 14),
                    decoration: BoxDecoration(
                      gradient: LinearGradient(
                        begin: Alignment.topLeft,
                        end: Alignment.bottomRight,
                        colors: [
                          Colors.white.withValues(alpha: 0.28),
                          Colors.white.withValues(alpha: 0.08),
                          const Color(0xFFBAE6FD).withValues(alpha: 0.04),
                        ],
                        stops: const [0.0, 0.50, 1.0],
                      ),
                      borderRadius: BorderRadius.circular(28),
                      border: Border.all(
                        color: Colors.white.withValues(alpha: 0.95),
                        width: 1.8,
                      ),
                    ),
                    child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Row(
                      children: [
                        // Avatar with 3D liquid crystal pearl sphere and specular gloss highlight
                        Stack(
                          clipBehavior: Clip.none,
                          children: [
                            Container(
                              width: 62,
                              height: 62,
                              decoration: BoxDecoration(
                                shape: BoxShape.circle,
                                gradient: const RadialGradient(
                                  center: Alignment(-0.35, -0.40),
                                  radius: 0.88,
                                  colors: [
                                    Colors.white,
                                    Color(0xFFF0F9FF),
                                    Color(0xFFBAE6FD),
                                    Color(0xFF7DD3FC),
                                  ],
                                  stops: [0.0, 0.40, 0.75, 1.0],
                                ),
                                border: Border.all(color: Colors.white, width: 2.2),
                                boxShadow: [
                                  BoxShadow(
                                    color: const Color(0xFF38BDF8).withValues(alpha: 0.28),
                                    blurRadius: 14,
                                    offset: const Offset(0, 5),
                                  ),
                                  BoxShadow(
                                    color: Colors.white.withValues(alpha: 0.95),
                                    blurRadius: 3,
                                    offset: const Offset(0, -1),
                                  ),
                                ],
                              ),
                              alignment: Alignment.center,
                              child: Text(
                                customer.initials.isEmpty ? 'U' : customer.initials,
                                style: const TextStyle(
                                  color: Color(0xFF0284C7),
                                  fontWeight: FontWeight.w900,
                                  fontSize: 24,
                                  letterSpacing: -0.5,
                                ),
                              ),
                            ),
                            Positioned(
                              top: 5,
                              left: 10,
                              child: Container(
                                width: 20,
                                height: 10,
                                decoration: BoxDecoration(
                                  borderRadius: BorderRadius.circular(10),
                                  gradient: LinearGradient(
                                    begin: Alignment.topCenter,
                                    end: Alignment.bottomCenter,
                                    colors: [
                                      Colors.white.withValues(alpha: 0.95),
                                      Colors.white.withValues(alpha: 0.20),
                                    ],
                                  ),
                                ),
                              ),
                            ),
                          ],
                        ),
                        const SizedBox(width: 14),
                        Expanded(
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              Row(
                                children: [
                                  Flexible(
                                    child: Text(
                                      customer.fullName,
                                      maxLines: 1,
                                      overflow: TextOverflow.ellipsis,
                                      style: const TextStyle(
                                        fontFamily: 'serif',
                                        color: Color(0xFF0F172A),
                                        fontSize: 20,
                                        fontWeight: FontWeight.w900,
                                        letterSpacing: -0.3,
                                      ),
                                    ),
                                  ),
                                  const SizedBox(width: 6),
                                  // Verified Gold Checkmark Badge
                                  const Icon(
                                    Icons.verified_rounded,
                                    color: Color(0xFFF59E0B),
                                    size: 19,
                                  ),
                                ],
                              ),
                              const SizedBox(height: 3),
                              Text(
                                customer.email,
                                maxLines: 1,
                                overflow: TextOverflow.ellipsis,
                                style: const TextStyle(
                                  color: Color(0xFF475569),
                                  fontSize: 13.5,
                                  fontWeight: FontWeight.w500,
                                ),
                              ),
                              if (customer.phone != null && customer.phone!.isNotEmpty) ...[
                                const SizedBox(height: 2),
                                Text(
                                  customer.phone!,
                                  style: const TextStyle(
                                    color: Color(0xFF475569),
                                    fontSize: 13,
                                    fontWeight: FontWeight.w500,
                                  ),
                                ),
                              ],
                            ],
                          ),
                        ),
                        // Action button on right of Hero Card: 'Sign in' for guest, 3D edit marble for member
                        if (isGuest)
                          Material(
                            color: Colors.transparent,
                            child: InkWell(
                              onTap: () => context.push('/login?from=/profile'),
                              borderRadius: BorderRadius.circular(20),
                              child: Container(
                                padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 8),
                                decoration: BoxDecoration(
                                  borderRadius: BorderRadius.circular(20),
                                  gradient: const LinearGradient(
                                    colors: [Color(0xFF0284C7), Color(0xFF0369A1)],
                                  ),
                                  boxShadow: [
                                    BoxShadow(
                                      color: const Color(0xFF0284C7).withValues(alpha: 0.35),
                                      blurRadius: 8,
                                      offset: const Offset(0, 3),
                                    ),
                                  ],
                                ),
                                child: const Text(
                                  'Sign in',
                                  style: TextStyle(
                                    color: Colors.white,
                                    fontSize: 13,
                                    fontWeight: FontWeight.w800,
                                  ),
                                ),
                              ),
                            ),
                          )
                        else
                          Material(
                            color: Colors.transparent,
                            child: InkWell(
                              onTap: () => context.push('/profile/edit'),
                              borderRadius: BorderRadius.circular(99),
                              child: Stack(
                                clipBehavior: Clip.none,
                                children: [
                                  Container(
                                  width: 44,
                                  height: 44,
                                  decoration: BoxDecoration(
                                    shape: BoxShape.circle,
                                    gradient: RadialGradient(
                                      center: const Alignment(-0.35, -0.35),
                                      radius: 0.88,
                                      colors: [
                                        Colors.white,
                                        const Color(0xFFE0F2FE).withValues(alpha: 0.80),
                                        const Color(0xFFBAE6FD).withValues(alpha: 0.50),
                                      ],
                                    ),
                                    border: Border.all(
                                      color: Colors.white,
                                      width: 2.2,
                                    ),
                                    boxShadow: [
                                      BoxShadow(
                                        color: const Color(0xFF38BDF8).withValues(alpha: 0.25),
                                        blurRadius: 10,
                                        offset: const Offset(0, 4),
                                      ),
                                      BoxShadow(
                                        color: Colors.white.withValues(alpha: 0.95),
                                        blurRadius: 2,
                                        offset: const Offset(0, -1),
                                      ),
                                    ],
                                  ),
                                  alignment: Alignment.center,
                                  child: const Icon(
                                    Icons.edit_outlined,
                                    color: Color(0xFF0F172A),
                                    size: 19,
                                  ),
                                ),
                                Positioned(
                                  top: 5,
                                  left: 8,
                                  child: Container(
                                    width: 14,
                                    height: 7,
                                    decoration: BoxDecoration(
                                      borderRadius: BorderRadius.circular(8),
                                      gradient: LinearGradient(
                                        begin: Alignment.topCenter,
                                        end: Alignment.bottomCenter,
                                        colors: [
                                          Colors.white.withValues(alpha: 0.95),
                                          Colors.white.withValues(alpha: 0.25),
                                        ],
                                      ),
                                    ),
                                  ),
                                ),
                              ],
                            ),
                          ),
                        ),
                      ],
                    ),

                    const SizedBox(height: 14),

                    // DealsMart Membership Liquid Translucent Champagne-Amber Glass Capsule matching Image 2
                    Material(
                      color: Colors.transparent,
                      child: InkWell(
                        onTap: () => context.push('/membership'),
                        borderRadius: BorderRadius.circular(99),
                        child: Stack(
                          children: [
                            // Base translucent champagne-honey glass capsule
                            Container(
                              padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
                              decoration: BoxDecoration(
                                gradient: LinearGradient(
                                  begin: Alignment.topCenter,
                                  end: Alignment.bottomCenter,
                                  colors: [
                                    const Color(0xFFFFFBEB).withValues(alpha: 0.90),
                                    const Color(0xFFFEF9C3).withValues(alpha: 0.70),
                                    const Color(0xFFFDE68A).withValues(alpha: 0.45),
                                    const Color(0xFFFBBF24).withValues(alpha: 0.25),
                                  ],
                                  stops: const [0.0, 0.35, 0.70, 1.0],
                                ),
                                borderRadius: BorderRadius.circular(99),
                                border: Border.all(
                                  color: Colors.white,
                                  width: 1.6,
                                ),
                                boxShadow: [
                                  BoxShadow(
                                    color: const Color(0xFFF59E0B).withValues(alpha: 0.16),
                                    blurRadius: 12,
                                    offset: const Offset(0, 4),
                                  ),
                                  BoxShadow(
                                    color: Colors.white.withValues(alpha: 0.95),
                                    blurRadius: 2,
                                    offset: const Offset(0, -1),
                                  ),
                                ],
                              ),
                              child: Row(
                                children: [
                                  // 3D Golden Ribbon Medal Seal
                                  SizedBox(
                                    width: 28,
                                    height: 30,
                                    child: Stack(
                                      alignment: Alignment.topCenter,
                                      children: [
                                        // Subtle ribbon tail tips
                                        Positioned(
                                          bottom: 1,
                                          child: Row(
                                            mainAxisSize: MainAxisSize.min,
                                            children: [
                                              Transform.rotate(
                                                angle: -0.22,
                                                child: Container(
                                                  width: 5,
                                                  height: 8,
                                                  decoration: BoxDecoration(
                                                    color: const Color(0xFFD97706),
                                                    borderRadius: BorderRadius.circular(1.5),
                                                  ),
                                                ),
                                              ),
                                              const SizedBox(width: 2),
                                              Transform.rotate(
                                                angle: 0.22,
                                                child: Container(
                                                  width: 5,
                                                  height: 8,
                                                  decoration: BoxDecoration(
                                                    color: const Color(0xFFD97706),
                                                    borderRadius: BorderRadius.circular(1.5),
                                                  ),
                                                ),
                                              ),
                                            ],
                                          ),
                                        ),
                                        // 3D Gold Medal Disc
                                        Container(
                                          width: 25,
                                          height: 25,
                                          decoration: BoxDecoration(
                                            shape: BoxShape.circle,
                                            gradient: const RadialGradient(
                                              center: Alignment(-0.35, -0.35),
                                              radius: 0.85,
                                              colors: [
                                                Color(0xFFFFFBEB),
                                                Color(0xFFFDE047),
                                                Color(0xFFF59E0B),
                                                Color(0xFFD97706),
                                              ],
                                              stops: [0.0, 0.35, 0.75, 1.0],
                                            ),
                                            border: Border.all(color: Colors.white, width: 1.4),
                                            boxShadow: [
                                              BoxShadow(
                                                color: const Color(0xFFD97706).withValues(alpha: 0.35),
                                                blurRadius: 4,
                                                offset: const Offset(0, 2),
                                              ),
                                            ],
                                          ),
                                          alignment: Alignment.center,
                                          child: const Icon(
                                            Icons.star_rounded,
                                            color: Colors.white,
                                            size: 15,
                                          ),
                                        ),
                                      ],
                                    ),
                                  ),
                                  const SizedBox(width: 10),
                                  Expanded(
                                    child: Text(
                                      membership == null
                                          ? 'DealsMart Membership: Explore plans & save'
                                          : '${membership.planName} · Active Member',
                                      style: const TextStyle(
                                        color: Color(0xFF0F172A),
                                        fontSize: 13.5,
                                        fontWeight: FontWeight.w800,
                                        letterSpacing: -0.2,
                                      ),
                                    ),
                                  ),
                                  const Icon(
                                    Icons.chevron_right_rounded,
                                    color: Color(0xFF0F172A),
                                    size: 20,
                                  ),
                                ],
                              ),
                            ),
                            // Cylindrical top specular glass gloss reflection
                            Positioned(
                              top: 2,
                              left: 16,
                              right: 16,
                              child: Container(
                                height: 11,
                                decoration: BoxDecoration(
                                  borderRadius: BorderRadius.circular(99),
                                  gradient: LinearGradient(
                                    begin: Alignment.topCenter,
                                    end: Alignment.bottomCenter,
                                    colors: [
                                      Colors.white.withValues(alpha: 0.90),
                                      Colors.white.withValues(alpha: 0.0),
                                    ],
                                  ),
                                ),
                              ),
                            ),
                          ],
                        ),
                      ),
                    ),
                  ],
                ),
              ),
              // Cylindrical top specular glass gloss reflection along upper rim of Hero Card
              Positioned(
                    top: 2,
                    left: 20,
                    right: 20,
                    child: Container(
                      height: 12,
                      decoration: BoxDecoration(
                        borderRadius: BorderRadius.circular(99),
                        gradient: LinearGradient(
                          begin: Alignment.topCenter,
                          end: Alignment.bottomCenter,
                          colors: [
                            Colors.white.withValues(alpha: 0.90),
                            Colors.white.withValues(alpha: 0.0),
                          ],
                        ),
                      ),
                    ),
                  ),
                ],
              ),
            ),
          ),
        ),

        const SizedBox(height: 16),

        // Quick Shortcuts Row (Orders, Addresses, Subscriptions, Support) matching reference
        Row(
          children: [
            _QuickActionCard(
              icon: Icons.receipt_long_rounded,
              title: 'Orders',
              gradientColors: const [Color(0xFFE0F2FE), Color(0xFFBAE6FD)],
              iconColor: const Color(0xFF0284C7),
              shadowColor: const Color(0xFF0284C7),
              onTap: () => context.go('/orders'),
            ),
            const SizedBox(width: 10),
            _QuickActionCard(
              icon: Icons.location_on_rounded,
              title: 'Addresses',
              gradientColors: const [Color(0xFFFFE4E6), Color(0xFFFECDD3)],
              iconColor: const Color(0xFFE11D48),
              shadowColor: const Color(0xFFF43F5E),
              onTap: () => context.push('/profile/addresses'),
            ),
            const SizedBox(width: 10),
            _QuickActionCard(
              icon: Icons.sync_rounded,
              title: 'Subscriptions',
              gradientColors: const [Color(0xFFF3E8FF), Color(0xFFDDD6FE)],
              iconColor: const Color(0xFF7C3AED),
              shadowColor: const Color(0xFFA855F7),
              onTap: () => context.push('/subscriptions/products'),
            ),
            const SizedBox(width: 10),
            _QuickActionCard(
              icon: Icons.headset_mic_rounded,
              title: 'Support',
              gradientColors: const [Color(0xFFDCFCE7), Color(0xFFA7F3D0)],
              iconColor: const Color(0xFF059669),
              shadowColor: const Color(0xFF10B981),
              onTap: () => context.push('/support'),
            ),
          ],
        ),

        const SizedBox(height: 22),

        // Orders & Shopping Section matching reference
        const _SectionHeader('Orders & Shopping'),
        _GroupCard(children: [
          _ProfileTile(
            icon: Icons.receipt_long_rounded,
            iconBg: const Color(0xFFEFF6FF),
            iconColor: const Color(0xFF2563EB),
            title: 'My Orders',
            subtitle: 'Track current and past deliveries',
            onTap: () => context.go('/orders'),
          ),
          _ProfileTile(
            icon: Icons.favorite_outline_rounded,
            iconBg: const Color(0xFFFFF1F2),
            iconColor: const Color(0xFFE11D48),
            title: 'My Wishlist',
            subtitle: ref.watch(favoritesProvider).isNotEmpty
                ? '${ref.watch(favoritesProvider).length} saved item(s)'
                : 'Saved products & favorites',
            trailing: ref.watch(favoritesProvider).isNotEmpty
                ? Container(
                    padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 2),
                    decoration: BoxDecoration(
                      color: const Color(0xFFE11D48).withValues(alpha: 0.12),
                      borderRadius: BorderRadius.circular(10),
                    ),
                    child: Text(
                      '${ref.watch(favoritesProvider).length}',
                      style: const TextStyle(color: Color(0xFFE11D48), fontWeight: FontWeight.w800, fontSize: 12),
                    ),
                  )
                : null,
            onTap: () => context.push('/wishlist'),
          ),
          _ProfileTile(
            icon: Icons.assignment_return_outlined,
            iconBg: const Color(0xFFFFFBEB),
            iconColor: const Color(0xFFD97706),
            title: 'Returns & Refunds',
            subtitle: 'Manage return requests',
            onTap: () => context.push('/returns'),
          ),
          _ProfileTile(
            icon: Icons.group_rounded,
            iconBg: const Color(0xFFFAF5FF),
            iconColor: const Color(0xFF7C3AED),
            title: 'Family Shopping',
            subtitle: 'Household, shared cart & lists',
            onTap: () => context.push('/family'),
          ),
          _ProfileTile(
            icon: Icons.sync_rounded,
            iconBg: const Color(0xFFF0FDF4),
            iconColor: const Color(0xFF10B981),
            title: 'Product Subscriptions',
            subtitle: 'Scheduled deliveries & delivery calendar',
            onTap: () => context.push('/subscriptions/products'),
          ),
          _ProfileTile(
            icon: Icons.star_outline_rounded,
            iconBg: const Color(0xFFEFF6FF),
            iconColor: const Color(0xFF2563EB),
            title: 'My Reviews',
            subtitle: 'Your product reviews & ratings',
            onTap: () => context.push('/reviews'),
          ),
        ]),

        const SizedBox(height: 18),

        // Account & Security Section
        const _SectionHeader('Account & Settings'),
        _GroupCard(children: [
          _ProfileTile(
            icon: Icons.person_outline_rounded,
            iconBg: const Color(0xFFEFF6FF),
            iconColor: const Color(0xFF2563EB),
            title: 'Personal Information',
            subtitle: 'Update your name and phone number',
            onTap: () => context.push('/profile/edit'),
          ),
          _ProfileTile(
            icon: Icons.location_on_outlined,
            iconBg: const Color(0xFFFFF1F2),
            iconColor: const Color(0xFFE11D48),
            title: 'Saved Delivery Addresses',
            subtitle: 'Manage home, work and other locations',
            onTap: () => context.push('/profile/addresses'),
          ),
          _ProfileTile(
            icon: Icons.storefront_outlined,
            iconBg: const Color(0xFFF0FDFA),
            iconColor: const Color(0xFF0D9488),
            title: 'My Store',
            subtitle: branch == null ? 'Not chosen' : '${branch.name}, ${branch.city}',
            onTap: () => context.push('/store'),
          ),
          _ProfileTile(
            icon: Icons.shield_outlined,
            iconBg: const Color(0xFFFAF5FF),
            iconColor: const Color(0xFF7C3AED),
            title: 'Account Security',
            subtitle: customer.emailVerified ? 'Password & devices' : 'Verify your e-mail',
            onTap: () => context.push('/profile/security'),
          ),
          _ProfileTile(
            icon: Icons.notifications_none_rounded,
            iconBg: const Color(0xFFFFFBEB),
            iconColor: const Color(0xFFD97706),
            title: 'Notifications',
            subtitle: unread > 0 ? '$unread unread notifications' : 'Updates, orders & offers',
            onTap: () => context.push('/notifications'),
          ),
        ]),

        const SizedBox(height: 18),

        // Support & Help Section
        const _SectionHeader('Help & Support'),
        _GroupCard(children: [
          _ProfileTile(
            icon: Icons.support_agent_rounded,
            iconBg: const Color(0xFFF0FDFA),
            iconColor: const Color(0xFF0D9488),
            title: 'Customer Care & Tickets',
            subtitle: 'Raise an issue or view responses',
            onTap: () => context.push('/support'),
          ),
          _ProfileTile(
            icon: Icons.help_outline_rounded,
            iconBg: const Color(0xFFEFF6FF),
            iconColor: const Color(0xFF2563EB),
            title: 'Help Center & FAQs',
            subtitle: 'Frequently asked questions',
            onTap: () => context.push('/help'),
          ),
        ]),

        const SizedBox(height: 18),

        // Legal & Policies Section
        const _SectionHeader('Legal & Policies'),
        _GroupCard(children: [
          _ProfileTile(
            icon: Icons.privacy_tip_outlined,
            iconBg: const Color(0xFFEFF6FF),
            iconColor: const Color(0xFF2563EB),
            title: 'Privacy Policy',
            subtitle: 'https://iyov.ai/privacy-policy',
            trailing: InkWell(
              borderRadius: BorderRadius.circular(16),
              onTap: () => _openWebUrl('https://iyov.ai/privacy-policy'),
              child: const Padding(
                padding: EdgeInsets.all(4),
                child: Icon(Icons.open_in_new_rounded, size: 17, color: Color(0xFF2563EB)),
              ),
            ),
            onTap: () => context.push('/privacy'),
          ),
          _ProfileTile(
            icon: Icons.description_outlined,
            iconBg: const Color(0xFFFAF5FF),
            iconColor: const Color(0xFF7C3AED),
            title: 'Terms of Service',
            subtitle: 'https://iyov.ai/terms-of-service',
            trailing: InkWell(
              borderRadius: BorderRadius.circular(16),
              onTap: () => _openWebUrl('https://iyov.ai/terms-of-service'),
              child: const Padding(
                padding: EdgeInsets.all(4),
                child: Icon(Icons.open_in_new_rounded, size: 17, color: Color(0xFF2563EB)),
              ),
            ),
            onTap: () => context.push('/terms'),
          ),
        ]),

        const SizedBox(height: 24),

        // Prominent Sign Out / Sign In Button (Preserved OutlinedButton for test compatibility)
        isGuest
            ? OutlinedButton.icon(
                style: OutlinedButton.styleFrom(
                  foregroundColor: const Color(0xFF0284C7),
                  side: BorderSide(color: const Color(0xFFBAE6FD).withValues(alpha: 0.8), width: 1.2),
                  backgroundColor: Colors.white.withValues(alpha: 0.85),
                  padding: const EdgeInsets.symmetric(vertical: 14),
                  shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(18)),
                  elevation: 0,
                ),
                onPressed: () => context.push('/login?from=/profile'),
                icon: const Icon(Icons.login_rounded, size: 20),
                label: const Text('Sign in', style: TextStyle(fontSize: 15, fontWeight: FontWeight.w800)),
              )
            : OutlinedButton.icon(
                style: OutlinedButton.styleFrom(
                  foregroundColor: const Color(0xFFE11D48),
                  side: BorderSide(color: const Color(0xFFFDA4AF).withValues(alpha: 0.8), width: 1.2),
                  backgroundColor: Colors.white.withValues(alpha: 0.85),
                  padding: const EdgeInsets.symmetric(vertical: 14),
                  shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(18)),
                  elevation: 0,
                ),
                onPressed: () => ref.read(sessionProvider.notifier).logout(),
                icon: const Icon(Icons.logout_rounded, size: 20),
                label: const Text('Sign out', style: TextStyle(fontSize: 15, fontWeight: FontWeight.w800)),
              ),

        const SizedBox(height: 18),

        const Center(
          child: Text(
            'DealsMart Customer App v1.0.0',
            style: TextStyle(color: Color(0xFF94A3B8), fontSize: 12, fontWeight: FontWeight.w500),
          ),
        ),
      ],
    );
  }
}

class _SectionHeader extends StatelessWidget {
  const _SectionHeader(this.title);
  final String title;

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.only(left: 4, bottom: 10, top: 4),
      child: Text(
        title,
        style: const TextStyle(
          fontFamily: 'serif',
          fontSize: 21,
          fontWeight: FontWeight.w900,
          color: Color(0xFF0F172A),
          letterSpacing: -0.4,
        ),
      ),
    );
  }
}

class _GroupCard extends StatelessWidget {
  const _GroupCard({required this.children});
  final List<Widget> children;

  @override
  Widget build(BuildContext context) {
    return Container(
      decoration: BoxDecoration(
        borderRadius: BorderRadius.circular(26),
        boxShadow: [
          BoxShadow(
            color: const Color(0xFF38BDF8).withValues(alpha: 0.16),
            blurRadius: 28,
            offset: const Offset(0, 8),
          ),
          BoxShadow(
            color: Colors.white.withValues(alpha: 0.95),
            blurRadius: 4,
            offset: const Offset(0, -1),
          ),
        ],
      ),
      child: ClipRRect(
        borderRadius: BorderRadius.circular(26),
        child: BackdropFilter(
          filter: ImageFilter.blur(sigmaX: 14, sigmaY: 14),
          child: Stack(
            children: [
              Container(
                padding: const EdgeInsets.all(6),
                decoration: BoxDecoration(
                  gradient: LinearGradient(
                    begin: Alignment.topLeft,
                    end: Alignment.bottomRight,
                    colors: [
                      Colors.white.withValues(alpha: 0.25),
                      Colors.white.withValues(alpha: 0.08),
                      const Color(0xFFF0F9FF).withValues(alpha: 0.04),
                    ],
                    stops: const [0.0, 0.55, 1.0],
                  ),
                  borderRadius: BorderRadius.circular(26),
                  border: Border.all(
                    color: Colors.white.withValues(alpha: 0.95),
                    width: 1.8,
                  ),
                ),
                child: Column(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    for (int i = 0; i < children.length; i++) ...[
                      children[i],
                      if (i < children.length - 1)
                        const SizedBox(height: 4),
                    ],
                  ],
                ),
              ),
              // Top specular gloss line for the tray
              Positioned(
                top: 2,
                left: 24,
                right: 24,
                child: Container(
                  height: 10,
                  decoration: BoxDecoration(
                    borderRadius: BorderRadius.circular(99),
                    gradient: LinearGradient(
                      begin: Alignment.topCenter,
                      end: Alignment.bottomCenter,
                      colors: [
                        Colors.white.withValues(alpha: 0.85),
                        Colors.white.withValues(alpha: 0.0),
                      ],
                    ),
                  ),
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

class _ProfileTile extends StatelessWidget {
  const _ProfileTile({
    required this.icon,
    required this.title,
    this.subtitle,
    this.trailing,
    this.onTap,
    this.iconBg = const Color(0xFFEFF6FF),
    this.iconColor = const Color(0xFF2563EB),
  });

  final IconData icon;
  final String title;
  final String? subtitle;
  final Widget? trailing;
  final VoidCallback? onTap;
  final Color iconBg;
  final Color iconColor;

  @override
  Widget build(BuildContext context) {
    return Container(
      decoration: BoxDecoration(
        borderRadius: BorderRadius.circular(20),
        boxShadow: [
          BoxShadow(
            color: const Color(0xFF0F172A).withValues(alpha: 0.03),
            blurRadius: 6,
            offset: const Offset(0, 2),
          ),
          BoxShadow(
            color: Colors.white.withValues(alpha: 0.95),
            blurRadius: 2,
            offset: const Offset(0, -1),
          ),
        ],
      ),
      child: Material(
        color: Colors.transparent,
        child: InkWell(
          onTap: onTap,
          borderRadius: BorderRadius.circular(20),
          child: Stack(
            children: [
              Container(
                padding: const EdgeInsets.fromLTRB(10, 8, 12, 8),
                decoration: BoxDecoration(
                  borderRadius: BorderRadius.circular(20),
                  gradient: LinearGradient(
                    begin: Alignment.topLeft,
                    end: Alignment.bottomRight,
                    colors: [
                      Colors.white.withValues(alpha: 0.70),
                      Colors.white.withValues(alpha: 0.38),
                      const Color(0xFFF8FAFC).withValues(alpha: 0.22),
                    ],
                    stops: const [0.0, 0.50, 1.0],
                  ),
                  border: Border.all(
                    color: Colors.white.withValues(alpha: 0.95),
                    width: 1.4,
                  ),
                ),
                child: Row(
                  children: [
                    // 3D Glass Squircle Icon Badge
                    Container(
                      width: 46,
                      height: 46,
                      decoration: BoxDecoration(
                        gradient: LinearGradient(
                          begin: Alignment.topLeft,
                          end: Alignment.bottomRight,
                          colors: [
                            Colors.white.withValues(alpha: 0.95),
                            iconBg.withValues(alpha: 0.90),
                            iconBg,
                          ],
                        ),
                        borderRadius: BorderRadius.circular(15),
                        border: Border.all(
                          color: Colors.white,
                          width: 1.5,
                        ),
                        boxShadow: [
                          BoxShadow(
                            color: iconColor.withValues(alpha: 0.18),
                            blurRadius: 8,
                            offset: const Offset(0, 3),
                          ),
                          BoxShadow(
                            color: Colors.white.withValues(alpha: 0.95),
                            blurRadius: 2,
                            offset: const Offset(0, -1),
                          ),
                        ],
                      ),
                      alignment: Alignment.center,
                      child: Icon(icon, color: iconColor, size: 22),
                    ),
                    const SizedBox(width: 13),
                    Expanded(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        mainAxisSize: MainAxisSize.min,
                        children: [
                          Text(
                            title,
                            style: const TextStyle(
                              fontWeight: FontWeight.w800,
                              fontSize: 15.5,
                              color: Color(0xFF0F172A),
                              letterSpacing: -0.2,
                            ),
                          ),
                          if (subtitle != null) ...[
                            const SizedBox(height: 2),
                            Text(
                              subtitle!,
                              style: const TextStyle(
                                color: Color(0xFF64748B),
                                fontSize: 12.0,
                                fontWeight: FontWeight.w400,
                                letterSpacing: -0.1,
                              ),
                            ),
                          ],
                        ],
                      ),
                    ),
                    if (trailing != null) ...[
                      trailing!,
                      const SizedBox(width: 4),
                    ],
                    const Icon(
                      Icons.chevron_right_rounded,
                      color: Color(0xFF64748B),
                      size: 21,
                    ),
                  ],
                ),
              ),
              // Specular 3D glass gloss line at top-left
              Positioned(
                top: 2,
                left: 14,
                child: Container(
                  width: 75,
                  height: 4,
                  decoration: BoxDecoration(
                    borderRadius: BorderRadius.circular(8),
                    gradient: LinearGradient(
                      colors: [
                        Colors.white.withValues(alpha: 0.95),
                        Colors.white.withValues(alpha: 0.0),
                      ],
                    ),
                  ),
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

class _QuickActionCard extends StatelessWidget {
  const _QuickActionCard({
    required this.icon,
    required this.title,
    required this.onTap,
    required this.gradientColors,
    required this.iconColor,
    required this.shadowColor,
  });

  final IconData icon;
  final String title;
  final VoidCallback onTap;
  final List<Color> gradientColors;
  final Color iconColor;
  final Color shadowColor;

  @override
  Widget build(BuildContext context) {
    return Expanded(
      child: Container(
        decoration: BoxDecoration(
          borderRadius: BorderRadius.circular(22),
          boxShadow: [
            BoxShadow(
              color: shadowColor.withValues(alpha: 0.22),
              blurRadius: 14,
              offset: const Offset(0, 6),
            ),
            BoxShadow(
              color: Colors.white.withValues(alpha: 0.85),
              blurRadius: 3,
              offset: const Offset(0, -1),
            ),
          ],
        ),
        child: ClipRRect(
          borderRadius: BorderRadius.circular(22),
          child: BackdropFilter(
            filter: ImageFilter.blur(sigmaX: 14, sigmaY: 14),
            child: Material(
              color: Colors.transparent,
              child: InkWell(
                onTap: onTap,
                borderRadius: BorderRadius.circular(22),
                child: Container(
                  padding: const EdgeInsets.symmetric(vertical: 14),
                  decoration: BoxDecoration(
                    gradient: LinearGradient(
                      begin: Alignment.topLeft,
                      end: Alignment.bottomRight,
                      colors: [
                        Colors.white.withValues(alpha: 0.72),
                        gradientColors[0].withValues(alpha: 0.45),
                        gradientColors[1].withValues(alpha: 0.28),
                      ],
                    ),
                    borderRadius: BorderRadius.circular(22),
                    border: Border.all(
                      color: Colors.white.withValues(alpha: 0.95),
                      width: 1.8,
                    ),
                  ),
                  child: Column(
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      // 3D Glass Marble Dome with Curved Specular Gloss Highlight
                      Stack(
                        clipBehavior: Clip.none,
                        alignment: Alignment.center,
                        children: [
                          Container(
                            width: 50,
                            height: 50,
                            decoration: BoxDecoration(
                              shape: BoxShape.circle,
                              gradient: RadialGradient(
                                center: const Alignment(-0.35, -0.40),
                                radius: 0.88,
                                colors: [
                                  Colors.white,
                                  gradientColors[0].withValues(alpha: 0.85),
                                  gradientColors[1].withValues(alpha: 0.60),
                                  gradientColors[1].withValues(alpha: 0.85),
                                ],
                                stops: const [0.0, 0.40, 0.75, 1.0],
                              ),
                              border: Border.all(
                                color: Colors.white,
                                width: 2.2,
                              ),
                              boxShadow: [
                                BoxShadow(
                                  color: shadowColor.withValues(alpha: 0.28),
                                  blurRadius: 10,
                                  offset: const Offset(0, 4),
                                ),
                                BoxShadow(
                                  color: Colors.white.withValues(alpha: 0.95),
                                  blurRadius: 3,
                                  offset: const Offset(0, -1),
                                ),
                              ],
                            ),
                            alignment: Alignment.center,
                            child: Icon(icon, color: iconColor, size: 24),
                          ),
                          // Specular gloss reflection curved pill at top-left
                          Positioned(
                            top: 6,
                            left: 10,
                            child: Container(
                              width: 14,
                              height: 7,
                              decoration: BoxDecoration(
                                borderRadius: BorderRadius.circular(10),
                                gradient: LinearGradient(
                                  begin: Alignment.topCenter,
                                  end: Alignment.bottomCenter,
                                  colors: [
                                    Colors.white.withValues(alpha: 0.95),
                                    Colors.white.withValues(alpha: 0.35),
                                  ],
                                ),
                              ),
                            ),
                          ),
                        ],
                      ),
                      const SizedBox(height: 8),
                      Text(
                        title,
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: const TextStyle(
                          fontSize: 12.5,
                          fontWeight: FontWeight.w800,
                          color: Color(0xFF0F172A),
                          letterSpacing: -0.2,
                        ),
                      ),
                    ],
                  ),
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }
}


class _PerkItem extends StatelessWidget {
  const _PerkItem({required this.icon, required this.title});
  final IconData icon;
  final String title;

  @override
  Widget build(BuildContext context) {
    return Column(
      mainAxisSize: MainAxisSize.min,
      children: [
        Icon(icon, size: 20, color: const Color(0xFF2563EB)),
        const SizedBox(height: 4),
        Text(
          title,
          style: const TextStyle(fontSize: 11, fontWeight: FontWeight.w800, color: Color(0xFF334155)),
        ),
      ],
    );
  }
}

class _PerkDivider extends StatelessWidget {
  const _PerkDivider();

  @override
  Widget build(BuildContext context) {
    return Container(
      width: 1,
      height: 16,
      color: const Color(0xFFE2E8F0),
    );
  }
}

class EditProfileScreen extends ConsumerStatefulWidget {
  const EditProfileScreen({super.key});
  @override
  ConsumerState<EditProfileScreen> createState() => _EditProfileScreenState();
}

class _EditProfileScreenState extends ConsumerState<EditProfileScreen> {
  final _form = GlobalKey<FormState>();
  late final Customer c = ref.read(sessionProvider).customer!;
  late final _name = TextEditingController(text: c.fullName);
  late final _phone = TextEditingController(text: c.phone ?? '');
  bool busy = false;

  Future<void> _save() async {
    if (!_form.currentState!.validate()) return;
    setState(() => busy = true);
    try {
      final updated = await ref.read(authRepoProvider).update(fullName: _name.text, phone: _phone.text);
      ref.read(sessionProvider.notifier).updated(updated);
      if (mounted) context.pop();
    } on ApiError catch (e) {
      if (mounted) ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(e.message)));
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: AppBar(title: const Text('Edit profile')),
        body: Form(key: _form, child: ListView(padding: const EdgeInsets.all(20), children: [
          TextFormField(controller: _name, decoration: const InputDecoration(labelText: 'Full name'),
              validator: (v) => (v ?? '').trim().length < 2 ? 'Enter your name' : null),
          const SizedBox(height: 14),
          TextFormField(controller: _phone, keyboardType: TextInputType.phone, decoration: const InputDecoration(labelText: 'Phone'),
              validator: (v) => RegExp(r'^[+\d\s()-]*$').hasMatch(v ?? '') ? null : 'Use digits, spaces and + only'),
          const SizedBox(height: 8),
          Text('Email: ${c.email} (cannot be changed in the app)', style: const TextStyle(color: DM.ink3, fontSize: 12)),
          const SizedBox(height: 24),
          FilledButton(onPressed: busy ? null : _save, child: const Text('Save')),
        ])),
      );
}

final addressesProvider = FutureProvider.autoDispose<List<Address>>((ref) => ref.watch(profileRepoProvider).addresses());

class AddressesScreen extends ConsumerWidget {
  const AddressesScreen({super.key});
  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final v = ref.watch(addressesProvider);
    return Scaffold(
      appBar: AppBar(title: const Text('Saved addresses')),
      floatingActionButton: FloatingActionButton.extended(onPressed: () => _edit(context, ref), backgroundColor: DM.amber, foregroundColor: DM.navy,
          icon: const Icon(Icons.add_location_alt_rounded), label: const Text('Add address')),
      body: v.when(
        loading: () => const Center(child: CircularProgressIndicator()),
        error: (e, _) => StateMessage.error(e, () => ref.invalidate(addressesProvider)),
        data: (rows) => rows.isEmpty
            ? const StateMessage(icon: Icons.location_off_outlined, title: 'No saved addresses', message: 'Add one for home delivery.')
            : ListView(padding: const EdgeInsets.fromLTRB(16, 16, 16, 96), children: [
                for (final a in rows)
                  Card(elevation: 0, color: Colors.white, shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16)), child: ListTile(
                    leading: const Icon(Icons.home_outlined, color: DM.blue),
                    title: Text('${a.label}${a.isDefault ? ' · Default' : ''}', style: const TextStyle(fontWeight: FontWeight.w700)),
                    subtitle: Text('${a.recipientName}\n${a.oneLine}'),
                    isThreeLine: true,
                    onTap: () => _edit(context, ref, a),
                    trailing: IconButton(tooltip: 'Delete address', icon: const Icon(Icons.delete_outline_rounded), onPressed: () async {
                      try {
                        await ref.read(profileRepoProvider).deleteAddress(a.id);
                      } on ApiError catch (e) {
                        if (context.mounted) ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(e.message)));
                      }
                      ref.invalidate(addressesProvider);
                    }),
                  )),
              ]),
      ),
    );
  }

  /// Add or edit an address. Validation mirrors the API's AddressIn rules; the server re-validates everything.
  Future<void> _edit(BuildContext context, WidgetRef ref, [Address? a]) async {
    final f = {
      'label': TextEditingController(text: a?.label ?? ''),
      'recipient_name': TextEditingController(text: a?.recipientName ?? ''),
      'phone': TextEditingController(text: a?.phone ?? ''),
      'line1': TextEditingController(text: a?.line1 ?? ''),
      'line2': TextEditingController(text: a?.line2 ?? ''),
      'city': TextEditingController(text: a?.city ?? ''),
      'state': TextEditingController(text: a?.state ?? ''),
      'postal_code': TextEditingController(text: a?.postalCode ?? ''),
    };
    const labels = {'label': 'Label (e.g. Home)', 'recipient_name': 'Recipient name', 'phone': 'Phone', 'line1': 'Address line',
      'line2': 'Address line 2 (optional)', 'city': 'City', 'state': 'State', 'postal_code': 'PIN code'};
    String? check(String k, String v) => switch (k) {
          'label' => v.isEmpty ? 'Enter a label' : null,
          'recipient_name' || 'city' || 'state' => v.length < 2 ? 'Enter at least 2 characters' : null,
          'phone' => RegExp(r'^[+\d\s()-]{6,30}$').hasMatch(v) ? null : 'Enter a valid phone number',
          'line1' => v.length < 3 ? 'Enter the street address' : null,
          'postal_code' => RegExp(r'^[A-Za-z0-9 -]{4,12}$').hasMatch(v) ? null : 'Enter a valid PIN code',
          _ => null,
        };
    var isDefault = a?.isDefault ?? false;
    final form = GlobalKey<FormState>();
    final ok = await showModalBottomSheet<bool>(context: context, isScrollControlled: true, showDragHandle: true, builder: (ctx) => StatefulBuilder(
      builder: (ctx, set) => Padding(
        padding: EdgeInsets.fromLTRB(20, 0, 20, MediaQuery.viewInsetsOf(ctx).bottom + 20),
        child: Form(key: form, child: SingleChildScrollView(child: Column(mainAxisSize: MainAxisSize.min, children: [
          Text(a == null ? 'New address' : 'Edit address', style: Theme.of(ctx).textTheme.titleLarge),
          const SizedBox(height: 12),
          for (final e in f.entries) Padding(padding: const EdgeInsets.only(bottom: 10),
              child: TextFormField(controller: e.value, decoration: InputDecoration(labelText: labels[e.key]),
                  keyboardType: e.key == 'phone' ? TextInputType.phone : e.key == 'postal_code' ? TextInputType.number : TextInputType.text,
                  validator: (v) => check(e.key, (v ?? '').trim()))),
          SwitchListTile(contentPadding: EdgeInsets.zero, title: const Text('Use as my default address'), value: isDefault,
              onChanged: (v) => set(() => isDefault = v)),
          FilledButton(onPressed: () {
            if (form.currentState!.validate()) Navigator.pop(ctx, true);
          }, child: const Text('Save address')),
        ]))),
      ),
    ));
    if (ok != true) return;
    final body = {for (final e in f.entries) e.key: e.value.text.trim().isEmpty && e.key == 'line2' ? null : e.value.text.trim(), 'is_default': isDefault};
    try {
      final repo = ref.read(profileRepoProvider);
      a == null ? await repo.addAddress(body) : await repo.updateAddress(a.id, body);
      ref.invalidate(addressesProvider);
    } on ApiError catch (e) {
      if (context.mounted) ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(e.message)));
    }
  }
}
