import 'dart:async';
import 'dart:io' show Platform;

import 'package:firebase_core/firebase_core.dart';
import 'package:firebase_messaging/firebase_messaging.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter_local_notifications/flutter_local_notifications.dart';

/// Push notifications (Firebase Cloud Messaging).
///
/// Firebase client options are passed at build time, so no Firebase file is committed and builds without them still
/// work (push is then simply off and notifications stay in the in-app inbox):
///   --dart-define=FIREBASE_PROJECT_ID=... --dart-define=FIREBASE_SENDER_ID=...
///   --dart-define=FIREBASE_API_KEY_ANDROID=... --dart-define=FIREBASE_APP_ID_ANDROID=...
///   --dart-define=FIREBASE_API_KEY_IOS=...     --dart-define=FIREBASE_APP_ID_IOS=...
/// iOS additionally needs the Push Notifications capability and an APNs key uploaded to Firebase.
class FirebaseConfig {
  static const _project = String.fromEnvironment('FIREBASE_PROJECT_ID');
  static const _sender = String.fromEnvironment('FIREBASE_SENDER_ID');
  static const _androidKey = String.fromEnvironment('FIREBASE_API_KEY_ANDROID');
  static const _androidApp = String.fromEnvironment('FIREBASE_APP_ID_ANDROID');
  static const _iosKey = String.fromEnvironment('FIREBASE_API_KEY_IOS');
  static const _iosApp = String.fromEnvironment('FIREBASE_APP_ID_IOS');
  static const iosBundleId = 'com.dealsmart.dealsmartCustomer';

  /// Options for this platform, or null when push is not configured for the build.
  static FirebaseOptions? current() {
    if (kIsWeb || _project.isEmpty || _sender.isEmpty) return null;
    if (Platform.isAndroid && _androidKey.isNotEmpty && _androidApp.isNotEmpty) {
      return const FirebaseOptions(apiKey: _androidKey, appId: _androidApp, messagingSenderId: _sender, projectId: _project);
    }
    if (Platform.isIOS && _iosKey.isNotEmpty && _iosApp.isNotEmpty) {
      return const FirebaseOptions(apiKey: _iosKey, appId: _iosApp, messagingSenderId: _sender, projectId: _project, iosBundleId: iosBundleId);
    }
    return null;
  }
}

/// A received push: title / body plus the ids the server put in `data` (order_id, return_id, ticket_id ...).
class PushMessage {
  const PushMessage({this.title, this.body, this.data = const {}});
  final String? title;
  final String? body;
  final Map<String, dynamic> data;
}

abstract class PushRegistrar {
  /// Asks for permission when needed and returns the device token, or null when push is unavailable / refused.
  Future<String?> token();
  Stream<String> get tokenRefresh;
  Future<void> deleteToken();
  String get platform;
}

abstract class PushMessages {
  Stream<PushMessage> get foreground;        // received while the app is open
  Stream<PushMessage> get opened;            // the user tapped a notification while the app was in the background
  Future<PushMessage?> initial();            // the app was launched by tapping a notification
  Future<void> showLocal(PushMessage m);     // heads-up notification for a foreground message (Android)
}

class NoPushRegistrar implements PushRegistrar {
  @override
  Future<String?> token() async => null;
  @override
  Stream<String> get tokenRefresh => const Stream.empty();
  @override
  Future<void> deleteToken() async {}
  @override
  String get platform => 'android';
}

class NoPushMessages implements PushMessages {
  @override
  Stream<PushMessage> get foreground => const Stream.empty();
  @override
  Stream<PushMessage> get opened => const Stream.empty();
  @override
  Future<PushMessage?> initial() async => null;
  @override
  Future<void> showLocal(PushMessage m) async {}
}

const androidChannel = AndroidNotificationChannel('dealsmart_updates', 'Order and account updates',
    description: 'Orders, payments, returns, membership and support replies', importance: Importance.high);

PushMessage _fromRemote(RemoteMessage m) =>
    PushMessage(title: m.notification?.title, body: m.notification?.body, data: Map<String, dynamic>.from(m.data));

class FcmPushRegistrar implements PushRegistrar {
  final _fm = FirebaseMessaging.instance;

  @override
  Future<String?> token() async {
    final s = await _fm.requestPermission(alert: true, badge: true, sound: true);   // Android 13+ and iOS prompt
    if (s.authorizationStatus == AuthorizationStatus.denied) return null;
    return _fm.getToken();
  }

  @override
  Stream<String> get tokenRefresh => _fm.onTokenRefresh;

  @override
  Future<void> deleteToken() => _fm.deleteToken();

  @override
  String get platform => Platform.isIOS ? 'ios' : 'android';
}

class FcmPushMessages implements PushMessages {
  FcmPushMessages(this._local);
  final FlutterLocalNotificationsPlugin _local;
  int _id = 0;

  static Future<FcmPushMessages> init({void Function(String? payload)? onLocalTap}) async {
    final local = FlutterLocalNotificationsPlugin();
    await local.initialize(settings: const InitializationSettings(android: AndroidInitializationSettings('@mipmap/ic_launcher'),
        iOS: DarwinInitializationSettings(requestAlertPermission: false, requestBadgePermission: false, requestSoundPermission: false)),
        onDidReceiveNotificationResponse: (r) => onLocalTap?.call(r.payload));
    await local.resolvePlatformSpecificImplementation<AndroidFlutterLocalNotificationsPlugin>()?.createNotificationChannel(androidChannel);
    // iOS shows foreground notifications itself
    await FirebaseMessaging.instance.setForegroundNotificationPresentationOptions(alert: true, badge: true, sound: true);
    return FcmPushMessages(local);
  }

  @override
  Stream<PushMessage> get foreground => FirebaseMessaging.onMessage.map(_fromRemote);

  @override
  Stream<PushMessage> get opened => FirebaseMessaging.onMessageOpenedApp.map(_fromRemote);

  @override
  Future<PushMessage?> initial() async {
    final m = await FirebaseMessaging.instance.getInitialMessage();
    return m == null ? null : _fromRemote(m);
  }

  @override
  Future<void> showLocal(PushMessage m) async {
    if (!Platform.isAndroid || m.title == null) return;
    await _local.show(id: _id++, title: m.title, body: m.body, notificationDetails: NotificationDetails(android: AndroidNotificationDetails(
        androidChannel.id, androidChannel.name, channelDescription: androidChannel.description, importance: Importance.high,
        priority: Priority.high, icon: '@mipmap/ic_launcher')),
        payload: Uri(queryParameters: m.data.map((k, v) => MapEntry(k, '$v'))).query);
  }
}

/// Background / terminated messages with a notification payload are displayed by the system; nothing to do here, but
/// FCM requires a registered top-level handler for data handling on Android.
@pragma('vm:entry-point')
Future<void> firebaseBackgroundHandler(RemoteMessage message) async {}
