import 'dart:math';

final _rng = Random.secure();

/// Idempotency key for one user action (order, payment, membership, return). 128 random bits, hex.
/// Create it when the action starts and reuse it for every retry of that same action.
String newIdempotencyKey(String prefix) =>
    '$prefix-${List.generate(16, (_) => _rng.nextInt(256).toRadixString(16).padLeft(2, '0')).join()}';
