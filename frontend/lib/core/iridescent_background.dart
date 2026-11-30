import 'package:flutter/material.dart';
import 'iridescent_image_data.dart';

/// 3D iridescent bubble, pearl, and liquid aurora background.
/// Uses pre-decoded wallpaper bytes to ensure instant, photorealistic
/// rendering across all devices, emulators, and hot-reload cycles.
class IridescentBackground extends StatelessWidget {
  const IridescentBackground({super.key});

  @override
  Widget build(BuildContext context) {
    return Stack(
      fit: StackFit.expand,
      children: [
        // 1. Photorealistic 3D iridescent bubble wallpaper
        Positioned.fill(
          child: Image.memory(
            kIridescentBgBytes,
            fit: BoxFit.cover,
            gaplessPlayback: true,
            errorBuilder: (_, _, _) => const CustomPaint(
              painter: _IridescentCanvasPainter(),
            ),
          ),
        ),
        // 2. Subtle glass wash overlay for luminous depth
        Positioned.fill(
          child: Container(
            color: Colors.white.withValues(alpha: 0.05),
          ),
        ),
      ],
    );
  }
}

class _IridescentCanvasPainter extends CustomPainter {
  const _IridescentCanvasPainter();

  @override
  void paint(Canvas canvas, Size size) {
    final w = size.width;
    final h = size.height;

    // 1. Base Aurora Sky Gradient
    final baseRect = Rect.fromLTWH(0, 0, w, h);
    final basePaint = Paint()
      ..shader = const LinearGradient(
        begin: Alignment.topLeft,
        end: Alignment.bottomRight,
        colors: [
          Color(0xFFD6E8FC), // Soft powder blue
          Color(0xFFE9F0FE), // Icy sky
          Color(0xFFF5EDFD), // Pale lilac
          Color(0xFFFDEAEF), // Blush rose
          Color(0xFFEFF6FF), // Ethereal cloud
        ],
        stops: [0.0, 0.28, 0.55, 0.80, 1.0],
      ).createShader(baseRect);
    canvas.drawRect(baseRect, basePaint);

    // 2. Sweeping Holographic Liquid Aurora Waves
    _drawLiquidRibbon(
      canvas,
      start: Offset(-w * 0.2, h * 0.15),
      cp1: Offset(w * 0.35, h * 0.05),
      cp2: Offset(w * 0.65, h * 0.35),
      end: Offset(w * 1.2, h * 0.28),
      thickness: h * 0.26,
      colors: [
        const Color(0xFF38BDF8).withValues(alpha: 0.45), // electric cyan
        const Color(0xFFC084FC).withValues(alpha: 0.40), // vibrant purple
        const Color(0xFFF472B6).withValues(alpha: 0.35), // rose pink
        const Color(0xFFFBBF24).withValues(alpha: 0.30), // gold
      ],
    );

    _drawLiquidRibbon(
      canvas,
      start: Offset(-w * 0.1, h * 0.48),
      cp1: Offset(w * 0.30, h * 0.65),
      cp2: Offset(w * 0.75, h * 0.45),
      end: Offset(w * 1.15, h * 0.70),
      thickness: h * 0.32,
      colors: [
        const Color(0xFFA855F7).withValues(alpha: 0.38), // violet
        const Color(0xFFFB7185).withValues(alpha: 0.42), // coral rose
        const Color(0xFFFBBF24).withValues(alpha: 0.35), // warm amber
        const Color(0xFF38BDF8).withValues(alpha: 0.30), // cyan
      ],
    );

    _drawLiquidRibbon(
      canvas,
      start: Offset(w * 0.1, h * 0.78),
      cp1: Offset(w * 0.55, h * 0.88),
      cp2: Offset(w * 0.85, h * 0.75),
      end: Offset(w * 1.25, h * 0.95),
      thickness: h * 0.28,
      colors: [
        const Color(0xFF2DD4BF).withValues(alpha: 0.40), // mint
        const Color(0xFF38BDF8).withValues(alpha: 0.35), // sky blue
        const Color(0xFFC084FC).withValues(alpha: 0.30), // lavender
      ],
    );

    // 3. 3D Floating Soap Bubbles with Rainbow Rims & Specular Highlights
    // Top-left bubble
    _drawSoapBubble(
      canvas,
      center: Offset(w * 0.18, h * 0.14),
      radius: w * 0.11,
      glowColor: const Color(0xFF38BDF8),
    );

    // Top-right small bubble
    _drawSoapBubble(
      canvas,
      center: Offset(w * 0.88, h * 0.14),
      radius: w * 0.065,
      glowColor: const Color(0xFFC084FC),
    );

    // Large middle-right soap bubble
    _drawSoapBubble(
      canvas,
      center: Offset(w * 0.82, h * 0.44),
      radius: w * 0.13,
      glowColor: const Color(0xFFF472B6),
    );

    // Huge bottom-left bubble
    _drawSoapBubble(
      canvas,
      center: Offset(w * 0.22, h * 0.82),
      radius: w * 0.18,
      glowColor: const Color(0xFF38BDF8),
    );

    // Bottom-right bubble
    _drawSoapBubble(
      canvas,
      center: Offset(w * 0.76, h * 0.71),
      radius: w * 0.13,
      glowColor: const Color(0xFFFBBF24),
    );

    // 4. 3D Solid Lustrous Pearls
    // Pearl on middle right
    _drawPearl(
      canvas,
      center: Offset(w * 0.84, h * 0.34),
      radius: w * 0.082,
    );

    // Small pearl on middle left
    _drawPearl(
      canvas,
      center: Offset(w * 0.12, h * 0.42),
      radius: w * 0.058,
    );

    // Small pearl at bottom center
    _drawPearl(
      canvas,
      center: Offset(w * 0.47, h * 0.86),
      radius: w * 0.066,
    );

    // 5. Specular Starburst Sparkles
    _drawSparkle(canvas, Offset(w * 0.65, h * 0.18), 12);
    _drawSparkle(canvas, Offset(w * 0.35, h * 0.52), 10);
    _drawSparkle(canvas, Offset(w * 0.78, h * 0.80), 14);
    _drawSparkle(canvas, Offset(w * 0.08, h * 0.68), 9);
  }

  void _drawLiquidRibbon(
    Canvas canvas, {
    required Offset start,
    required Offset cp1,
    required Offset cp2,
    required Offset end,
    required double thickness,
    required List<Color> colors,
  }) {
    final path = Path()
      ..moveTo(start.dx, start.dy)
      ..cubicTo(cp1.dx, cp1.dy, cp2.dx, cp2.dy, end.dx, end.dy)
      ..lineTo(end.dx, end.dy + thickness)
      ..cubicTo(cp2.dx, cp2.dy + thickness, cp1.dx, cp1.dy + thickness, start.dx, start.dy + thickness)
      ..close();

    final paint = Paint()
      ..shader = LinearGradient(
        begin: Alignment.topLeft,
        end: Alignment.bottomRight,
        colors: colors,
      ).createShader(path.getBounds())
      ..maskFilter = const MaskFilter.blur(BlurStyle.normal, 28);

    canvas.drawPath(path, paint);

    // White specular sheen line along ribbon crest
    final crestPath = Path()
      ..moveTo(start.dx, start.dy)
      ..cubicTo(cp1.dx, cp1.dy, cp2.dx, cp2.dy, end.dx, end.dy);

    final crestPaint = Paint()
      ..style = PaintingStyle.stroke
      ..strokeWidth = 3.5
      ..shader = LinearGradient(
        colors: [
          Colors.white.withValues(alpha: 0.0),
          Colors.white.withValues(alpha: 0.75),
          Colors.white.withValues(alpha: 0.15),
          Colors.white.withValues(alpha: 0.80),
          Colors.white.withValues(alpha: 0.0),
        ],
      ).createShader(crestPath.getBounds())
      ..maskFilter = const MaskFilter.blur(BlurStyle.normal, 5);

    canvas.drawPath(crestPath, crestPaint);
  }

  void _drawSoapBubble(
    Canvas canvas, {
    required Offset center,
    required double radius,
    required Color glowColor,
  }) {
    // 1. Soft ambient outer glow
    canvas.drawCircle(
      center,
      radius * 1.15,
      Paint()
        ..color = glowColor.withValues(alpha: 0.18)
        ..maskFilter = const MaskFilter.blur(BlurStyle.normal, 16),
    );

    // 2. Translucent rainbow sphere body
    final rimPaint = Paint()
      ..shader = RadialGradient(
        center: const Alignment(-0.15, -0.15),
        radius: 1.0,
        colors: [
          Colors.white.withValues(alpha: 0.06),
          const Color(0xFF67E8F9).withValues(alpha: 0.28), // cyan
          const Color(0xFFC084FC).withValues(alpha: 0.35), // purple
          const Color(0xFFF472B6).withValues(alpha: 0.38), // pink
          const Color(0xFFFDE047).withValues(alpha: 0.32), // yellow
          Colors.white.withValues(alpha: 0.85),             // brilliant rim
        ],
        stops: const [0.0, 0.50, 0.72, 0.86, 0.94, 1.0],
      ).createShader(Rect.fromCircle(center: center, radius: radius));
    canvas.drawCircle(center, radius, rimPaint);

    // 3. Primary Specular Gloss Highlight (top-left)
    final specCenter = Offset(center.dx - radius * 0.35, center.dy - radius * 0.35);
    final specRadius = radius * 0.42;
    final specPaint = Paint()
      ..shader = RadialGradient(
        colors: [
          Colors.white.withValues(alpha: 0.95),
          Colors.white.withValues(alpha: 0.45),
          Colors.white.withValues(alpha: 0.0),
        ],
        stops: const [0.0, 0.45, 1.0],
      ).createShader(Rect.fromCircle(center: specCenter, radius: specRadius));
    canvas.drawCircle(specCenter, specRadius, specPaint);

    // 4. Secondary Caustic Reflection (bottom-right)
    final causticCenter = Offset(center.dx + radius * 0.32, center.dy + radius * 0.32);
    final causticRadius = radius * 0.36;
    final causticPaint = Paint()
      ..shader = RadialGradient(
        colors: [
          const Color(0xFFFDE68A).withValues(alpha: 0.50), // amber glow
          const Color(0xFFF472B6).withValues(alpha: 0.30),
          Colors.transparent,
        ],
        stops: const [0.0, 0.50, 1.0],
      ).createShader(Rect.fromCircle(center: causticCenter, radius: causticRadius));
    canvas.drawCircle(causticCenter, causticRadius, causticPaint);

    // 5. Crisp iridescent rainbow glass rim ring
    final strokePaint = Paint()
      ..style = PaintingStyle.stroke
      ..strokeWidth = 1.4
      ..shader = SweepGradient(
        center: Alignment.center,
        colors: [
          Colors.white.withValues(alpha: 0.95),
          const Color(0xFF38BDF8).withValues(alpha: 0.70),
          const Color(0xFFE879F9).withValues(alpha: 0.75),
          const Color(0xFFFDE047).withValues(alpha: 0.70),
          Colors.white.withValues(alpha: 0.95),
        ],
      ).createShader(Rect.fromCircle(center: center, radius: radius));
    canvas.drawCircle(center, radius, strokePaint);
  }

  void _drawPearl(
    Canvas canvas, {
    required Offset center,
    required double radius,
  }) {
    // 1. Soft spherical drop shadow
    canvas.drawCircle(
      Offset(center.dx + 3, center.dy + 6),
      radius,
      Paint()
        ..color = const Color(0xFF0F172A).withValues(alpha: 0.12)
        ..maskFilter = const MaskFilter.blur(BlurStyle.normal, 10),
    );

    // 2. 3D Spherical lustrous pearl gradient
    final pearlPaint = Paint()
      ..shader = RadialGradient(
        center: const Alignment(-0.35, -0.35),
        radius: 0.92,
        colors: const [
          Colors.white,
          Color(0xFFF8FAFC),
          Color(0xFFE2E8F0),
          Color(0xFFCBD5E1),
          Color(0xFF94A3B8),
        ],
        stops: const [0.0, 0.35, 0.65, 0.88, 1.0],
      ).createShader(Rect.fromCircle(center: center, radius: radius));
    canvas.drawCircle(center, radius, pearlPaint);

    // 3. Delicate pink/cyan iridescence sheen ring
    final sheenPaint = Paint()
      ..shader = RadialGradient(
        center: const Alignment(0.1, 0.1),
        radius: 0.85,
        colors: [
          Colors.transparent,
          const Color(0xFFF472B6).withValues(alpha: 0.15),
          const Color(0xFF38BDF8).withValues(alpha: 0.20),
          Colors.transparent,
        ],
        stops: const [0.0, 0.6, 0.85, 1.0],
      ).createShader(Rect.fromCircle(center: center, radius: radius));
    canvas.drawCircle(center, radius, sheenPaint);

    // 4. Brilliant specular shine point
    final specPos = Offset(center.dx - radius * 0.35, center.dy - radius * 0.35);
    canvas.drawCircle(
      specPos,
      radius * 0.24,
      Paint()..color = Colors.white.withValues(alpha: 0.98),
    );
  }

  void _drawSparkle(Canvas canvas, Offset center, double size) {
    final path = Path()
      ..moveTo(center.dx, center.dy - size)
      ..quadraticBezierTo(center.dx, center.dy, center.dx + size, center.dy)
      ..quadraticBezierTo(center.dx, center.dy, center.dx, center.dy + size)
      ..quadraticBezierTo(center.dx, center.dy, center.dx - size, center.dy)
      ..quadraticBezierTo(center.dx, center.dy, center.dx, center.dy - size)
      ..close();

    // Glow
    canvas.drawPath(
      path,
      Paint()
        ..color = Colors.white.withValues(alpha: 0.40)
        ..maskFilter = const MaskFilter.blur(BlurStyle.normal, 4),
    );

    // Core
    canvas.drawPath(
      path,
      Paint()..color = Colors.white.withValues(alpha: 0.95),
    );
  }

  @override
  bool shouldRepaint(covariant CustomPainter oldDelegate) => false;
}
