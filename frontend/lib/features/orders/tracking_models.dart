import '../../core/commerce_models.dart';

/// Connection and streaming status of the live delivery tracking session.
enum TrackingConnectionStatus {
  initial,
  connecting,
  connected,
  reconnecting,
  terminal,
  unauthorized,
  error,
}

/// Delivery timestamp milestones for the delivery attempt.
class DeliveryMilestones {
  const DeliveryMilestones({
    this.assignedAt,
    this.pickedUpAt,
    this.outForDeliveryAt,
    this.deliveredAt,
    this.failedAt,
  });

  final DateTime? assignedAt;
  final DateTime? pickedUpAt;
  final DateTime? outForDeliveryAt;
  final DateTime? deliveredAt;
  final DateTime? failedAt;

  factory DeliveryMilestones.fromJson(Map<String, dynamic>? j) {
    if (j == null) return const DeliveryMilestones();
    DateTime? parse(dynamic v) => v == null ? null : DateTime.tryParse(v.toString());
    return DeliveryMilestones(
      assignedAt: parse(j['assigned_at']),
      pickedUpAt: parse(j['picked_up_at']),
      outForDeliveryAt: parse(j['out_for_delivery_at']),
      deliveredAt: parse(j['delivered_at']),
      failedAt: parse(j['failed_at']),
    );
  }
}

/// Immutable state consumed by the LiveTrackingScreen.
class LiveTrackingState {
  const LiveTrackingState({
    this.status = TrackingConnectionStatus.initial,
    this.delivery,
    this.milestones,
    this.lastEventId,
    this.reconnectAttempt = 0,
    this.errorMessage,
    this.lastRecordedAt,
  });

  final TrackingConnectionStatus status;
  final OrderDeliveryView? delivery;
  final DeliveryMilestones? milestones;
  final String? lastEventId;
  final int reconnectAttempt;
  final String? errorMessage;
  final DateTime? lastRecordedAt;

  bool get isLive => delivery?.liveLocation ?? false;
  bool get isTerminal => status == TrackingConnectionStatus.terminal || (delivery?.isTerminal ?? false);
  bool get isReconnecting => status == TrackingConnectionStatus.reconnecting;
  bool get isLoading => status == TrackingConnectionStatus.initial ||
      (status == TrackingConnectionStatus.connecting && delivery == null);
  bool get canTrack => delivery?.canTrack ?? true;
  String get locationStatus => delivery?.locationStatus ?? 'not_shared';

  LiveTrackingState copyWith({
    TrackingConnectionStatus? status,
    OrderDeliveryView? delivery,
    DeliveryMilestones? milestones,
    String? lastEventId,
    int? reconnectAttempt,
    String? errorMessage,
    DateTime? lastRecordedAt,
  }) =>
      LiveTrackingState(
        status: status ?? this.status,
        delivery: delivery ?? this.delivery,
        milestones: milestones ?? this.milestones,
        lastEventId: lastEventId ?? this.lastEventId,
        reconnectAttempt: reconnectAttempt ?? this.reconnectAttempt,
        errorMessage: errorMessage ?? this.errorMessage,
        lastRecordedAt: lastRecordedAt ?? this.lastRecordedAt,
      );
}

/// A parsed Server-Sent Event frame.
class SSEEvent {
  const SSEEvent({
    this.event,
    this.id,
    this.data,
    this.retry,
  });

  final String? event;
  final String? id;
  final String? data;
  final int? retry;

  @override
  String toString() => 'SSEEvent(event: $event, id: $id, retry: $retry, data: $data)';
}

/// Robust streaming Server-Sent Events parser adhering to the W3C SSE standard.
class SSEParser {
  String? _currentEvent;
  String? _currentId;
  int? _currentRetry;
  final List<String> _dataLines = [];

  List<SSEEvent> processLine(String line) {
    final events = <SSEEvent>[];

    // Blank line indicates dispatch of accumulated event
    if (line.isEmpty) {
      if (_dataLines.isNotEmpty || _currentEvent != null || _currentId != null || _currentRetry != null) {
        events.add(SSEEvent(
          event: _currentEvent,
          id: _currentId,
          data: _dataLines.isEmpty ? null : _dataLines.join('\n'),
          retry: _currentRetry,
        ));
      }
      _currentEvent = null;
      _currentId = null;
      _dataLines.clear();
      return events;
    }

    // Comment line (e.g. keepalive ping)
    if (line.startsWith(':')) {
      return events;
    }

    if (line.startsWith('event:')) {
      _currentEvent = line.substring(6).trim();
    } else if (line.startsWith('id:')) {
      _currentId = line.substring(3).trim();
    } else if (line.startsWith('retry:')) {
      _currentRetry = int.tryParse(line.substring(6).trim());
    } else if (line.startsWith('data:')) {
      _dataLines.add(line.substring(5).trimLeft());
    } else if (line == 'data') {
      _dataLines.add('');
    }

    return events;
  }
}
