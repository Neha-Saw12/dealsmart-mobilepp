import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';

import '../../core/api.dart';
import '../../core/commerce_models.dart';
import '../../core/providers.dart';
import '../../core/theme.dart';
import '../../core/ui.dart';
import '../../core/widgets.dart';

IconData notificationIcon(String kind) => switch (kind.split('.').first) {
      'order' => Icons.receipt_long_rounded,
      'payment' => Icons.verified_rounded,
      'refund' => Icons.currency_rupee_rounded,
      'return' => Icons.assignment_return_rounded,
      'complaint' => Icons.report_problem_rounded,
      'membership' => Icons.workspace_premium_rounded,
      'support' => Icons.support_agent_rounded,
      _ => Icons.notifications_rounded,
    };

/// Customer inbox: every message the server recorded (push delivery is extra, when configured).
class NotificationsScreen extends ConsumerStatefulWidget {
  const NotificationsScreen({super.key});
  @override
  ConsumerState<NotificationsScreen> createState() => _NotificationsScreenState();
}

class _NotificationsScreenState extends ConsumerState<NotificationsScreen> {
  @override
  void initState() {
    super.initState();
    Future.microtask(() => ref.invalidate(notificationsProvider));
  }

  Future<void> _open(AppNotification n) async {
    if (n.unread) {
      try {
        await ref.read(notificationRepoProvider).markRead(n.id);
      } on ApiError {
        // still navigate; the read flag is cosmetic
      }
      ref.invalidate(notificationsProvider);
    }
    final route = n.route;
    if (route != null && mounted) context.push(route);
  }

  @override
  Widget build(BuildContext context) {
    final v = ref.watch(notificationsProvider);
    final unread = ref.watch(unreadCountProvider);
    return Scaffold(
      appBar: AppBar(title: const Text('Notifications'), actions: [
        if (unread > 0)
          TextButton(onPressed: () async {
            try {
              await ref.read(notificationRepoProvider).markAllRead();
            } on ApiError catch (e) {
              if (context.mounted) toast(context, e.message);
            }
            ref.invalidate(notificationsProvider);
          }, child: const Text('Mark all read')),
      ]),
      body: RefreshIndicator(
        onRefresh: () async => ref.invalidate(notificationsProvider),
        child: v.when(
          loading: () => const Center(child: CircularProgressIndicator()),
          error: (e, _) => ListView(children: [SizedBox(height: 420, child: StateMessage.error(e, () => ref.invalidate(notificationsProvider)))]),
          data: (page) => page == null || page.items.isEmpty
              ? ListView(children: const [SizedBox(height: 440, child: StateMessage(icon: Icons.notifications_none_rounded, title: 'No notifications yet',
                  message: 'Order, payment, return, membership and support updates appear here.'))])
              : ListView.separated(
                  padding: const EdgeInsets.all(16),
                  itemCount: page.items.length,
                  separatorBuilder: (_, _) => const SizedBox(height: 10),
                  itemBuilder: (_, i) {
                    final n = page.items[i];
                    return Material(
                      color: n.unread ? DM.blueSoft : Colors.white,
                      borderRadius: BorderRadius.circular(DM.radius),
                      child: ListTile(
                        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(DM.radius)),
                        contentPadding: const EdgeInsets.symmetric(horizontal: 16, vertical: 6),
                        leading: CircleAvatar(backgroundColor: Colors.white, child: Icon(notificationIcon(n.kind), color: DM.blue)),
                        title: Text(n.title, style: TextStyle(fontWeight: n.unread ? FontWeight.w900 : FontWeight.w700)),
                        subtitle: Text('${n.body}\n${dateTime(n.createdAt)}'),
                        isThreeLine: true,
                        trailing: n.unread ? const Icon(Icons.circle, size: 10, color: DM.amber, semanticLabel: 'Unread') : null,
                        onTap: () => _open(n),
                      ),
                    );
                  },
                ),
        ),
      ),
    );
  }
}

/// Bell with the unread count for app bars / headers.
class NotificationBell extends ConsumerWidget {
  const NotificationBell({super.key, this.color = DM.navy});
  final Color color;
  @override
  Widget build(BuildContext context, WidgetRef ref) {
    if (!ref.watch(sessionProvider).signedIn) return const SizedBox.shrink();
    final unread = ref.watch(unreadCountProvider);
    return IconButton(
      tooltip: unread > 0 ? 'Notifications, $unread unread' : 'Notifications',
      onPressed: () => context.push('/notifications'),
      icon: Badge(isLabelVisible: unread > 0, label: Text(unread > 99 ? '99+' : '$unread'), backgroundColor: DM.amber, textColor: DM.navy,
          child: Icon(Icons.notifications_none_rounded, color: color)),
    );
  }
}
