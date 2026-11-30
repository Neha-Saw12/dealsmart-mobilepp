import 'package:flutter/material.dart';

/// DealsMart brand tokens (same palette as the admin app: logo amber + sky / cyan blue, deep navy text).
class DM {
  static const amber = Color(0xFFF0AA2A);
  static const amberInk = Color(0xFF94600A); // amber text that passes AA on white
  static const amberSoft = Color(0xFFFFF5E0);
  static const blue = Color(0xFF1A72B5);
  static const sky = Color(0xFF3AA0E6);
  static const cyan = Color(0xFF22C3E6);
  static const blueSoft = Color(0xFFE8F3FC);
  static const navy = Color(0xFF0E2340);
  static const ink2 = Color(0xFF475569);
  static const ink3 = Color(0xFF64748B);
  static const line = Color(0xFFE6ECF2);
  static const canvas = Color(0xFFF7FAFD);
  static const ok = Color(0xFF0F7B55);
  static const okSoft = Color(0xFFE7F6F0);
  static const crit = Color(0xFFC0362C);
  static const critSoft = Color(0xFFFDECEA);

  static const radius = 18.0;
  static const heroGradient = LinearGradient(colors: [blue, sky, cyan], begin: Alignment.topLeft, end: Alignment.bottomRight);
  static const warmGradient = LinearGradient(colors: [Color(0xFFFFE3A8), amber], begin: Alignment.topLeft, end: Alignment.bottomRight);

  static ThemeData theme() {
    final base = ThemeData(
      useMaterial3: true,
      colorScheme: ColorScheme.fromSeed(seedColor: blue, primary: blue, secondary: amber, surface: Colors.white),
      scaffoldBackgroundColor: canvas,
      splashFactory: InkSparkle.splashFactory,
    );
    final text = base.textTheme.apply(bodyColor: navy, displayColor: navy);
    return base.copyWith(
      textTheme: text.copyWith(
        headlineMedium: text.headlineMedium?.copyWith(fontWeight: FontWeight.w800, letterSpacing: -0.6),
        headlineSmall: text.headlineSmall?.copyWith(fontWeight: FontWeight.w800, letterSpacing: -0.4),
        titleLarge: text.titleLarge?.copyWith(fontWeight: FontWeight.w800, letterSpacing: -0.3),
        titleMedium: text.titleMedium?.copyWith(fontWeight: FontWeight.w700),
      ),
      appBarTheme: const AppBarTheme(backgroundColor: canvas, foregroundColor: navy, elevation: 0, scrolledUnderElevation: 0,
          centerTitle: false, titleTextStyle: TextStyle(color: navy, fontSize: 20, fontWeight: FontWeight.w800)),
      filledButtonTheme: FilledButtonThemeData(style: FilledButton.styleFrom(backgroundColor: blue, foregroundColor: Colors.white,
          minimumSize: const Size.fromHeight(52), shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(14)),
          textStyle: const TextStyle(fontWeight: FontWeight.w700, fontSize: 16))),
      outlinedButtonTheme: OutlinedButtonThemeData(style: OutlinedButton.styleFrom(foregroundColor: blue, minimumSize: const Size.fromHeight(48),
          side: const BorderSide(color: line), shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(14)))),
      inputDecorationTheme: InputDecorationTheme(
        filled: true, fillColor: Colors.white,
        border: OutlineInputBorder(borderRadius: BorderRadius.circular(14), borderSide: const BorderSide(color: line)),
        enabledBorder: OutlineInputBorder(borderRadius: BorderRadius.circular(14), borderSide: const BorderSide(color: line)),
        focusedBorder: OutlineInputBorder(borderRadius: BorderRadius.circular(14), borderSide: const BorderSide(color: sky, width: 2)),
      ),
      navigationBarTheme: NavigationBarThemeData(
        backgroundColor: Colors.white,
        elevation: 8,
        shadowColor: Colors.black.withValues(alpha: 0.08),
        indicatorColor: const Color(0xFFFFE4E6),
        iconTheme: WidgetStateProperty.resolveWith((states) {
          if (states.contains(WidgetState.selected)) {
            return const IconThemeData(color: Color(0xFFE11D48), size: 24);
          }
          return const IconThemeData(color: Color(0xFF475569), size: 24);
        }),
        labelTextStyle: WidgetStateProperty.resolveWith((states) {
          if (states.contains(WidgetState.selected)) {
            return const TextStyle(fontSize: 11, fontWeight: FontWeight.w700, color: Color(0xFFE11D48));
          }
          return const TextStyle(fontSize: 11, fontWeight: FontWeight.w500, color: Color(0xFF64748B));
        }),
      ),
      pageTransitionsTheme: const PageTransitionsTheme(builders: {
        TargetPlatform.android: CupertinoPageTransitionsBuilder(),
        TargetPlatform.iOS: CupertinoPageTransitionsBuilder(),
      }),
    );
  }
}
