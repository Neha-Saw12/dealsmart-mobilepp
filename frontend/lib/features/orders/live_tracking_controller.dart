import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:math';

import 'package:flutter/foundation.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../core/api.dart';
import '../../core/commerce_models.dart';
import '../../core/commerce_repositories.dart';
import '../../core/config.dart';
import '../../core/providers.dart';
import 'tracking_models.dart';

/// Abstract source for the tracking stream and snapshots. Allows deterministic mocking in tests.
abstract class TrackingStreamSource {
  Stream<SSEEvent> openStream(int orderId, String token);
  Future<OrderDeliveryView?> getSnapshot(int orderId);
}

/// Standard production implementation connecting to DealsMart's FastAPI backend over HTTP/SSE.
class HttpTrackingStreamSource implements TrackingStreamSource {
  HttpTrackingStreamSource({required this.config, required this.orderRepo});

  final AppConfig config;
  final OrderRepository orderRepo;

  @override
  Future<OrderDeliveryView?> getSnapshot(int orderId) => orderRepo.delivery(orderId);

  @override
  Stream<SSEEvent> openStream(int orderId, String token) async* {
    final client = HttpClient();
    client.connectionTimeout = const Duration(seconds: 10);
    try {
      final uri = Uri.parse('${config.apiBaseUrl}/api/v1/customer/orders/$orderId/tracking/stream');
      final request = await client.getUrl(uri);
      request.headers.set('Authorization', 'Bearer $token');
      request.headers.set('Accept', 'text/event-stream');
      request.headers.set('Cache-Control', 'no-cache');
      final response = await request.close();

      if (response.statusCode == 401) {
        throw const ApiError('Session expired', status: 401, kind: ApiErrorKind.unauthorized);
      }
      if (response.statusCode == 404) {
        throw const ApiError('Delivery tracking not found', status: 404);
      }
      if (response.statusCode == 429) {
        throw const ApiError('Too many tracking connections', status: 429);
      }
      if (response.statusCode != 200) {
        throw ApiError('Tracking stream failed (${response.statusCode})', status: response.statusCode);
      }

      final parser = SSEParser();
      await for (final line in response.transform(utf8.decoder).transform(const LineSplitter())) {
        for (final event in parser.processLine(line)) {
          yield event;
        }
      }
    } finally {
      client.close(force: true);
    }
  }
}

final trackingStreamSourceProvider = Provider<TrackingStreamSource>((ref) {
  final config = ref.watch(configProvider);
  final orderRepo = ref.watch(orderRepoProvider);
  return HttpTrackingStreamSource(config: config, orderRepo: orderRepo);
});

class LiveTrackingController extends StateNotifier<LiveTrackingState> {
  LiveTrackingController({
    required this.orderId,
    required this.source,
    required this.tokenStore,
    this.onUnauthorized,
  }) : super(const LiveTrackingState()) {
    init();
  }

  final int orderId;
  final TrackingStreamSource source;
  final TokenStore tokenStore;
  final VoidCallback? onUnauthorized;

  StreamSubscription<SSEEvent>? _sub;
  Timer? _reconnectTimer;
  bool _disposed = false;
  int _retryDelayMs = 3000;

  Future<void> init() async {
    state = state.copyWith(status: TrackingConnectionStatus.connecting);
    try {
      final snap = await source.getSnapshot(orderId);
      if (_disposed) return;
      if (snap != null) {
        state = state.copyWith(
          delivery: snap,
          lastRecordedAt: snap.locationAt,
          status: snap.isTerminal ? TrackingConnectionStatus.terminal : TrackingConnectionStatus.connecting,
        );
        if (snap.isTerminal) return;
      }
    } catch (_) {
      // Snapshot failure is non-fatal: SSE connection will attempt full sync
    }

    if (!_disposed && !state.isTerminal) {
      _connectStream();
    }
  }

  Future<void> _connectStream() async {
    if (_disposed || state.isTerminal) return;

    final token = await tokenStore.read();
    if (token == null) {
      state = state.copyWith(
        status: TrackingConnectionStatus.unauthorized,
        errorMessage: 'Authentication required',
      );
      onUnauthorized?.call();
      return;
    }

    await _sub?.cancel();

    try {
      _sub = source.openStream(orderId, token).listen(
        _handleEvent,
        onError: _handleError,
        onDone: _handleDone,
        cancelOnError: true,
      );
    } catch (e) {
      _handleError(e);
    }
  }

  void _handleEvent(SSEEvent event) {
    if (_disposed || state.isTerminal) return;

    if (event.retry != null && event.retry! > 0) {
      _retryDelayMs = event.retry!;
    }

    if (event.event == 'revoked') {
      final current = state.delivery;
      final revokedDelivery = current == null
          ? null
          : OrderDeliveryView(
              status: current.status,
              attempt: current.attempt,
              driverFirstName: current.driverFirstName,
              pickedUpAt: current.pickedUpAt,
              outForDeliveryAt: current.outForDeliveryAt,
              deliveredAt: current.deliveredAt,
              failed: current.failed,
              receivedBy: current.receivedBy,
              cashCollected: current.cashCollected,
              locationStatus: 'not_shared',
              lat: null, // Clear coordinates to ensure no stale location is displayed
              lng: null,
              locationAt: null,
              orderId: current.orderId,
              deliveryId: current.deliveryId,
              accuracyM: null,
              headingDeg: null,
              speedKmh: null,
              trackingActive: false,
              isTerminal: current.isTerminal,
              canTrack: false,
              serverTime: current.serverTime,
            );
      state = state.copyWith(
        status: TrackingConnectionStatus.error,
        delivery: revokedDelivery,
        errorMessage: 'Live tracking has ended for this delivery',
      );
      _sub?.cancel();
      return;
    }

    if (event.event == 'terminal') {
      OrderDeliveryView? finalDelivery = state.delivery;
      if (event.data != null && event.data!.isNotEmpty) {
        try {
          final data = jsonDecode(event.data!) as Map<String, dynamic>;
          finalDelivery = OrderDeliveryView.fromJson(data);
        } catch (_) {}
      }
      state = state.copyWith(
        status: TrackingConnectionStatus.terminal,
        delivery: finalDelivery,
      );
      _sub?.cancel();
      return;
    }

    if (event.data == null || event.data!.isEmpty) return;

    // Deduplication by Event ID
    if (event.id != null && event.id == state.lastEventId) {
      return;
    }

    try {
      final json = jsonDecode(event.data!) as Map<String, dynamic>;
      final updated = OrderDeliveryView.fromJson(json);

      // Out-of-order GPS fix protection:
      // Never let an older device fix overwrite a newer live location
      if (updated.locationAt != null && state.lastRecordedAt != null) {
        if (updated.locationAt!.isBefore(state.lastRecordedAt!)) {
          // If the status or milestones changed but the GPS fix is older, keep the newer live coordinates
          final preservedLocation = updated.copyWith(
            lat: state.delivery?.lat,
            lng: state.delivery?.lng,
            locationAt: state.lastRecordedAt,
            headingDeg: state.delivery?.headingDeg,
            speedKmh: state.delivery?.speedKmh,
            accuracyM: state.delivery?.accuracyM,
          );
          state = state.copyWith(
            delivery: preservedLocation,
            lastEventId: event.id,
            reconnectAttempt: 0,
            status: preservedLocation.isTerminal ? TrackingConnectionStatus.terminal : TrackingConnectionStatus.connected,
          );
          if (preservedLocation.isTerminal) _sub?.cancel();
          return;
        }
      }

      final milestones = DeliveryMilestones.fromJson(json['milestones'] as Map<String, dynamic>?);

      state = state.copyWith(
        delivery: updated,
        milestones: milestones,
        lastEventId: event.id,
        lastRecordedAt: updated.locationAt ?? state.lastRecordedAt,
        reconnectAttempt: 0,
        status: updated.isTerminal ? TrackingConnectionStatus.terminal : TrackingConnectionStatus.connected,
      );

      if (updated.isTerminal) {
        _sub?.cancel();
      }
    } catch (e) {
      // Malformed event payload ignored safely
    }
  }

  void _handleError(Object error) {
    if (_disposed || state.isTerminal) return;

    if (error is ApiError && error.isUnauthorized) {
      state = state.copyWith(
        status: TrackingConnectionStatus.unauthorized,
        errorMessage: 'Session ended',
      );
      onUnauthorized?.call();
      return;
    }

    _scheduleReconnect();
  }

  void _handleDone() {
    if (_disposed || state.isTerminal) return;
    _scheduleReconnect();
  }

  void _scheduleReconnect() {
    if (_disposed || state.isTerminal) return;

    final nextAttempt = state.reconnectAttempt + 1;
    // Bounded exponential backoff: 3s, 6s, 12s, max 15s
    final delayMs = min(_retryDelayMs * (1 << min(nextAttempt - 1, 2)), 15000);

    state = state.copyWith(
      status: TrackingConnectionStatus.reconnecting,
      reconnectAttempt: nextAttempt,
    );

    _reconnectTimer?.cancel();
    _reconnectTimer = Timer(Duration(milliseconds: delayMs), () {
      if (!_disposed && !state.isTerminal) {
        _connectStream();
      }
    });
  }

  @override
  void dispose() {
    _disposed = true;
    _sub?.cancel();
    _reconnectTimer?.cancel();
    super.dispose();
  }
}

final liveTrackingControllerProvider =
    StateNotifierProvider.autoDispose.family<LiveTrackingController, LiveTrackingState, int>((ref, orderId) {
  final source = ref.watch(trackingStreamSourceProvider);
  final tokenStore = ref.watch(tokenStoreProvider);
  final session = ref.watch(sessionProvider.notifier);
  return LiveTrackingController(
    orderId: orderId,
    source: source,
    tokenStore: tokenStore,
    onUnauthorized: () => session.expired(),
  );
});

extension on OrderDeliveryView {
  OrderDeliveryView copyWith({
    String? status,
    int? attempt,
    String? driverFirstName,
    DateTime? pickedUpAt,
    DateTime? outForDeliveryAt,
    DateTime? deliveredAt,
    bool? failed,
    String? receivedBy,
    String? cashCollected,
    String? locationStatus,
    double? lat,
    double? lng,
    DateTime? locationAt,
    int? orderId,
    int? deliveryId,
    double? accuracyM,
    double? headingDeg,
    double? speedKmh,
    bool? trackingActive,
    bool? isTerminal,
    bool? canTrack,
    DateTime? serverTime,
  }) =>
      OrderDeliveryView(
        status: status ?? this.status,
        attempt: attempt ?? this.attempt,
        driverFirstName: driverFirstName ?? this.driverFirstName,
        pickedUpAt: pickedUpAt ?? this.pickedUpAt,
        outForDeliveryAt: outForDeliveryAt ?? this.outForDeliveryAt,
        deliveredAt: deliveredAt ?? this.deliveredAt,
        failed: failed ?? this.failed,
        receivedBy: receivedBy ?? this.receivedBy,
        cashCollected: cashCollected ?? this.cashCollected,
        locationStatus: locationStatus ?? this.locationStatus,
        lat: lat ?? this.lat,
        lng: lng ?? this.lng,
        locationAt: locationAt ?? this.locationAt,
        orderId: orderId ?? this.orderId,
        deliveryId: deliveryId ?? this.deliveryId,
        accuracyM: accuracyM ?? this.accuracyM,
        headingDeg: headingDeg ?? this.headingDeg,
        speedKmh: speedKmh ?? this.speedKmh,
        trackingActive: trackingActive ?? this.trackingActive,
        isTerminal: isTerminal ?? this.isTerminal,
        canTrack: canTrack ?? this.canTrack,
        serverTime: serverTime ?? this.serverTime,
      );
}
