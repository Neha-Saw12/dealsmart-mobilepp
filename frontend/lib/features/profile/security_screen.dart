import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';

import '../../core/api.dart';
import '../../core/providers.dart';
import '../../core/theme.dart';
import '../../core/ui.dart';

/// E-mail verification, password change and "sign out on all devices" (customer token; staff MFA is unrelated).
class AccountSecurityScreen extends ConsumerStatefulWidget {
  const AccountSecurityScreen({super.key});
  @override
  ConsumerState<AccountSecurityScreen> createState() => _AccountSecurityScreenState();
}

class _AccountSecurityScreenState extends ConsumerState<AccountSecurityScreen> {
  final _code = TextEditingController();
  final _current = TextEditingController();
  final _next = TextEditingController();
  bool codeSent = false, busy = false;

  @override
  void dispose() {
    for (final c in [_code, _current, _next]) {
      c.dispose();
    }
    super.dispose();
  }

  Future<void> _do(Future<String?> Function() action) async {
    setState(() => busy = true);
    try {
      final msg = await action();
      if (msg != null && mounted) toast(context, msg);
    } on ApiError catch (e) {
      if (mounted) toast(context, e.message);
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  Future<void> _refreshMe() async => ref.read(sessionProvider.notifier).updated(await ref.read(authRepoProvider).me());

  @override
  Widget build(BuildContext context) {
    final c = ref.watch(sessionProvider).customer;
    if (c == null) return const Scaffold(body: SizedBox.shrink());
    final repo = ref.read(accountRepoProvider);
    return Scaffold(
      appBar: AppBar(title: const Text('Account security')),
      body: ListView(padding: const EdgeInsets.all(16), children: [
        Panel(title: 'E-mail', trailing: StatusPill(c.emailVerified ? 'Verified' : 'Not verified', tone: c.emailVerified ? Tone.ok : Tone.warn),
            child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Text(c.email, style: const TextStyle(fontWeight: FontWeight.w700)),
              if (!c.emailVerified) ...[
                const SizedBox(height: 8),
                const Text('Verify your e-mail so we can reach you about orders and account recovery.', style: TextStyle(color: DM.ink2)),
                const SizedBox(height: 12),
                if (!codeSent)
                  OutlinedButton(key: const Key('send-verify-code'), onPressed: busy ? null : () => _do(() async {
                    final m = await repo.requestEmailVerification();
                    setState(() => codeSent = true);
                    return m;
                  }), child: const Text('Send verification code'))
                else ...[
                  TextField(controller: _code, textCapitalization: TextCapitalization.characters, decoration: const InputDecoration(labelText: 'Code from the e-mail')),
                  const SizedBox(height: 10),
                  FilledButton(onPressed: busy ? null : () => _do(() async {
                    await repo.confirmEmailVerification(_code.text);
                    await _refreshMe();
                    return 'E-mail verified';
                  }), child: const Text('Verify')),
                ],
              ],
            ])),
        Panel(title: 'Change password', child: Column(children: [
          TextField(controller: _current, obscureText: true, autofillHints: const [AutofillHints.password], decoration: const InputDecoration(labelText: 'Current password')),
          const SizedBox(height: 10),
          TextField(controller: _next, obscureText: true, autofillHints: const [AutofillHints.newPassword],
              decoration: const InputDecoration(labelText: 'New password', helperText: 'At least 10 characters')),
          const SizedBox(height: 12),
          FilledButton(onPressed: busy ? null : () => _do(() async {
            if (_next.text.length < 10) return 'Use at least 10 characters';
            await repo.changePassword(_current.text, _next.text);
            _current.clear();
            _next.clear();
            return 'Password changed. You were signed out on your other devices.';
          }), child: const Text('Change password')),
        ])),
        Panel(title: 'Devices', child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          const Text('Lost a phone or signed in somewhere you do not trust? Sign out everywhere, including this device.', style: TextStyle(color: DM.ink2)),
          const SizedBox(height: 12),
          OutlinedButton.icon(style: OutlinedButton.styleFrom(foregroundColor: DM.crit), icon: const Icon(Icons.logout_rounded),
              label: const Text('Sign out on all devices'), onPressed: busy ? null : () {
                final router = GoRouter.of(context);
                _do(() async {
                  await repo.signOutEverywhere();
                  await ref.read(sessionProvider.notifier).logout();
                  router.go('/login');
                  return null;
                });
              }),
        ])),
        Panel(title: 'Delete account', child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          const Text('Permanently delete your account and personal information. Complies with store privacy requirements and cannot be undone.',
              style: TextStyle(color: DM.ink2)),
          const SizedBox(height: 12),
          OutlinedButton.icon(style: OutlinedButton.styleFrom(foregroundColor: DM.crit), icon: const Icon(Icons.delete_forever_rounded),
              label: const Text('Delete my account'), onPressed: busy ? null : _confirmDeleteAccount),
        ])),
      ]),
    );
  }

  Future<void> _confirmDeleteAccount() async {
    final pwdCtrl = TextEditingController();
    final repo = ref.read(accountRepoProvider);
    final router = GoRouter.of(context);
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text('Delete Account', style: TextStyle(fontWeight: FontWeight.w800, color: DM.crit)),
        content: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            const Text(
              'This permanently deletes your DealsMart account and all personal data. This action cannot be undone. Enter your password to confirm.',
              style: TextStyle(color: DM.ink2),
            ),
            const SizedBox(height: 16),
            TextField(
              controller: pwdCtrl,
              obscureText: true,
              decoration: const InputDecoration(labelText: 'Password', hintText: 'Enter your password'),
            ),
          ],
        ),
        actions: [
          TextButton(onPressed: () => Navigator.of(ctx).pop(false), child: const Text('Cancel')),
          FilledButton(
            style: FilledButton.styleFrom(backgroundColor: DM.crit),
            onPressed: () => Navigator.of(ctx).pop(true),
            child: const Text('Delete permanently'),
          ),
        ],
      ),
    );

    if (confirmed == true && pwdCtrl.text.isNotEmpty && mounted) {
      _do(() async {
        await repo.deleteAccount(pwdCtrl.text);
        await ref.read(sessionProvider.notifier).logout();
        router.go('/login');
        return 'Your account has been deleted.';
      });
    }
    pwdCtrl.dispose();
  }
}
