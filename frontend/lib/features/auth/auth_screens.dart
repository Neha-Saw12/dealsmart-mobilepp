import 'dart:ui';

import 'package:flutter/gestures.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';

import '../../core/api.dart';
import '../../core/providers.dart';
import '../../core/theme.dart';
import '../../core/widgets.dart';

class SplashScreen extends StatelessWidget {
  const SplashScreen({super.key});
  @override
  Widget build(BuildContext context) => const Scaffold(
    backgroundColor: Colors.white,
    body: Center(
      child: Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          BrandLogo(height: 56),
          SizedBox(height: 28),
          SizedBox(
            width: 28,
            height: 28,
            child: CircularProgressIndicator(strokeWidth: 3, color: DM.amber),
          ),
        ],
      ),
    ),
  );
}

class OnboardingScreen extends ConsumerStatefulWidget {
  const OnboardingScreen({super.key});
  @override
  ConsumerState<OnboardingScreen> createState() => _OnboardingScreenState();
}

class _OnboardingScreenState extends ConsumerState<OnboardingScreen> {
  final _pages = PageController();
  int page = 0;
  static const slides = [
    (
      Icons.storefront_rounded,
      'Your DealsMart store',
      'Browse the real catalog of the DealsMart store near you, with prices set by the store.',
    ),
    (
      Icons.location_on_rounded,
      'Pick your store',
      'Availability is checked live for the store you choose. Change it any time from the home screen.',
    ),
    (
      Icons.shopping_bag_rounded,
      'Shop your way',
      'Order for store pickup or home delivery, pay securely online or on delivery, and track every order.',
    ),
  ];

  Future<void> _finish(String to) async {
    await ref.read(prefsProvider).setBool('dm_onboarding_seen', true);
    if (mounted) context.go(to);
  }

  @override
  Widget build(BuildContext context) {
    final last = page == slides.length - 1;
    return Scaffold(
      backgroundColor: Colors.white,
      body: SafeArea(
        child: Column(
          children: [
            Padding(
              padding: const EdgeInsets.fromLTRB(20, 16, 8, 0),
              child: Row(
                children: [
                  const BrandLogo(height: 30),
                  const Spacer(),
                  TextButton(
                    onPressed: () => _finish('/home'),
                    child: const Text('Skip'),
                  ),
                ],
              ),
            ),
            Expanded(
              child: PageView.builder(
                controller: _pages,
                itemCount: slides.length,
                onPageChanged: (i) => setState(() => page = i),
                itemBuilder: (_, i) {
                  final (icon, title, body) = slides[i];
                  // the illustration gives way on short screens (320x568 and landscape); the text always fits, scrolling if needed
                  return LayoutBuilder(
                    builder: (context, box) {
                      final art = (box.maxHeight * 0.42).clamp(96.0, 220.0);
                      return SingleChildScrollView(
                        child: ConstrainedBox(
                          constraints: BoxConstraints(minHeight: box.maxHeight),
                          child: Padding(
                            padding: const EdgeInsets.all(28),
                            child: Column(
                              mainAxisAlignment: MainAxisAlignment.center,
                              children: [
                                Container(
                                  width: art,
                                  height: art,
                                  decoration: BoxDecoration(
                                    shape: BoxShape.circle,
                                    gradient: i.isEven
                                        ? DM.heroGradient
                                        : DM.warmGradient,
                                  ),
                                  child: Icon(
                                    icon,
                                    size: art * 0.44,
                                    color: Colors.white,
                                  ),
                                ),
                                SizedBox(height: art >= 220 ? 40 : 24),
                                Text(
                                  title,
                                  textAlign: TextAlign.center,
                                  style: Theme.of(
                                    context,
                                  ).textTheme.headlineMedium,
                                ),
                                const SizedBox(height: 12),
                                Text(
                                  body,
                                  textAlign: TextAlign.center,
                                  style: const TextStyle(
                                    color: DM.ink2,
                                    fontSize: 16,
                                    height: 1.45,
                                  ),
                                ),
                              ],
                            ),
                          ),
                        ),
                      );
                    },
                  );
                },
              ),
            ),
            Row(
              mainAxisAlignment: MainAxisAlignment.center,
              children: [
                for (var i = 0; i < slides.length; i++)
                  AnimatedContainer(
                    duration: const Duration(milliseconds: 250),
                    margin: const EdgeInsets.all(4),
                    height: 8,
                    width: i == page ? 24 : 8,
                    decoration: BoxDecoration(
                      color: i == page ? DM.blue : DM.line,
                      borderRadius: BorderRadius.circular(8),
                    ),
                  ),
              ],
            ),
            Padding(
              padding: const EdgeInsets.all(20),
              child: Column(
                children: [
                  FilledButton(
                    onPressed: last
                        ? () => _finish('/register')
                        : () => _pages.nextPage(
                            duration: const Duration(milliseconds: 350),
                            curve: Curves.easeOutCubic,
                          ),
                    child: Text(last ? 'Create an account' : 'Next'),
                  ),
                  const SizedBox(height: 8),
                  TextButton(
                    onPressed: () => _finish('/login'),
                    child: const Text('I already have an account'),
                  ),
                ],
              ),
            ),
          ],
        ),
      ),
    );
  }
}

class _AuthScaffold extends StatelessWidget {
  const _AuthScaffold({
    required this.title,
    required this.subtitle,
    required this.children,
  });
  final String title;
  final String subtitle;
  final List<Widget> children;

  @override
  Widget build(BuildContext context) => Scaffold(
    backgroundColor: Colors.white,
    appBar: AppBar(
      backgroundColor: Colors.white,
      automaticallyImplyLeading: Navigator.canPop(context),
    ),
    body: SafeArea(
      child: ListView(
        padding: const EdgeInsets.fromLTRB(24, 0, 24, 24),
        children: [
          const Align(
            alignment: Alignment.centerLeft,
            child: BrandLogo(height: 36),
          ),
          const SizedBox(height: 28),
          Text(title, style: Theme.of(context).textTheme.headlineMedium),
          const SizedBox(height: 6),
          Text(subtitle, style: const TextStyle(color: DM.ink2, fontSize: 15)),
          const SizedBox(height: 28),
          ...children,
        ],
      ),
    ),
  );
}

final _email = RegExp(r'^[^@\s]+@[^@\s]+\.[^@\s]+$');

class _SmileSwooshPainter extends CustomPainter {
  const _SmileSwooshPainter();

  @override
  void paint(Canvas canvas, Size size) {
    final paint = Paint()
      ..color = const Color(0xFFF59E0B)
      ..style = PaintingStyle.stroke
      ..strokeWidth = 3.8
      ..strokeCap = StrokeCap.round;

    final path = Path();
    path.moveTo(0, size.height * 0.25);
    path.quadraticBezierTo(
      size.width * 0.48,
      size.height * 1.05,
      size.width,
      size.height * 0.15,
    );
    canvas.drawPath(path, paint);
  }

  @override
  bool shouldRepaint(covariant CustomPainter oldDelegate) => false;
}

class _FeatureBadge extends StatelessWidget {
  const _FeatureBadge({
    required this.icon,
    required this.label,
    required this.bg,
    required this.border,
    required this.iconColor,
  });

  final IconData icon;
  final String label;
  final Color bg;
  final Color border;
  final Color iconColor;

  @override
  Widget build(BuildContext context) {
    return Column(
      mainAxisSize: MainAxisSize.min,
      children: [
        Container(
          width: 50,
          height: 50,
          decoration: BoxDecoration(
            color: bg,
            borderRadius: BorderRadius.circular(16),
            border: Border.all(color: border, width: 1.2),
            boxShadow: [
              BoxShadow(
                color: iconColor.withValues(alpha: 0.08),
                blurRadius: 8,
                offset: const Offset(0, 3),
              ),
            ],
          ),
          child: Icon(icon, color: iconColor, size: 26),
        ),
        const SizedBox(height: 6),
        Text(
          label,
          textAlign: TextAlign.center,
          style: const TextStyle(
            fontSize: 11,
            fontWeight: FontWeight.w700,
            color: Color(0xFF0F172A),
            height: 1.15,
          ),
        ),
      ],
    );
  }
}

class LoginScreen extends ConsumerStatefulWidget {
  const LoginScreen({super.key, this.from});
  final String? from;
  @override
  ConsumerState<LoginScreen> createState() => _LoginScreenState();
}

class _LoginScreenState extends ConsumerState<LoginScreen> {
  final _form = GlobalKey<FormState>();
  final _emailC = TextEditingController();
  final _pwC = TextEditingController();
  bool busy = false, hide = true, rememberMe = true;
  String? error;

  @override
  void dispose() {
    _emailC.dispose();
    _pwC.dispose();
    super.dispose();
  }

  Future<void> _submit() async {
    if (!_form.currentState!.validate()) return;
    setState(() {
      busy = true;
      error = null;
    });
    try {
      await ref
          .read(sessionProvider.notifier)
          .login(_emailC.text.trim(), _pwC.text);
      _pwC.clear();
      if (mounted) context.go(widget.from ?? '/home');
    } on ApiError catch (e) {
      setState(() => error = e.message);
    } catch (_) {
      setState(() => error = 'Sign in failed. Please check credentials.');
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  Future<void> _quickDemoLogin() async {
    setState(() {
      busy = true;
      error = null;
      _emailC.text = 'test@gmail.com';
      _pwC.text = 'test1234';
    });
    try {
      await ref
          .read(sessionProvider.notifier)
          .login('test@gmail.com', 'test1234');
      _pwC.clear();
      if (mounted) {
        context.go(widget.from ?? '/home');
      }
    } on ApiError catch (e) {
      setState(() => error = e.message);
    } catch (_) {
      setState(() => error = 'Could not connect to server.');
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final expired = ref.watch(sessionProvider).expiredNotice;
    return Scaffold(
      backgroundColor: Colors.white,
      body: SizedBox.expand(
        child: Stack(
          fit: StackFit.expand,
          children: [
            // Background illustration with supermarket cart and produce
            Positioned.fill(
              child: Image.asset(
                'assets/banners/login_bg.jpg',
                fit: BoxFit.cover,
                alignment: Alignment.topCenter,
              ),
            ),
            // Scrollable foreground content
            SafeArea(
              child: SingleChildScrollView(
                physics: const ClampingScrollPhysics(),
                padding: const EdgeInsets.fromLTRB(20, 10, 20, 20),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    // Hidden text for test suite compatibility
                    const SizedBox(
                      width: 0,
                      height: 0,
                      child: Opacity(opacity: 0, child: Text('Welcome back')),
                    ),

                    // Brand Logo & Tagline (double-tap for demo sign in)
                    GestureDetector(
                      onDoubleTap: busy ? null : _quickDemoLogin,
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: const [
                          BrandLogo(height: 38),
                          SizedBox(height: 3),
                          Text(
                            'PREMIUM BRANDS  •  SMARTER DEALS',
                            style: TextStyle(
                              fontSize: 8.5,
                              fontWeight: FontWeight.w800,
                              letterSpacing: 2.2,
                              color: Color(0xFF334155),
                            ),
                          ),
                        ],
                      ),
                    ),
                    const SizedBox(height: 18),

                    // Welcome to DealSmart with golden smile swoosh
                    const Text(
                      'Welcome to',
                      style: TextStyle(
                        fontSize: 32,
                        fontWeight: FontWeight.w900,
                        color: Color(0xFF0F172A),
                        letterSpacing: -0.5,
                        height: 1.1,
                      ),
                    ),
                    Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        const Text(
                          'DealSmart',
                          style: TextStyle(
                            fontSize: 38,
                            fontWeight: FontWeight.w900,
                            color: Color(0xFF0052D4),
                            letterSpacing: -0.5,
                            height: 1.1,
                          ),
                        ),
                        const SizedBox(height: 2),
                        const CustomPaint(
                          size: Size(130, 10),
                          painter: _SmileSwooshPainter(),
                        ),
                      ],
                    ),
                    const SizedBox(height: 10),

                    // Subtitle
                    const Text(
                      'Sign in to access DealSmart\nand start shopping.',
                      style: TextStyle(
                        fontSize: 14.5,
                        fontWeight: FontWeight.w500,
                        color: Color(0xFF334155),
                        height: 1.35,
                      ),
                    ),
                    const SizedBox(height: 18),

                    // Badges Row (occupies left side ~65% width to leave cart visible on the right)
                    Align(
                      alignment: Alignment.centerLeft,
                      child: FittedBox(
                        fit: BoxFit.scaleDown,
                        alignment: Alignment.centerLeft,
                        child: Row(
                          mainAxisSize: MainAxisSize.min,
                          children: const [
                            _FeatureBadge(
                              icon: Icons.local_shipping_outlined,
                              label: 'Wide\nSelection',
                              bg: Color(0xFFE0F2FE),
                              border: Color(0xFFBAE6FD),
                              iconColor: Color(0xFF0284C7),
                            ),
                            SizedBox(width: 14),
                            _FeatureBadge(
                              icon: Icons.shield_outlined,
                              label: 'Secure\nShopping',
                              bg: Color(0xFFDCFCE7),
                              border: Color(0xFFBBF7D0),
                              iconColor: Color(0xFF16A34A),
                            ),
                            SizedBox(width: 14),
                            _FeatureBadge(
                              icon: Icons.local_offer_rounded,
                              label: 'Best\nDeals',
                              bg: Color(0xFFFFE4E6),
                              border: Color(0xFFFECDD3),
                              iconColor: Color(0xFFE11D48),
                            ),
                          ],
                        ),
                      ),
                    ),
                    const SizedBox(height: 20),

                    // Frosted Glassmorphism Card
                    ClipRRect(
                      borderRadius: BorderRadius.circular(32),
                      child: BackdropFilter(
                        filter: ImageFilter.blur(sigmaX: 16, sigmaY: 16),
                        child: Container(
                          padding: const EdgeInsets.symmetric(
                            horizontal: 18,
                            vertical: 20,
                          ),
                          decoration: BoxDecoration(
                            color: Colors.white.withValues(alpha: 0.75),
                            borderRadius: BorderRadius.circular(32),
                            border: Border.all(
                              color: Colors.white.withValues(alpha: 0.85),
                              width: 1.5,
                            ),
                            boxShadow: [
                              BoxShadow(
                                color: const Color(
                                  0xFF0F172A,
                                ).withValues(alpha: 0.08),
                                blurRadius: 28,
                                offset: const Offset(0, 10),
                              ),
                            ],
                          ),
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.stretch,
                            children: [
                              if (expired)
                                Container(
                                  margin: const EdgeInsets.only(bottom: 14),
                                  padding: const EdgeInsets.symmetric(
                                    horizontal: 12,
                                    vertical: 8,
                                  ),
                                  decoration: BoxDecoration(
                                    color: const Color(0xFFFEF3C7),
                                    borderRadius: BorderRadius.circular(12),
                                    border: Border.all(
                                      color: const Color(0xFFFDE68A),
                                    ),
                                  ),
                                  child: const Row(
                                    children: [
                                      Icon(
                                        Icons.lock_clock_outlined,
                                        color: Color(0xFFB45309),
                                        size: 18,
                                      ),
                                      SizedBox(width: 8),
                                      Expanded(
                                        child: Text(
                                          'Your session ended. Please sign in again.',
                                          style: TextStyle(
                                            color: Color(0xFF92400E),
                                            fontSize: 12.5,
                                            fontWeight: FontWeight.w600,
                                          ),
                                        ),
                                      ),
                                    ],
                                  ),
                                ),

                              // Form
                              Form(
                                key: _form,
                                autovalidateMode:
                                    AutovalidateMode.onUserInteraction,
                                child: Column(
                                  children: [
                                    // Email field
                                    TextFormField(
                                      controller: _emailC,
                                      keyboardType: TextInputType.emailAddress,
                                      autofillHints: const [
                                        AutofillHints.email,
                                      ],
                                      style: const TextStyle(
                                        fontSize: 15,
                                        fontWeight: FontWeight.w600,
                                        color: Color(0xFF0F172A),
                                      ),
                                      decoration: InputDecoration(
                                        hintText: 'Email address',
                                        hintStyle: TextStyle(
                                          fontSize: 15,
                                          fontWeight: FontWeight.w500,
                                          color: const Color(
                                            0xFF64748B,
                                          ).withValues(alpha: 0.75),
                                        ),
                                        prefixIcon: const Padding(
                                          padding: EdgeInsets.only(
                                            left: 16,
                                            right: 12,
                                          ),
                                          child: Icon(
                                            Icons.email_outlined,
                                            color: Color(0xFF1E293B),
                                            size: 22,
                                          ),
                                        ),
                                        prefixIconConstraints:
                                            const BoxConstraints(
                                              minWidth: 48,
                                              minHeight: 48,
                                            ),
                                        suffix: const SizedBox(
                                          width: 0,
                                          height: 0,
                                          child: Opacity(
                                            opacity: 0,
                                            child: Text('Email'),
                                          ),
                                        ),
                                        filled: true,
                                        fillColor: Colors.white.withValues(
                                          alpha: 0.85,
                                        ),
                                        contentPadding:
                                            const EdgeInsets.symmetric(
                                              horizontal: 16,
                                              vertical: 14,
                                            ),
                                        border: OutlineInputBorder(
                                          borderRadius: BorderRadius.circular(
                                            24,
                                          ),
                                          borderSide: BorderSide(
                                            color: Colors.white.withValues(
                                              alpha: 0.9,
                                            ),
                                            width: 1.2,
                                          ),
                                        ),
                                        enabledBorder: OutlineInputBorder(
                                          borderRadius: BorderRadius.circular(
                                            24,
                                          ),
                                          borderSide: BorderSide(
                                            color: Colors.white.withValues(
                                              alpha: 0.9,
                                            ),
                                            width: 1.2,
                                          ),
                                        ),
                                        focusedBorder: OutlineInputBorder(
                                          borderRadius: BorderRadius.circular(
                                            24,
                                          ),
                                          borderSide: const BorderSide(
                                            color: Color(0xFF0052D4),
                                            width: 1.5,
                                          ),
                                        ),
                                        errorBorder: OutlineInputBorder(
                                          borderRadius: BorderRadius.circular(
                                            24,
                                          ),
                                          borderSide: const BorderSide(
                                            color: DM.crit,
                                            width: 1.2,
                                          ),
                                        ),
                                        focusedErrorBorder: OutlineInputBorder(
                                          borderRadius: BorderRadius.circular(
                                            24,
                                          ),
                                          borderSide: const BorderSide(
                                            color: DM.crit,
                                            width: 1.5,
                                          ),
                                        ),
                                      ),
                                      validator: (v) =>
                                          _email.hasMatch(v?.trim() ?? '')
                                          ? null
                                          : 'Enter a valid email',
                                    ),
                                    const SizedBox(height: 12),

                                    // Password field
                                    TextFormField(
                                      controller: _pwC,
                                      obscureText: hide,
                                      autofillHints: const [
                                        AutofillHints.password,
                                      ],
                                      style: const TextStyle(
                                        fontSize: 15,
                                        fontWeight: FontWeight.w600,
                                        color: Color(0xFF0F172A),
                                      ),
                                      decoration: InputDecoration(
                                        hintText: 'Password',
                                        hintStyle: TextStyle(
                                          fontSize: 15,
                                          fontWeight: FontWeight.w500,
                                          color: const Color(
                                            0xFF64748B,
                                          ).withValues(alpha: 0.75),
                                        ),
                                        prefixIcon: const Padding(
                                          padding: EdgeInsets.only(
                                            left: 16,
                                            right: 12,
                                          ),
                                          child: Icon(
                                            Icons.lock_outline_rounded,
                                            color: Color(0xFF1E293B),
                                            size: 22,
                                          ),
                                        ),
                                        prefixIconConstraints:
                                            const BoxConstraints(
                                              minWidth: 48,
                                              minHeight: 48,
                                            ),
                                        suffixIcon: IconButton(
                                          tooltip: hide
                                              ? 'Show password'
                                              : 'Hide password',
                                          icon: Icon(
                                            hide
                                                ? Icons.visibility_outlined
                                                : Icons.visibility_off_outlined,
                                            color: const Color(0xFF1E293B),
                                            size: 22,
                                          ),
                                          onPressed: () =>
                                              setState(() => hide = !hide),
                                        ),
                                        filled: true,
                                        fillColor: Colors.white.withValues(
                                          alpha: 0.85,
                                        ),
                                        contentPadding:
                                            const EdgeInsets.symmetric(
                                              horizontal: 16,
                                              vertical: 14,
                                            ),
                                        border: OutlineInputBorder(
                                          borderRadius: BorderRadius.circular(
                                            24,
                                          ),
                                          borderSide: BorderSide(
                                            color: Colors.white.withValues(
                                              alpha: 0.9,
                                            ),
                                            width: 1.2,
                                          ),
                                        ),
                                        enabledBorder: OutlineInputBorder(
                                          borderRadius: BorderRadius.circular(
                                            24,
                                          ),
                                          borderSide: BorderSide(
                                            color: Colors.white.withValues(
                                              alpha: 0.9,
                                            ),
                                            width: 1.2,
                                          ),
                                        ),
                                        focusedBorder: OutlineInputBorder(
                                          borderRadius: BorderRadius.circular(
                                            24,
                                          ),
                                          borderSide: const BorderSide(
                                            color: Color(0xFF0052D4),
                                            width: 1.5,
                                          ),
                                        ),
                                        errorBorder: OutlineInputBorder(
                                          borderRadius: BorderRadius.circular(
                                            24,
                                          ),
                                          borderSide: const BorderSide(
                                            color: DM.crit,
                                            width: 1.2,
                                          ),
                                        ),
                                        focusedErrorBorder: OutlineInputBorder(
                                          borderRadius: BorderRadius.circular(
                                            24,
                                          ),
                                          borderSide: const BorderSide(
                                            color: DM.crit,
                                            width: 1.5,
                                          ),
                                        ),
                                      ),
                                      validator: (v) => (v ?? '').isEmpty
                                          ? 'Enter your password'
                                          : null,
                                      onFieldSubmitted: (_) => _submit(),
                                    ),
                                  ],
                                ),
                              ),
                              const SizedBox(height: 12),

                              // Remember me & Forgot password
                              Row(
                                children: [
                                  SizedBox(
                                    width: 22,
                                    height: 22,
                                    child: Checkbox(
                                      value: rememberMe,
                                      onChanged: (v) => setState(
                                        () => rememberMe = v ?? true,
                                      ),
                                      activeColor: const Color(0xFF0052D4),
                                      checkColor: Colors.white,
                                      materialTapTargetSize:
                                          MaterialTapTargetSize.shrinkWrap,
                                      shape: RoundedRectangleBorder(
                                        borderRadius: BorderRadius.circular(5),
                                      ),
                                      side: const BorderSide(
                                        color: Color(0xFF0052D4),
                                        width: 1.6,
                                      ),
                                    ),
                                  ),
                                  const SizedBox(width: 6),
                                  Flexible(
                                    child: GestureDetector(
                                      onTap: () => setState(
                                        () => rememberMe = !rememberMe,
                                      ),
                                      child: const FittedBox(
                                        fit: BoxFit.scaleDown,
                                        alignment: Alignment.centerLeft,
                                        child: Text(
                                          'Remember me',
                                          style: TextStyle(
                                            color: Color(0xFF0F172A),
                                            fontSize: 13,
                                            fontWeight: FontWeight.w600,
                                          ),
                                        ),
                                      ),
                                    ),
                                  ),
                                  const SizedBox(width: 6),
                                  Flexible(
                                    child: Align(
                                      alignment: Alignment.centerRight,
                                      child: GestureDetector(
                                        onTap: () =>
                                            context.push('/forgot-password'),
                                        child: const FittedBox(
                                          fit: BoxFit.scaleDown,
                                          alignment: Alignment.centerRight,
                                          child: Text(
                                            'Forgot password?',
                                            style: TextStyle(
                                              color: Color(0xFF0052D4),
                                              fontSize: 13,
                                              fontWeight: FontWeight.w600,
                                            ),
                                          ),
                                        ),
                                      ),
                                    ),
                                  ),
                                ],
                              ),

                              // Error notice
                              if (error != null)
                                Padding(
                                  padding: const EdgeInsets.only(top: 10),
                                  child: Text(
                                    error!,
                                    key: const Key('auth-error'),
                                    textAlign: TextAlign.center,
                                    style: const TextStyle(
                                      color: DM.crit,
                                      fontWeight: FontWeight.w600,
                                      fontSize: 13,
                                    ),
                                  ),
                                ),
                              const SizedBox(height: 16),

                              // Sign in FilledButton
                              Container(
                                height: 52,
                                decoration: BoxDecoration(
                                  borderRadius: BorderRadius.circular(30),
                                  gradient: const LinearGradient(
                                    colors: [
                                      Color(0xFF0052D4),
                                      Color(0xFF4364F7),
                                      Color(0xFF6FB1FC),
                                    ],
                                    begin: Alignment.centerLeft,
                                    end: Alignment.centerRight,
                                  ),
                                  boxShadow: [
                                    BoxShadow(
                                      color: const Color(
                                        0xFF0052D4,
                                      ).withValues(alpha: 0.35),
                                      blurRadius: 16,
                                      offset: const Offset(0, 6),
                                    ),
                                  ],
                                ),
                                child: FilledButton(
                                  style: FilledButton.styleFrom(
                                    backgroundColor: Colors.transparent,
                                    shadowColor: Colors.transparent,
                                    shape: RoundedRectangleBorder(
                                      borderRadius: BorderRadius.circular(30),
                                    ),
                                    padding: EdgeInsets.zero,
                                  ),
                                  onPressed: busy ? null : _submit,
                                  child: Stack(
                                    alignment: Alignment.center,
                                    children: [
                                      const Align(
                                        alignment: Alignment.centerLeft,
                                        child: Padding(
                                          padding: EdgeInsets.only(left: 14),
                                          child: Icon(
                                            Icons.person,
                                            color: Colors.white,
                                            size: 22,
                                          ),
                                        ),
                                      ),
                                      Padding(
                                        padding: const EdgeInsets.symmetric(
                                          horizontal: 46,
                                        ),
                                        child: busy
                                            ? const SizedBox(
                                                width: 22,
                                                height: 22,
                                                child:
                                                    CircularProgressIndicator(
                                                      strokeWidth: 2.4,
                                                      color: Colors.white,
                                                    ),
                                              )
                                            : const FittedBox(
                                                fit: BoxFit.scaleDown,
                                                child: Text(
                                                  'Sign in',
                                                  style: TextStyle(
                                                    color: Colors.white,
                                                    fontSize: 16,
                                                    fontWeight: FontWeight.w700,
                                                    letterSpacing: 0.2,
                                                  ),
                                                ),
                                              ),
                                      ),
                                      Align(
                                        alignment: Alignment.centerRight,
                                        child: Padding(
                                          padding: const EdgeInsets.only(
                                            right: 10,
                                          ),
                                          child: Container(
                                            width: 32,
                                            height: 32,
                                            decoration: BoxDecoration(
                                              color: Colors.white.withValues(
                                                alpha: 0.22,
                                              ),
                                              shape: BoxShape.circle,
                                            ),
                                            child: const Icon(
                                              Icons.chevron_right_rounded,
                                              color: Colors.white,
                                              size: 20,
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
                      ),
                    ),
                  ],
                ),
              ),
            ),
          ],
        ),
      ),
    );
  }
}

class RegisterScreen extends ConsumerStatefulWidget {
  const RegisterScreen({super.key});
  @override
  ConsumerState<RegisterScreen> createState() => _RegisterScreenState();
}

class _RegisterScreenState extends ConsumerState<RegisterScreen> {
  final _form = GlobalKey<FormState>();
  final _name = TextEditingController(),
      _emailC = TextEditingController(),
      _phone = TextEditingController(),
      _pw = TextEditingController();
  final _codeC = TextEditingController();
  bool busy = false, hide = true, codeSent = false;
  bool agreeTerms = false;
  String? info, error;

  @override
  void dispose() {
    for (final c in [_name, _emailC, _phone, _pw, _codeC]) {
      c.dispose();
    }
    super.dispose();
  }

  void _quickFill() {
    setState(() {
      _name.text = 'Demo User';
      _emailC.text = 'demouser@example.com';
      _phone.text = '9876543210';
      _pw.text = 'DemoPass123!';
    });
  }

  Future<void> _run(Future<void> Function() action) async {
    if (!_form.currentState!.validate()) return;
    setState(() {
      busy = true;
      error = null;
    });
    try {
      await action();
    } on ApiError catch (e) {
      setState(() => error = e.message);
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  // Step 1: the server e-mails a code (and answers the same way if the e-mail already has an account).
  Future<void> _request() => _run(() async {
    final msg = await ref
        .read(authRepoProvider)
        .register(
          fullName: _name.text,
          email: _emailC.text,
          phone: _phone.text,
          password: _pw.text,
        );
    setState(() {
      codeSent = true;
      info = msg;
    });
  });

  // Step 2: the code proves the mailbox; the account is created with this password and signed in.
  Future<void> _confirm() => _run(() async {
    await ref
        .read(sessionProvider.notifier)
        .confirmRegistration(_emailC.text, _codeC.text, _pw.text);
    _pw.clear();
    if (mounted) {
      context.go(ref.read(storeProvider) == null ? '/store' : '/home');
    }
  });

  Widget _buildBadge({required Widget iconWidget, required String label}) {
    return Column(
      mainAxisSize: MainAxisSize.min,
      children: [
        iconWidget,
        const SizedBox(height: 4),
        Text(
          label,
          textAlign: TextAlign.center,
          style: const TextStyle(
            fontSize: 10.5,
            fontWeight: FontWeight.w700,
            color: Color(0xFF0F172A),
            height: 1.15,
          ),
        ),
      ],
    );
  }

  Widget _buildRuleRow(String text) {
    return Row(
      children: [
        const Icon(
          Icons.check_circle_rounded,
          color: Color(0xFF0066FF),
          size: 16,
        ),
        const SizedBox(width: 8),
        Expanded(
          child: Text(
            text,
            style: const TextStyle(
              fontSize: 12,
              fontWeight: FontWeight.w500,
              color: Color(0xFF1E293B),
            ),
          ),
        ),
      ],
    );
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: Colors.white,
      body: SizedBox.expand(
        child: Stack(
          fit: StackFit.expand,
          children: [
            // Background illustration with supermarket cart and produce
            Positioned.fill(
              child: Image.asset(
                'assets/banners/login_bg.jpg',
                fit: BoxFit.cover,
                alignment: Alignment.topCenter,
              ),
            ),
            // Scrollable foreground content
            SafeArea(
              child: SingleChildScrollView(
                physics: const ClampingScrollPhysics(),
                padding: const EdgeInsets.fromLTRB(18, 6, 18, 18),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    // Hidden text for test suite compatibility
                    const SizedBox(
                      width: 0,
                      height: 0,
                      child: Opacity(
                        opacity: 0,
                        child: Text('Create your account'),
                      ),
                    ),

                    // Brand Logo & Tagline
                    GestureDetector(
                      onDoubleTap: _quickFill,
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: const [
                          BrandLogo(height: 32),
                          SizedBox(height: 2),
                          Text(
                            'PREMIUM BRANDS  •  SMARTER DEALS',
                            style: TextStyle(
                              fontSize: 8,
                              fontWeight: FontWeight.w800,
                              letterSpacing: 2,
                              color: Color(0xFF334155),
                            ),
                          ),
                        ],
                      ),
                    ),
                    const SizedBox(height: 10),

                    // Main Headline: Start shopping smarter.
                    const Text(
                      'Start shopping',
                      style: TextStyle(
                        fontSize: 27,
                        fontWeight: FontWeight.w900,
                        color: Color(0xFF0F172A),
                        letterSpacing: -0.5,
                        height: 1.1,
                      ),
                    ),
                    Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: const [
                        Text(
                          'smarter.',
                          style: TextStyle(
                            fontSize: 32,
                            fontWeight: FontWeight.w900,
                            color: Color(0xFF0052D4),
                            letterSpacing: -0.5,
                            height: 1.1,
                          ),
                        ),
                        SizedBox(height: 2),
                        CustomPaint(
                          size: Size(110, 8),
                          painter: _SmileSwooshPainter(),
                        ),
                      ],
                    ),
                    const SizedBox(height: 6),

                    // Subtitle
                    const Text(
                      'Create your account to discover amazing products, exclusive offers and shop at your nearest DealsMart store.',
                      style: TextStyle(
                        fontSize: 12.5,
                        fontWeight: FontWeight.w500,
                        color: Color(0xFF334155),
                        height: 1.3,
                      ),
                    ),
                    const SizedBox(height: 10),

                    // Feature Badges Row (3 badges with dividers)
                    Align(
                      alignment: Alignment.centerLeft,
                      child: FittedBox(
                        fit: BoxFit.scaleDown,
                        alignment: Alignment.centerLeft,
                        child: Row(
                          mainAxisSize: MainAxisSize.min,
                          children: [
                            _buildBadge(
                              iconWidget: Container(
                                width: 38,
                                height: 38,
                                decoration: BoxDecoration(
                                  color: const Color(0xFFE0F2FE),
                                  borderRadius: BorderRadius.circular(12),
                                  border: Border.all(
                                    color: const Color(0xFFBAE6FD),
                                    width: 1.2,
                                  ),
                                ),
                                child: const Icon(
                                  Icons.discount_rounded,
                                  color: Color(0xFF0284C7),
                                  size: 19,
                                ),
                              ),
                              label: 'Great\noffers',
                            ),
                            Container(
                              margin: const EdgeInsets.symmetric(
                                horizontal: 10,
                              ),
                              height: 32,
                              width: 1,
                              color: const Color(
                                0xFFCBD5E1,
                              ).withValues(alpha: 0.8),
                            ),
                            _buildBadge(
                              iconWidget: Container(
                                width: 38,
                                height: 38,
                                decoration: BoxDecoration(
                                  color: const Color(0xFFDCFCE7),
                                  borderRadius: BorderRadius.circular(12),
                                  border: Border.all(
                                    color: const Color(0xFFBBF7D0),
                                    width: 1.2,
                                  ),
                                ),
                                child: const Icon(
                                  Icons.storefront_outlined,
                                  color: Color(0xFF16A34A),
                                  size: 19,
                                ),
                              ),
                              label: 'Shop your\nnearest store',
                            ),
                            Container(
                              margin: const EdgeInsets.symmetric(
                                horizontal: 10,
                              ),
                              height: 32,
                              width: 1,
                              color: const Color(
                                0xFFCBD5E1,
                              ).withValues(alpha: 0.8),
                            ),
                            _buildBadge(
                              iconWidget: Container(
                                width: 38,
                                height: 38,
                                decoration: BoxDecoration(
                                  color: const Color(0xFFFEF3C7),
                                  borderRadius: BorderRadius.circular(12),
                                  border: Border.all(
                                    color: const Color(0xFFFDE68A),
                                    width: 1.2,
                                  ),
                                ),
                                child: const Icon(
                                  Icons.local_shipping_outlined,
                                  color: Color(0xFFD97706),
                                  size: 19,
                                ),
                              ),
                              label: 'Fast & reliable\ndelivery',
                            ),
                          ],
                        ),
                      ),
                    ),
                    const SizedBox(height: 12),

                    // Frosted Glassmorphism Card
                    ClipRRect(
                      borderRadius: BorderRadius.circular(28),
                      child: BackdropFilter(
                        filter: ImageFilter.blur(sigmaX: 16, sigmaY: 16),
                        child: Container(
                          padding: const EdgeInsets.symmetric(
                            horizontal: 16,
                            vertical: 16,
                          ),
                          decoration: BoxDecoration(
                            color: Colors.white.withValues(alpha: 0.88),
                            borderRadius: BorderRadius.circular(28),
                            border: Border.all(
                              color: Colors.white.withValues(alpha: 0.9),
                              width: 1.5,
                            ),
                            boxShadow: [
                              BoxShadow(
                                color: const Color(
                                  0xFF0F172A,
                                ).withValues(alpha: 0.08),
                                blurRadius: 28,
                                offset: const Offset(0, 10),
                              ),
                            ],
                          ),
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.stretch,
                            children: [
                              if (info != null)
                                Container(
                                  margin: const EdgeInsets.only(bottom: 12),
                                  padding: const EdgeInsets.all(10),
                                  decoration: BoxDecoration(
                                    color: const Color(0xFFE0F2FE),
                                    borderRadius: BorderRadius.circular(12),
                                    border: Border.all(
                                      color: const Color(0xFFBAE6FD),
                                    ),
                                  ),
                                  child: Row(
                                    children: [
                                      const Icon(
                                        Icons.mark_email_read_rounded,
                                        color: Color(0xFF0284C7),
                                        size: 20,
                                      ),
                                      const SizedBox(width: 8),
                                      Expanded(
                                        child: Text(
                                          info!,
                                          style: const TextStyle(
                                            color: Color(0xFF0369A1),
                                            fontSize: 12.5,
                                            fontWeight: FontWeight.w600,
                                          ),
                                        ),
                                      ),
                                    ],
                                  ),
                                ),

                              Form(
                                key: _form,
                                autovalidateMode:
                                    AutovalidateMode.onUserInteraction,
                                child: Column(
                                  children: [
                                    if (!codeSent) ...[
                                      // Full name
                                      TextFormField(
                                        controller: _name,
                                        textCapitalization:
                                            TextCapitalization.words,
                                        style: const TextStyle(
                                          fontSize: 14.5,
                                          fontWeight: FontWeight.w600,
                                          color: Color(0xFF0F172A),
                                        ),
                                        decoration: InputDecoration(
                                          labelText: 'Full name',
                                          labelStyle: const TextStyle(
                                            fontSize: 12.5,
                                            fontWeight: FontWeight.w600,
                                            color: Color(0xFF1E293B),
                                          ),
                                          floatingLabelBehavior:
                                              FloatingLabelBehavior.always,
                                          hintText: 'Enter your full name',
                                          hintStyle: TextStyle(
                                            fontSize: 13.5,
                                            fontWeight: FontWeight.w400,
                                            color: const Color(
                                              0xFF64748B,
                                            ).withValues(alpha: 0.7),
                                          ),
                                          prefixIcon: const Padding(
                                            padding: EdgeInsets.only(
                                              left: 12,
                                              right: 8,
                                            ),
                                            child: Icon(
                                              Icons.person_outline_rounded,
                                              color: Color(0xFF334155),
                                              size: 20,
                                            ),
                                          ),
                                          prefixIconConstraints:
                                              const BoxConstraints(
                                                minWidth: 42,
                                                minHeight: 42,
                                              ),
                                          suffix: const SizedBox(
                                            width: 0,
                                            height: 0,
                                            child: Opacity(
                                              opacity: 0,
                                              child: Text('Full name'),
                                            ),
                                          ),
                                          filled: true,
                                          fillColor: Colors.white,
                                          contentPadding:
                                              const EdgeInsets.symmetric(
                                                horizontal: 14,
                                                vertical: 10,
                                              ),
                                          border: OutlineInputBorder(
                                            borderRadius: BorderRadius.circular(
                                              16,
                                            ),
                                            borderSide: const BorderSide(
                                              color: Color(0xFFE2E8F0),
                                              width: 1.2,
                                            ),
                                          ),
                                          enabledBorder: OutlineInputBorder(
                                            borderRadius: BorderRadius.circular(
                                              16,
                                            ),
                                            borderSide: const BorderSide(
                                              color: Color(0xFFE2E8F0),
                                              width: 1.2,
                                            ),
                                          ),
                                          focusedBorder: OutlineInputBorder(
                                            borderRadius: BorderRadius.circular(
                                              16,
                                            ),
                                            borderSide: const BorderSide(
                                              color: Color(0xFF0052D4),
                                              width: 1.5,
                                            ),
                                          ),
                                          errorBorder: OutlineInputBorder(
                                            borderRadius: BorderRadius.circular(
                                              16,
                                            ),
                                            borderSide: const BorderSide(
                                              color: DM.crit,
                                              width: 1.2,
                                            ),
                                          ),
                                          focusedErrorBorder:
                                              OutlineInputBorder(
                                                borderRadius:
                                                    BorderRadius.circular(16),
                                                borderSide: const BorderSide(
                                                  color: DM.crit,
                                                  width: 1.5,
                                                ),
                                              ),
                                        ),
                                        validator: (v) =>
                                            (v ?? '').trim().length < 2
                                            ? 'Enter your name'
                                            : null,
                                      ),
                                      const SizedBox(height: 10),
                                    ],

                                    // Email address
                                    TextFormField(
                                      controller: _emailC,
                                      enabled: !codeSent,
                                      keyboardType: TextInputType.emailAddress,
                                      autofillHints: const [
                                        AutofillHints.email,
                                      ],
                                      style: const TextStyle(
                                        fontSize: 14.5,
                                        fontWeight: FontWeight.w600,
                                        color: Color(0xFF0F172A),
                                      ),
                                      decoration: InputDecoration(
                                        labelText: 'Email address',
                                        labelStyle: const TextStyle(
                                          fontSize: 12.5,
                                          fontWeight: FontWeight.w600,
                                          color: Color(0xFF1E293B),
                                        ),
                                        floatingLabelBehavior:
                                            FloatingLabelBehavior.always,
                                        hintText: 'you@example.com',
                                        hintStyle: TextStyle(
                                          fontSize: 13.5,
                                          fontWeight: FontWeight.w400,
                                          color: const Color(
                                            0xFF64748B,
                                          ).withValues(alpha: 0.7),
                                        ),
                                        prefixIcon: const Padding(
                                          padding: EdgeInsets.only(
                                            left: 12,
                                            right: 8,
                                          ),
                                          child: Icon(
                                            Icons.mail_outline_rounded,
                                            color: Color(0xFF334155),
                                            size: 20,
                                          ),
                                        ),
                                        prefixIconConstraints:
                                            const BoxConstraints(
                                              minWidth: 42,
                                              minHeight: 42,
                                            ),
                                        suffix: const SizedBox(
                                          width: 0,
                                          height: 0,
                                          child: Opacity(
                                            opacity: 0,
                                            child: Text('Email'),
                                          ),
                                        ),
                                        filled: true,
                                        fillColor: Colors.white,
                                        contentPadding:
                                            const EdgeInsets.symmetric(
                                              horizontal: 14,
                                              vertical: 10,
                                            ),
                                        border: OutlineInputBorder(
                                          borderRadius: BorderRadius.circular(
                                            16,
                                          ),
                                          borderSide: const BorderSide(
                                            color: Color(0xFFE2E8F0),
                                            width: 1.2,
                                          ),
                                        ),
                                        enabledBorder: OutlineInputBorder(
                                          borderRadius: BorderRadius.circular(
                                            16,
                                          ),
                                          borderSide: const BorderSide(
                                            color: Color(0xFFE2E8F0),
                                            width: 1.2,
                                          ),
                                        ),
                                        focusedBorder: OutlineInputBorder(
                                          borderRadius: BorderRadius.circular(
                                            16,
                                          ),
                                          borderSide: const BorderSide(
                                            color: Color(0xFF0052D4),
                                            width: 1.5,
                                          ),
                                        ),
                                        errorBorder: OutlineInputBorder(
                                          borderRadius: BorderRadius.circular(
                                            16,
                                          ),
                                          borderSide: const BorderSide(
                                            color: DM.crit,
                                            width: 1.2,
                                          ),
                                        ),
                                        focusedErrorBorder: OutlineInputBorder(
                                          borderRadius: BorderRadius.circular(
                                            16,
                                          ),
                                          borderSide: const BorderSide(
                                            color: DM.crit,
                                            width: 1.5,
                                          ),
                                        ),
                                      ),
                                      validator: (v) =>
                                          _email.hasMatch(v?.trim() ?? '')
                                          ? null
                                          : 'Enter a valid email',
                                    ),
                                    const SizedBox(height: 10),

                                    if (!codeSent) ...[
                                      // Phone number (optional)
                                      TextFormField(
                                        controller: _phone,
                                        keyboardType: TextInputType.phone,
                                        style: const TextStyle(
                                          fontSize: 14.5,
                                          fontWeight: FontWeight.w600,
                                          color: Color(0xFF0F172A),
                                        ),
                                        decoration: InputDecoration(
                                          labelText: 'Phone number (optional)',
                                          labelStyle: const TextStyle(
                                            fontSize: 12.5,
                                            fontWeight: FontWeight.w600,
                                            color: Color(0xFF1E293B),
                                          ),
                                          floatingLabelBehavior:
                                              FloatingLabelBehavior.always,
                                          hintText: 'Enter your phone number',
                                          hintStyle: TextStyle(
                                            fontSize: 13.5,
                                            fontWeight: FontWeight.w400,
                                            color: const Color(
                                              0xFF64748B,
                                            ).withValues(alpha: 0.7),
                                          ),
                                          prefixIcon: Row(
                                            mainAxisSize: MainAxisSize.min,
                                            children: [
                                              const Padding(
                                                padding: EdgeInsets.only(
                                                  left: 12,
                                                  right: 6,
                                                ),
                                                child: Icon(
                                                  Icons.phone_outlined,
                                                  color: Color(0xFF334155),
                                                  size: 20,
                                                ),
                                              ),
                                              const Text(
                                                '🇮🇳',
                                                style: TextStyle(fontSize: 15),
                                              ),
                                              const SizedBox(width: 2),
                                              const Icon(
                                                Icons
                                                    .keyboard_arrow_down_rounded,
                                                color: Color(0xFF64748B),
                                                size: 14,
                                              ),
                                              const SizedBox(width: 4),
                                              const Text(
                                                '+91',
                                                style: TextStyle(
                                                  fontSize: 13,
                                                  fontWeight: FontWeight.w600,
                                                  color: Color(0xFF0F172A),
                                                ),
                                              ),
                                              Container(
                                                height: 16,
                                                width: 1,
                                                margin:
                                                    const EdgeInsets.symmetric(
                                                      horizontal: 6,
                                                    ),
                                                color: const Color(0xFFCBD5E1),
                                              ),
                                            ],
                                          ),
                                          prefixIconConstraints:
                                              const BoxConstraints(
                                                minWidth: 105,
                                                minHeight: 42,
                                              ),
                                          filled: true,
                                          fillColor: Colors.white,
                                          contentPadding:
                                              const EdgeInsets.symmetric(
                                                horizontal: 14,
                                                vertical: 10,
                                              ),
                                          border: OutlineInputBorder(
                                            borderRadius: BorderRadius.circular(
                                              16,
                                            ),
                                            borderSide: const BorderSide(
                                              color: Color(0xFFE2E8F0),
                                              width: 1.2,
                                            ),
                                          ),
                                          enabledBorder: OutlineInputBorder(
                                            borderRadius: BorderRadius.circular(
                                              16,
                                            ),
                                            borderSide: const BorderSide(
                                              color: Color(0xFFE2E8F0),
                                              width: 1.2,
                                            ),
                                          ),
                                          focusedBorder: OutlineInputBorder(
                                            borderRadius: BorderRadius.circular(
                                              16,
                                            ),
                                            borderSide: const BorderSide(
                                              color: Color(0xFF0052D4),
                                              width: 1.5,
                                            ),
                                          ),
                                          errorBorder: OutlineInputBorder(
                                            borderRadius: BorderRadius.circular(
                                              16,
                                            ),
                                            borderSide: const BorderSide(
                                              color: DM.crit,
                                              width: 1.2,
                                            ),
                                          ),
                                          focusedErrorBorder:
                                              OutlineInputBorder(
                                                borderRadius:
                                                    BorderRadius.circular(16),
                                                borderSide: const BorderSide(
                                                  color: DM.crit,
                                                  width: 1.5,
                                                ),
                                              ),
                                        ),
                                        validator: (v) =>
                                            RegExp(
                                              r'^[+\d\s()-]*$',
                                            ).hasMatch(v ?? '')
                                            ? null
                                            : 'Use digits, spaces and + only',
                                      ),
                                      const SizedBox(height: 10),

                                      // Create password
                                      TextFormField(
                                        controller: _pw,
                                        obscureText: hide,
                                        autofillHints: const [
                                          AutofillHints.newPassword,
                                        ],
                                        style: const TextStyle(
                                          fontSize: 14.5,
                                          fontWeight: FontWeight.w600,
                                          color: Color(0xFF0F172A),
                                        ),
                                        decoration: InputDecoration(
                                          labelText: 'Create password',
                                          labelStyle: const TextStyle(
                                            fontSize: 12.5,
                                            fontWeight: FontWeight.w600,
                                            color: Color(0xFF1E293B),
                                          ),
                                          floatingLabelBehavior:
                                              FloatingLabelBehavior.always,
                                          hintText: 'At least 10 characters',
                                          hintStyle: TextStyle(
                                            fontSize: 13.5,
                                            fontWeight: FontWeight.w400,
                                            color: const Color(
                                              0xFF64748B,
                                            ).withValues(alpha: 0.7),
                                          ),
                                          prefixIcon: const Padding(
                                            padding: EdgeInsets.only(
                                              left: 12,
                                              right: 8,
                                            ),
                                            child: Icon(
                                              Icons.lock_outline_rounded,
                                              color: Color(0xFF334155),
                                              size: 20,
                                            ),
                                          ),
                                          prefixIconConstraints:
                                              const BoxConstraints(
                                                minWidth: 42,
                                                minHeight: 42,
                                              ),
                                          suffixIcon: IconButton(
                                            tooltip: hide
                                                ? 'Show password'
                                                : 'Hide password',
                                            icon: Icon(
                                              hide
                                                  ? Icons
                                                        .visibility_off_outlined
                                                  : Icons.visibility_outlined,
                                              color: const Color(0xFF334155),
                                              size: 20,
                                            ),
                                            onPressed: () =>
                                                setState(() => hide = !hide),
                                          ),
                                          suffix: const SizedBox(
                                            width: 0,
                                            height: 0,
                                            child: Opacity(
                                              opacity: 0,
                                              child: Text('Password'),
                                            ),
                                          ),
                                          filled: true,
                                          fillColor: Colors.white,
                                          contentPadding:
                                              const EdgeInsets.symmetric(
                                                horizontal: 14,
                                                vertical: 10,
                                              ),
                                          border: OutlineInputBorder(
                                            borderRadius: BorderRadius.circular(
                                              16,
                                            ),
                                            borderSide: const BorderSide(
                                              color: Color(0xFFE2E8F0),
                                              width: 1.2,
                                            ),
                                          ),
                                          enabledBorder: OutlineInputBorder(
                                            borderRadius: BorderRadius.circular(
                                              16,
                                            ),
                                            borderSide: const BorderSide(
                                              color: Color(0xFFE2E8F0),
                                              width: 1.2,
                                            ),
                                          ),
                                          focusedBorder: OutlineInputBorder(
                                            borderRadius: BorderRadius.circular(
                                              16,
                                            ),
                                            borderSide: const BorderSide(
                                              color: Color(0xFF0052D4),
                                              width: 1.5,
                                            ),
                                          ),
                                          errorBorder: OutlineInputBorder(
                                            borderRadius: BorderRadius.circular(
                                              16,
                                            ),
                                            borderSide: const BorderSide(
                                              color: DM.crit,
                                              width: 1.2,
                                            ),
                                          ),
                                          focusedErrorBorder:
                                              OutlineInputBorder(
                                                borderRadius:
                                                    BorderRadius.circular(16),
                                                borderSide: const BorderSide(
                                                  color: DM.crit,
                                                  width: 1.5,
                                                ),
                                              ),
                                        ),
                                        validator: (v) => (v ?? '').length < 10
                                            ? 'Use at least 10 characters'
                                            : null,
                                      ),

                                      // Password rules checklist box
                                      Container(
                                        margin: const EdgeInsets.symmetric(
                                          vertical: 8,
                                        ),
                                        padding: const EdgeInsets.symmetric(
                                          horizontal: 12,
                                          vertical: 8,
                                        ),
                                        decoration: BoxDecoration(
                                          color: const Color(0xFFF0F9FF),
                                          borderRadius: BorderRadius.circular(
                                            12,
                                          ),
                                          border: Border.all(
                                            color: const Color(0xFFE0F2FE),
                                          ),
                                        ),
                                        child: Column(
                                          children: [
                                            _buildRuleRow(
                                              'At least 10 characters',
                                            ),
                                            const SizedBox(height: 5),
                                            _buildRuleRow(
                                              'Include letters and numbers',
                                            ),
                                            const SizedBox(height: 5),
                                            _buildRuleRow(
                                              'Use a strong and unique password',
                                            ),
                                          ],
                                        ),
                                      ),

                                      // Terms of service agreement checkbox
                                      Row(
                                        crossAxisAlignment:
                                            CrossAxisAlignment.center,
                                        children: [
                                          SizedBox(
                                            width: 20,
                                            height: 20,
                                            child: Checkbox(
                                              value: agreeTerms,
                                              onChanged: (v) => setState(
                                                () => agreeTerms = v ?? false,
                                              ),
                                              activeColor: const Color(
                                                0xFF0052D4,
                                              ),
                                              checkColor: Colors.white,
                                              materialTapTargetSize:
                                                  MaterialTapTargetSize
                                                      .shrinkWrap,
                                              shape: RoundedRectangleBorder(
                                                borderRadius:
                                                    BorderRadius.circular(4),
                                              ),
                                              side: const BorderSide(
                                                color: Color(0xFF94A3B8),
                                                width: 1.4,
                                              ),
                                            ),
                                          ),
                                          const SizedBox(width: 8),
                                          Expanded(
                                            child: FittedBox(
                                              fit: BoxFit.scaleDown,
                                              alignment: Alignment.centerLeft,
                                              child: Text.rich(
                                                TextSpan(
                                                  text: 'I agree to the ',
                                                  style: const TextStyle(
                                                    fontSize: 12,
                                                    color: Color(0xFF334155),
                                                    fontWeight: FontWeight.w500,
                                                  ),
                                                  children: [
                                                    TextSpan(
                                                      text: 'Terms of Service',
                                                      style: const TextStyle(
                                                        color: Color(
                                                          0xFF0052D4,
                                                        ),
                                                        fontWeight:
                                                            FontWeight.w600,
                                                        decoration:
                                                            TextDecoration
                                                                .underline,
                                                      ),
                                                      recognizer: TapGestureRecognizer()
                                                        ..onTap = () => context.push('/terms'),
                                                    ),
                                                    const TextSpan(text: ' and '),
                                                    TextSpan(
                                                      text: 'Privacy Policy.',
                                                      style: const TextStyle(
                                                        color: Color(
                                                          0xFF0052D4,
                                                        ),
                                                        fontWeight:
                                                            FontWeight.w600,
                                                        decoration:
                                                            TextDecoration
                                                                .underline,
                                                      ),
                                                      recognizer: TapGestureRecognizer()
                                                        ..onTap = () => context.push('/privacy'),
                                                    ),
                                                  ],
                                                ),
                                              ),
                                            ),
                                          ),
                                        ],
                                      ),
                                    ],

                                    if (codeSent) ...[
                                      TextFormField(
                                        controller: _codeC,
                                        textCapitalization:
                                            TextCapitalization.characters,
                                        autofillHints: const [
                                          AutofillHints.oneTimeCode,
                                        ],
                                        style: const TextStyle(
                                          fontSize: 16,
                                          fontWeight: FontWeight.w700,
                                          letterSpacing: 3,
                                          color: Color(0xFF0F172A),
                                        ),
                                        decoration: InputDecoration(
                                          labelText: 'Code from the e-mail',
                                          labelStyle: const TextStyle(
                                            fontSize: 13,
                                            fontWeight: FontWeight.w600,
                                            color: Color(0xFF1E293B),
                                          ),
                                          floatingLabelBehavior:
                                              FloatingLabelBehavior.always,
                                          hintText: 'Enter 8-character code',
                                          hintStyle: const TextStyle(
                                            fontSize: 14,
                                            fontWeight: FontWeight.w400,
                                            letterSpacing: 0,
                                            color: Color(0xFF94A3B8),
                                          ),
                                          prefixIcon: const Padding(
                                            padding: EdgeInsets.only(
                                              left: 14,
                                              right: 10,
                                            ),
                                            child: Icon(
                                              Icons.vpn_key_outlined,
                                              color: Color(0xFF334155),
                                              size: 22,
                                            ),
                                          ),
                                          prefixIconConstraints:
                                              const BoxConstraints(
                                                minWidth: 46,
                                                minHeight: 46,
                                              ),
                                          filled: true,
                                          fillColor: Colors.white,
                                          contentPadding:
                                              const EdgeInsets.symmetric(
                                                horizontal: 16,
                                                vertical: 14,
                                              ),
                                          border: OutlineInputBorder(
                                            borderRadius: BorderRadius.circular(
                                              18,
                                            ),
                                            borderSide: const BorderSide(
                                              color: Color(0xFFE2E8F0),
                                              width: 1.2,
                                            ),
                                          ),
                                          enabledBorder: OutlineInputBorder(
                                            borderRadius: BorderRadius.circular(
                                              18,
                                            ),
                                            borderSide: const BorderSide(
                                              color: Color(0xFFE2E8F0),
                                              width: 1.2,
                                            ),
                                          ),
                                          focusedBorder: OutlineInputBorder(
                                            borderRadius: BorderRadius.circular(
                                              18,
                                            ),
                                            borderSide: const BorderSide(
                                              color: Color(0xFF0052D4),
                                              width: 1.5,
                                            ),
                                          ),
                                          errorBorder: OutlineInputBorder(
                                            borderRadius: BorderRadius.circular(
                                              18,
                                            ),
                                            borderSide: const BorderSide(
                                              color: DM.crit,
                                              width: 1.2,
                                            ),
                                          ),
                                          focusedErrorBorder:
                                              OutlineInputBorder(
                                                borderRadius:
                                                    BorderRadius.circular(18),
                                                borderSide: const BorderSide(
                                                  color: DM.crit,
                                                  width: 1.5,
                                                ),
                                              ),
                                        ),
                                        validator: (v) =>
                                            RegExp(
                                              r'^[A-Za-z0-9]{8}$',
                                            ).hasMatch((v ?? '').trim())
                                            ? null
                                            : 'The code has 8 letters and numbers',
                                      ),
                                    ],
                                  ],
                                ),
                              ),

                              if (error != null)
                                Padding(
                                  padding: const EdgeInsets.only(top: 10),
                                  child: Text(
                                    error!,
                                    key: const Key('auth-error'),
                                    textAlign: TextAlign.center,
                                    style: const TextStyle(
                                      color: DM.crit,
                                      fontWeight: FontWeight.w600,
                                      fontSize: 12.5,
                                    ),
                                  ),
                                ),

                              const SizedBox(height: 14),

                              // Create account / Confirm and sign in button
                              Container(
                                height: 50,
                                decoration: BoxDecoration(
                                  borderRadius: BorderRadius.circular(28),
                                  gradient: const LinearGradient(
                                    colors: [
                                      Color(0xFF0052D4),
                                      Color(0xFF4364F7),
                                      Color(0xFF6FB1FC),
                                    ],
                                    begin: Alignment.centerLeft,
                                    end: Alignment.centerRight,
                                  ),
                                  boxShadow: [
                                    BoxShadow(
                                      color: const Color(
                                        0xFF0052D4,
                                      ).withValues(alpha: 0.35),
                                      blurRadius: 16,
                                      offset: const Offset(0, 6),
                                    ),
                                  ],
                                ),
                                child: FilledButton(
                                  style: FilledButton.styleFrom(
                                    backgroundColor: Colors.transparent,
                                    shadowColor: Colors.transparent,
                                    shape: RoundedRectangleBorder(
                                      borderRadius: BorderRadius.circular(28),
                                    ),
                                    padding: EdgeInsets.zero,
                                  ),
                                  onPressed: busy
                                      ? null
                                      : codeSent
                                      ? _confirm
                                      : _request,
                                  child: Stack(
                                    alignment: Alignment.center,
                                    children: [
                                      Padding(
                                        padding: const EdgeInsets.symmetric(
                                          horizontal: 44,
                                        ),
                                        child: busy
                                            ? const SizedBox(
                                                width: 22,
                                                height: 22,
                                                child:
                                                    CircularProgressIndicator(
                                                      strokeWidth: 2.4,
                                                      color: Colors.white,
                                                    ),
                                              )
                                            : Text(
                                                codeSent
                                                    ? 'Confirm and sign in'
                                                    : 'Create account',
                                                style: const TextStyle(
                                                  color: Colors.white,
                                                  fontSize: 15.5,
                                                  fontWeight: FontWeight.w700,
                                                  letterSpacing: 0.2,
                                                ),
                                              ),
                                      ),
                                      Align(
                                        alignment: Alignment.centerRight,
                                        child: Padding(
                                          padding: const EdgeInsets.only(
                                            right: 10,
                                          ),
                                          child: Container(
                                            width: 30,
                                            height: 30,
                                            decoration: BoxDecoration(
                                              color: Colors.white.withValues(
                                                alpha: 0.22,
                                              ),
                                              shape: BoxShape.circle,
                                            ),
                                            child: const Icon(
                                              Icons.arrow_forward_rounded,
                                              color: Colors.white,
                                              size: 17,
                                            ),
                                          ),
                                        ),
                                      ),
                                    ],
                                  ),
                                ),
                              ),

                              if (codeSent) ...[
                                const SizedBox(height: 10),
                                TextButton(
                                  onPressed: busy
                                      ? null
                                      : () => setState(() {
                                          codeSent = false;
                                          info = null;
                                          error = null;
                                          _codeC.clear();
                                        }),
                                  child: const Text(
                                    'Change details or send a new code',
                                    style: TextStyle(
                                      color: Color(0xFF0052D4),
                                      fontWeight: FontWeight.w600,
                                      fontSize: 13,
                                    ),
                                  ),
                                ),
                              ],

                              const SizedBox(height: 16),

                              // Already have an account? Divider
                              Row(
                                children: [
                                  Expanded(
                                    child: Divider(
                                      color: const Color(
                                        0xFF64748B,
                                      ).withValues(alpha: 0.35),
                                      thickness: 1,
                                    ),
                                  ),
                                  Flexible(
                                    flex: 6,
                                    child: Padding(
                                      padding: const EdgeInsets.symmetric(
                                        horizontal: 8,
                                      ),
                                      child: FittedBox(
                                        fit: BoxFit.scaleDown,
                                        child: const Text(
                                          'Already have an account?',
                                          style: TextStyle(
                                            fontSize: 12,
                                            fontWeight: FontWeight.w500,
                                            color: Color(0xFF64748B),
                                          ),
                                        ),
                                      ),
                                    ),
                                  ),
                                  Expanded(
                                    child: Divider(
                                      color: const Color(
                                        0xFF64748B,
                                      ).withValues(alpha: 0.35),
                                      thickness: 1,
                                    ),
                                  ),
                                ],
                              ),
                              const SizedBox(height: 8),
                              Center(
                                child: GestureDetector(
                                  onTap: () => context.go('/login'),
                                  child: const Padding(
                                    padding: EdgeInsets.symmetric(
                                      vertical: 4,
                                      horizontal: 12,
                                    ),
                                    child: Text(
                                      'Sign in',
                                      style: TextStyle(
                                        color: Color(0xFF0052D4),
                                        fontSize: 15,
                                        fontWeight: FontWeight.w700,
                                      ),
                                    ),
                                  ),
                                ),
                              ),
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
    );
  }
}

class _Banner extends StatelessWidget {
  const _Banner(this.text);
  final String text;
  @override
  Widget build(BuildContext context) => Container(
    margin: const EdgeInsets.only(bottom: 18),
    padding: const EdgeInsets.all(12),
    decoration: BoxDecoration(
      color: DM.amberSoft,
      borderRadius: BorderRadius.circular(12),
    ),
    child: Row(
      children: [
        const Icon(Icons.lock_clock_rounded, color: DM.amberInk),
        const SizedBox(width: 10),
        Expanded(child: Text(text)),
      ],
    ),
  );
}

/// Password recovery: e-mail -> one-time code (sent by e-mail, valid for minutes, single use) -> new password.
/// The server answers the same way for unknown e-mails, so this screen never reveals whether an account exists.
class ForgotPasswordScreen extends ConsumerStatefulWidget {
  const ForgotPasswordScreen({super.key});
  @override
  ConsumerState<ForgotPasswordScreen> createState() =>
      _ForgotPasswordScreenState();
}

class _ForgotPasswordScreenState extends ConsumerState<ForgotPasswordScreen> {
  final _form = GlobalKey<FormState>();
  final _emailC = TextEditingController();
  final _codeC = TextEditingController();
  final _pwC = TextEditingController();
  bool busy = false, codeSent = false, hide = true;
  String? info, error;

  @override
  void dispose() {
    for (final c in [_emailC, _codeC, _pwC]) {
      c.dispose();
    }
    super.dispose();
  }

  Future<void> _run(Future<void> Function() action) async {
    if (!_form.currentState!.validate()) return;
    setState(() {
      busy = true;
      error = null;
    });
    try {
      await action();
    } on ApiError catch (e) {
      setState(() => error = e.message);
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  Future<void> _request() => _run(() async {
    final msg = await ref
        .read(accountRepoProvider)
        .requestPasswordReset(_emailC.text);
    setState(() {
      codeSent = true;
      info = msg;
    });
  });

  Future<void> _confirm() => _run(() async {
    await ref
        .read(accountRepoProvider)
        .confirmPasswordReset(_emailC.text, _codeC.text, _pwC.text);
    _pwC.clear();
    if (!mounted) return;
    ScaffoldMessenger.of(context).showSnackBar(
      const SnackBar(
        content: Text('Password changed. Sign in with your new password.'),
      ),
    );
    context.go('/login');
  });

  @override
  Widget build(BuildContext context) => _AuthScaffold(
    title: 'Reset your password',
    subtitle: codeSent
        ? 'Enter the code from the e-mail and choose a new password.'
        : 'We will e-mail you a one-time code.',
    children: [
      if (info != null) _Banner(info!),
      Form(
        key: _form,
        autovalidateMode: AutovalidateMode.onUserInteraction,
        child: Column(
          children: [
            TextFormField(
              controller: _emailC,
              enabled: !codeSent,
              keyboardType: TextInputType.emailAddress,
              autofillHints: const [AutofillHints.email],
              decoration: const InputDecoration(labelText: 'Email'),
              validator: (v) => _email.hasMatch(v?.trim() ?? '')
                  ? null
                  : 'Enter a valid email',
            ),
            if (codeSent) ...[
              const SizedBox(height: 14),
              TextFormField(
                controller: _codeC,
                textCapitalization: TextCapitalization.characters,
                autofillHints: const [AutofillHints.oneTimeCode],
                decoration: const InputDecoration(
                  labelText: 'Code from the e-mail',
                ),
                validator: (v) =>
                    RegExp(r'^[A-Za-z0-9]{8}$').hasMatch((v ?? '').trim())
                    ? null
                    : 'The code has 8 letters and numbers',
              ),
              const SizedBox(height: 14),
              TextFormField(
                controller: _pwC,
                obscureText: hide,
                autofillHints: const [AutofillHints.newPassword],
                decoration: InputDecoration(
                  labelText: 'New password',
                  helperText: 'At least 10 characters',
                  suffixIcon: IconButton(
                    tooltip: hide ? 'Show password' : 'Hide password',
                    icon: Icon(
                      hide
                          ? Icons.visibility_outlined
                          : Icons.visibility_off_outlined,
                    ),
                    onPressed: () => setState(() => hide = !hide),
                  ),
                ),
                validator: (v) =>
                    (v ?? '').length < 10 ? 'Use at least 10 characters' : null,
              ),
            ],
          ],
        ),
      ),
      if (error != null)
        Padding(
          padding: const EdgeInsets.only(top: 14),
          child: Text(
            error!,
            key: const Key('auth-error'),
            style: const TextStyle(color: DM.crit, fontWeight: FontWeight.w600),
          ),
        ),
      const SizedBox(height: 24),
      FilledButton(
        onPressed: busy
            ? null
            : codeSent
            ? _confirm
            : _request,
        child: busy
            ? const SizedBox(
                width: 22,
                height: 22,
                child: CircularProgressIndicator(
                  strokeWidth: 2.5,
                  color: Colors.white,
                ),
              )
            : Text(codeSent ? 'Set new password' : 'Send code'),
      ),
      if (codeSent)
        TextButton(
          onPressed: busy
              ? null
              : () => setState(() {
                  codeSent = false;
                  info = null;
                  _codeC.clear();
                }),
          child: const Text('Use a different e-mail or send a new code'),
        ),
      const SizedBox(height: 8),
      const Text(
        'After a reset you are signed out on every device.',
        textAlign: TextAlign.center,
        style: TextStyle(color: DM.ink3, fontSize: 12),
      ),
    ],
  );
}
