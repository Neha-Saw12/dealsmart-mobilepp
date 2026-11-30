import 'package:firebase_core/firebase_core.dart';
import 'package:firebase_messaging/firebase_messaging.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'app.dart';
import 'core/providers.dart';
import 'core/push.dart';

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  final prefs = await SharedPreferences.getInstance();
  final overrides = [prefsProvider.overrideWithValue(prefs)];
  // Push is enabled only when the build carries Firebase options (see core/push.dart); otherwise the inbox still works.
  final firebase = FirebaseConfig.current();
  if (firebase != null) {
    try {
      await Firebase.initializeApp(options: firebase);
      FirebaseMessaging.onBackgroundMessage(firebaseBackgroundHandler);
      final messages = await FcmPushMessages.init();
      overrides.addAll([
        pushRegistrarProvider.overrideWithValue(FcmPushRegistrar()),
        pushMessagesProvider.overrideWithValue(messages),
      ]);
    } catch (e) {
      debugPrint('Push disabled: Firebase could not start (${e.runtimeType})');   // never the config values
    }
  }
  runApp(ProviderScope(overrides: overrides, child: const DealsMartApp()));
}
