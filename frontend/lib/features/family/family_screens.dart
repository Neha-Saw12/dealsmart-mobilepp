import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';

import '../../core/api.dart';
import '../../core/commerce_models.dart';
import '../../core/providers.dart';
import '../../core/theme.dart';
import '../../core/ui.dart';
import '../../core/widgets.dart';
import '../orders/order_screens.dart' show askText;

/// Main Family screen: Household overview, members, roles, limits, and quick links.
class FamilyScreen extends ConsumerStatefulWidget {
  const FamilyScreen({super.key});

  @override
  ConsumerState<FamilyScreen> createState() => _FamilyScreenState();
}

class _FamilyScreenState extends ConsumerState<FamilyScreen> {
  bool _busy = false;

  void _refresh() {
    ref.invalidate(currentHouseholdProvider);
  }

  Future<void> _createHouseholdDialog() async {
    final nameCtrl = TextEditingController();
    final limitCtrl = TextEditingController();
    int maxMembers = 10;
    bool requireApproval = true;

    final created = await showDialog<bool>(
      context: context,
      builder: (ctx) => StatefulBuilder(
        builder: (ctx, setDlgState) => AlertDialog(
          title: const Text('Create Household', style: TextStyle(fontWeight: FontWeight.w800)),
          content: SingleChildScrollView(
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                TextField(
                  controller: nameCtrl,
                  decoration: const InputDecoration(labelText: 'Household Name', hintText: 'e.g. Sharma Family'),
                ),
                const SizedBox(height: 12),
                TextField(
                  controller: limitCtrl,
                  keyboardType: const TextInputType.numberWithOptions(decimal: true),
                  decoration: const InputDecoration(labelText: 'Monthly Spending Limit (₹)', hintText: 'e.g. 25000 (optional)'),
                ),
                const SizedBox(height: 12),
                Row(
                  children: [
                    const Text('Max Members: ', style: TextStyle(fontWeight: FontWeight.w600)),
                    Text('$maxMembers', style: const TextStyle(fontWeight: FontWeight.w800, color: DM.blue)),
                  ],
                ),
                Slider(
                  value: maxMembers.toDouble(),
                  min: 2,
                  max: 20,
                  divisions: 18,
                  label: '$maxMembers',
                  onChanged: (v) => setDlgState(() => maxMembers = v.round()),
                ),
                CheckboxListTile(
                  contentPadding: EdgeInsets.zero,
                  title: const Text('Require adult approval for teen items', style: TextStyle(fontSize: 14)),
                  value: requireApproval,
                  onChanged: (v) => setDlgState(() => requireApproval = v ?? true),
                ),
              ],
            ),
          ),
          actions: [
            TextButton(onPressed: () => Navigator.pop(ctx, false), child: const Text('Cancel')),
            FilledButton(
              onPressed: () => Navigator.pop(ctx, true),
              child: const Text('Create'),
            ),
          ],
        ),
      ),
    );

    if (created == true && nameCtrl.text.trim().isNotEmpty) {
      setState(() => _busy = true);
      try {
        await ref.read(familyRepoProvider).createHousehold(
              name: nameCtrl.text.trim(),
              maxMembers: maxMembers,
              monthlySpendingLimit: limitCtrl.text.trim().isNotEmpty ? limitCtrl.text.trim() : null,
              requireApprovalForMembers: requireApproval,
            );
        if (mounted) toast(context, 'Household created!');
        _refresh();
      } on ApiError catch (e) {
        if (mounted) toast(context, e.message);
      } finally {
        if (mounted) setState(() => _busy = false);
      }
    }
  }

  Future<void> _joinWithInviteCodeDialog() async {
    final code = await askText(
      context,
      title: 'Join Family Household',
      hint: 'Enter 12-character invite code',
      action: 'Join',
    );
    if (code == null || code.trim().isEmpty) return;

    setState(() => _busy = true);
    try {
      await ref.read(familyRepoProvider).acceptInvite(code.trim().toUpperCase());
      if (mounted) toast(context, 'Joined household successfully!');
      _refresh();
    } on ApiError catch (e) {
      if (mounted) toast(context, e.message);
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _inviteMemberDialog(Household hh) async {
    final emailCtrl = TextEditingController();
    String role = 'member';

    final invited = await showDialog<bool>(
      context: context,
      builder: (ctx) => StatefulBuilder(
        builder: (ctx, setDlgState) => AlertDialog(
          title: const Text('Invite Family Member', style: TextStyle(fontWeight: FontWeight.w800)),
          content: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              TextField(
                controller: emailCtrl,
                keyboardType: TextInputType.emailAddress,
                decoration: const InputDecoration(labelText: 'Member Email', hintText: 'family@example.com'),
              ),
              const SizedBox(height: 14),
              DropdownButtonFormField<String>(
                initialValue: role,
                decoration: const InputDecoration(labelText: 'Family Role'),
                items: const [
                  DropdownMenuItem(value: 'adult', child: Text('Adult (Full permissions & approvals)')),
                  DropdownMenuItem(value: 'member', child: Text('Member (Can contribute & checkout)')),
                  DropdownMenuItem(value: 'teen', child: Text('Teen (Items require approval)')),
                ],
                onChanged: (v) => setDlgState(() => role = v ?? 'member'),
              ),
            ],
          ),
          actions: [
            TextButton(onPressed: () => Navigator.pop(ctx, false), child: const Text('Cancel')),
            FilledButton(onPressed: () => Navigator.pop(ctx, true), child: const Text('Send Invite')),
          ],
        ),
      ),
    );

    if (invited == true && emailCtrl.text.trim().isNotEmpty) {
      setState(() => _busy = true);
      try {
        final inv = await ref.read(familyRepoProvider).inviteMember(
              hh.id,
              email: emailCtrl.text.trim(),
              role: role,
            );
        if (mounted) {
          await showDialog(
            context: context,
            builder: (ctx) => AlertDialog(
              title: const Text('Invitation Created', style: TextStyle(fontWeight: FontWeight.w800)),
              content: Column(
                mainAxisSize: MainAxisSize.min,
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  const Text('Share this code with your family member to join:'),
                  const SizedBox(height: 12),
                  Container(
                    padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
                    decoration: BoxDecoration(color: DM.blueSoft, borderRadius: BorderRadius.circular(10)),
                    child: Row(
                      mainAxisAlignment: MainAxisAlignment.spaceBetween,
                      children: [
                        SelectableText(
                          inv.inviteCode,
                          style: const TextStyle(fontWeight: FontWeight.w900, fontSize: 18, color: DM.navy, letterSpacing: 1.2),
                        ),
                        IconButton(
                          icon: const Icon(Icons.copy_rounded, color: DM.blue),
                          onPressed: () {
                            Clipboard.setData(ClipboardData(text: inv.inviteCode));
                            toast(ctx, 'Invite code copied!');
                          },
                        ),
                      ],
                    ),
                  ),
                ],
              ),
              actions: [
                FilledButton(onPressed: () => Navigator.pop(ctx), child: const Text('Done')),
              ],
            ),
          );
        }
        _refresh();
      } on ApiError catch (e) {
        if (mounted) toast(context, e.message);
      } finally {
        if (mounted) setState(() => _busy = false);
      }
    }
  }

  Future<void> _editMember(Household hh, HouseholdMember m) async {
    if (m.isOwner) return; // Cannot edit owner
    final canManage = hh.isOwner || (hh.isAdultOrOwner && !m.isAdult);
    if (!canManage) return;

    final limitCtrl = TextEditingController(text: m.spendingLimit ?? '');
    String currentRole = m.role;

    final updated = await showDialog<String>(
      context: context,
      builder: (ctx) => StatefulBuilder(
        builder: (ctx, setDlgState) => AlertDialog(
          title: Text('Manage ${m.fullName}', style: const TextStyle(fontWeight: FontWeight.w800)),
          content: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              DropdownButtonFormField<String>(
                initialValue: currentRole,
                decoration: const InputDecoration(labelText: 'Role'),
                items: const [
                  DropdownMenuItem(value: 'adult', child: Text('Adult')),
                  DropdownMenuItem(value: 'member', child: Text('Member')),
                  DropdownMenuItem(value: 'teen', child: Text('Teen')),
                ],
                onChanged: (v) => setDlgState(() => currentRole = v ?? currentRole),
              ),
              const SizedBox(height: 12),
              TextField(
                controller: limitCtrl,
                keyboardType: const TextInputType.numberWithOptions(decimal: true),
                decoration: const InputDecoration(labelText: 'Spending Limit (₹)', hintText: 'Optional'),
              ),
            ],
          ),
          actions: [
            TextButton(
              onPressed: () => Navigator.pop(ctx, 'remove'),
              child: const Text('Remove Member', style: TextStyle(color: DM.crit)),
            ),
            TextButton(onPressed: () => Navigator.pop(ctx, null), child: const Text('Cancel')),
            FilledButton(onPressed: () => Navigator.pop(ctx, 'save'), child: const Text('Save')),
          ],
        ),
      ),
    );

    if (updated == 'remove') {
      if (!mounted) return;
      final confirm = await _confirm(context, 'Remove member?', 'They will lose access to shared carts and lists.', 'Remove');
      if (confirm) {
        setState(() => _busy = true);
        try {
          await ref.read(familyRepoProvider).removeMember(hh.id, m.id);
          if (mounted) toast(context, 'Member removed');
          _refresh();
        } on ApiError catch (e) {
          if (mounted) toast(context, e.message);
        } finally {
          if (mounted) setState(() => _busy = false);
        }
      }
    } else if (updated == 'save') {
      setState(() => _busy = true);
      try {
        await ref.read(familyRepoProvider).updateMember(
              hh.id,
              m.id,
              role: currentRole,
              spendingLimit: limitCtrl.text.trim().isNotEmpty ? limitCtrl.text.trim() : null,
            );
        if (mounted) toast(context, 'Member updated');
        _refresh();
      } on ApiError catch (e) {
        if (mounted) toast(context, e.message);
      } finally {
        if (mounted) setState(() => _busy = false);
      }
    }
  }

  @override
  Widget build(BuildContext context) {
    final hhAsync = ref.watch(currentHouseholdProvider);

    return Scaffold(
      appBar: AppBar(
        title: const Text('Family Shopping'),
        actions: [
          IconButton(icon: const Icon(Icons.refresh_rounded), onPressed: _refresh),
        ],
      ),
      body: hhAsync.when(
        loading: () => const Center(child: CircularProgressIndicator()),
        error: (e, _) => StateMessage.error(e, _refresh),
        data: (hh) {
          if (hh == null) {
            return _buildNoHouseholdView();
          }
          return _buildHouseholdView(hh);
        },
      ),
    );
  }

  Widget _buildNoHouseholdView() => Center(
        child: Padding(
          padding: const EdgeInsets.all(24),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              Container(
                padding: const EdgeInsets.all(20),
                decoration: const BoxDecoration(color: DM.blueSoft, shape: BoxShape.circle),
                child: const Icon(Icons.group_outlined, color: DM.blue, size: 48),
              ),
              const SizedBox(height: 20),
              const Text('Household Shopping', style: TextStyle(fontWeight: FontWeight.w800, fontSize: 22)),
              const SizedBox(height: 8),
              const Text(
                'Coordinate grocery shopping, share carts with family members, and manage spending limits together.',
                textAlign: TextAlign.center,
                style: TextStyle(color: DM.ink2),
              ),
              const SizedBox(height: 28),
              FilledButton.icon(
                icon: const Icon(Icons.add_rounded),
                label: const Text('Create a Household'),
                onPressed: _busy ? null : _createHouseholdDialog,
              ),
              const SizedBox(height: 12),
              OutlinedButton.icon(
                icon: const Icon(Icons.vpn_key_outlined),
                label: const Text('Join with Invite Code'),
                onPressed: _busy ? null : _joinWithInviteCodeDialog,
              ),
            ],
          ),
        ),
      );

  Widget _buildHouseholdView(Household hh) {
    return RefreshIndicator(
      onRefresh: () async => _refresh(),
      child: ListView(
        padding: const EdgeInsets.all(16),
        children: [
          // Household Hero Card
          Container(
            padding: const EdgeInsets.all(20),
            decoration: BoxDecoration(gradient: DM.heroGradient, borderRadius: BorderRadius.circular(22)),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  mainAxisAlignment: MainAxisAlignment.spaceBetween,
                  children: [
                    Expanded(
                      child: Text(
                        hh.name,
                        style: const TextStyle(color: Colors.white, fontSize: 22, fontWeight: FontWeight.w900),
                      ),
                    ),
                    StatusPill(
                      hh.userRole.toUpperCase(),
                      tone: hh.isOwner ? Tone.warn : Tone.info,
                    ),
                  ],
                ),
                const SizedBox(height: 6),
                Text(
                  'Created by ${hh.ownerName} · ${hh.memberCount} of ${hh.maxMembers} members',
                  style: const TextStyle(color: Colors.white70, fontSize: 13),
                ),
                if (hh.monthlySpendingLimit != null) ...[
                  const SizedBox(height: 14),
                  Row(
                    mainAxisAlignment: MainAxisAlignment.spaceBetween,
                    children: [
                      const Text('Monthly Spent', style: TextStyle(color: Colors.white, fontSize: 13)),
                      Text(
                        '${money(hh.currentMonthSpent, 'INR')} / ${money(hh.monthlySpendingLimit, 'INR')}',
                        style: const TextStyle(color: Colors.white, fontWeight: FontWeight.w800),
                      ),
                    ],
                  ),
                  const SizedBox(height: 6),
                  ClipRRect(
                    borderRadius: BorderRadius.circular(6),
                    child: LinearProgressIndicator(
                      value: _spendingFraction(hh.currentMonthSpent, hh.monthlySpendingLimit),
                      backgroundColor: Colors.white24,
                      valueColor: const AlwaysStoppedAnimation(DM.amber),
                      minHeight: 6,
                    ),
                  ),
                ],
              ],
            ),
          ),
          const SizedBox(height: 16),

          // Action Shortcuts: Shared Cart & Shopping Lists
          Row(
            children: [
              Expanded(
                child: Card(
                  elevation: 0,
                  color: Colors.white,
                  shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16), side: const BorderSide(color: DM.line)),
                  child: InkWell(
                    borderRadius: BorderRadius.circular(16),
                    onTap: () => context.push('/family/cart'),
                    child: const Padding(
                      padding: EdgeInsets.symmetric(horizontal: 14, vertical: 16),
                      child: Column(
                        children: [
                          Icon(Icons.shopping_cart_checkout_rounded, color: DM.blue, size: 28),
                          SizedBox(height: 8),
                          Text('Shared Cart', style: TextStyle(fontWeight: FontWeight.w800, fontSize: 15)),
                          Text('View & contribute', style: TextStyle(color: DM.ink3, fontSize: 12)),
                        ],
                      ),
                    ),
                  ),
                ),
              ),
              const SizedBox(width: 12),
              Expanded(
                child: Card(
                  elevation: 0,
                  color: Colors.white,
                  shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16), side: const BorderSide(color: DM.line)),
                  child: InkWell(
                    borderRadius: BorderRadius.circular(16),
                    onTap: () => context.push('/family/lists'),
                    child: const Padding(
                      padding: EdgeInsets.symmetric(horizontal: 14, vertical: 16),
                      child: Column(
                        children: [
                          Icon(Icons.checklist_rounded, color: DM.amberInk, size: 28),
                          SizedBox(height: 8),
                          Text('Shopping Lists', style: TextStyle(fontWeight: FontWeight.w800, fontSize: 15)),
                          Text('Shared checklists', style: TextStyle(color: DM.ink3, fontSize: 12)),
                        ],
                      ),
                    ),
                  ),
                ),
              ),
            ],
          ),
          const SizedBox(height: 16),

          // Family Members Section
          Panel(
            title: 'Family Members (${hh.members.length})',
            trailing: (hh.isAdultOrOwner && hh.members.length < hh.maxMembers)
                ? TextButton.icon(
                    icon: const Icon(Icons.person_add_alt_1_rounded, size: 18),
                    label: const Text('Invite'),
                    onPressed: () => _inviteMemberDialog(hh),
                  )
                : null,
            child: Column(
              children: [
                for (final m in hh.members)
                  ListTile(
                    contentPadding: EdgeInsets.zero,
                    leading: CircleAvatar(
                      backgroundColor: m.isOwner ? DM.amberSoft : DM.blueSoft,
                      child: Text(
                        m.fullName.isNotEmpty ? m.fullName[0].toUpperCase() : 'M',
                        style: TextStyle(
                          color: m.isOwner ? DM.amberInk : DM.blue,
                          fontWeight: FontWeight.w800,
                        ),
                      ),
                    ),
                    title: Row(
                      children: [
                        Flexible(child: Text(m.fullName, style: const TextStyle(fontWeight: FontWeight.w700))),
                        const SizedBox(width: 8),
                        StatusPill(
                          m.role.toUpperCase(),
                          tone: m.isOwner
                              ? Tone.warn
                              : m.isAdult
                                  ? Tone.info
                                  : Tone.neutral,
                        ),
                      ],
                    ),
                    subtitle: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(m.email, style: const TextStyle(fontSize: 12, color: DM.ink3)),
                        if (m.spendingLimit != null)
                          Text('Limit: ${money(m.spendingLimit, 'INR')}', style: const TextStyle(fontSize: 12, color: DM.ok)),
                      ],
                    ),
                    trailing: (hh.isAdultOrOwner && !m.isOwner)
                        ? IconButton(
                            icon: const Icon(Icons.more_vert_rounded),
                            onPressed: () => _editMember(hh, m),
                          )
                        : null,
                  ),
              ],
            ),
          ),

          // Pending Invitations Section (visible to owner/adults)
          if (hh.isAdultOrOwner && hh.pendingInvitations.isNotEmpty) ...[
            const SizedBox(height: 4),
            Panel(
              title: 'Pending Invitations (${hh.pendingInvitations.length})',
              child: Column(
                children: [
                  for (final inv in hh.pendingInvitations)
                    ListTile(
                      contentPadding: EdgeInsets.zero,
                      leading: const Icon(Icons.mark_email_unread_outlined, color: DM.amberInk),
                      title: Text(inv.email, style: const TextStyle(fontWeight: FontWeight.w600)),
                      subtitle: Text('Role: ${inv.role} · Code: ${inv.inviteCode}'),
                      trailing: IconButton(
                        icon: const Icon(Icons.copy_rounded, size: 18),
                        onPressed: () {
                          Clipboard.setData(ClipboardData(text: inv.inviteCode));
                          toast(context, 'Invite code copied!');
                        },
                      ),
                    ),
                ],
              ),
            ),
          ],

          // Household Orders Section
          const SizedBox(height: 4),
          _HouseholdOrdersSection(householdId: hh.id),
        ],
      ),
    );
  }

  double _spendingFraction(String spent, String? limit) {
    if (limit == null) return 0.0;
    final s = double.tryParse(spent) ?? 0.0;
    final l = double.tryParse(limit) ?? 1.0;
    if (l <= 0) return 0.0;
    return (s / l).clamp(0.0, 1.0);
  }
}

class _HouseholdOrdersSection extends ConsumerWidget {
  const _HouseholdOrdersSection({required this.householdId});
  final int householdId;

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final ordersAsync = ref.watch(householdOrdersProvider(householdId));
    return Panel(
      title: 'Household Order History',
      child: ordersAsync.when(
        loading: () => const Center(child: CircularProgressIndicator()),
        error: (e, _) => Text('Could not load orders: $e', style: const TextStyle(color: DM.crit)),
        data: (orders) {
          if (orders.isEmpty) {
            return const Padding(
              padding: EdgeInsets.symmetric(vertical: 12),
              child: Text('No orders placed for this household yet.', style: TextStyle(color: DM.ink3)),
            );
          }
          return Column(
            children: [
              for (final o in orders.take(5))
                ListTile(
                  contentPadding: EdgeInsets.zero,
                  leading: const Icon(Icons.receipt_long_rounded, color: DM.blue),
                  title: Text(o.reference, style: const TextStyle(fontWeight: FontWeight.w700)),
                  subtitle: Text('${shortDate(o.createdAt)} · ${o.items.length} items'),
                  trailing: Column(
                    mainAxisAlignment: MainAxisAlignment.center,
                    crossAxisAlignment: CrossAxisAlignment.end,
                    children: [
                      Text(money(o.grandTotal, o.currency), style: const TextStyle(fontWeight: FontWeight.w800)),
                      StatusPill(o.status.replaceAll('_', ' '), tone: orderTone(o.status)),
                    ],
                  ),
                  onTap: () => context.push('/orders/${o.id}'),
                ),
            ],
          );
        },
      ),
    );
  }
}

/// Shared Household Cart screen with member attribution & approval workflows.
class SharedCartScreen extends ConsumerStatefulWidget {
  const SharedCartScreen({super.key});

  @override
  ConsumerState<SharedCartScreen> createState() => _SharedCartScreenState();
}

class _SharedCartScreenState extends ConsumerState<SharedCartScreen> {
  bool _busy = false;

  Future<void> _approveItem(int hhId, int itemId, String status) async {
    setState(() => _busy = true);
    try {
      await ref.read(familyRepoProvider).approveCartItem(hhId, itemId, status: status);
      ref.invalidate(householdCartProvider(hhId));
    } on ApiError catch (e) {
      if (mounted) toast(context, e.message);
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _removeItem(int hhId, int itemId) async {
    setState(() => _busy = true);
    try {
      await ref.read(familyRepoProvider).removeCartItem(hhId, itemId);
      ref.invalidate(householdCartProvider(hhId));
    } on ApiError catch (e) {
      if (mounted) toast(context, e.message);
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final hhAsync = ref.watch(currentHouseholdProvider);
    final hh = hhAsync.valueOrNull;

    if (hh == null) {
      return Scaffold(
        appBar: AppBar(title: const Text('Shared Cart')),
        body: const StateMessage(
          icon: Icons.group_off_outlined,
          title: 'Not in a household',
          message: 'Join or create a household to use the shared family cart.',
        ),
      );
    }

    final cartAsync = ref.watch(householdCartProvider(hh.id));

    return Scaffold(
      appBar: AppBar(
        title: const Text('Household Shared Cart'),
        actions: [
          IconButton(
            icon: const Icon(Icons.refresh_rounded),
            onPressed: () => ref.invalidate(householdCartProvider(hh.id)),
          ),
        ],
      ),
      bottomNavigationBar: cartAsync.maybeWhen(
        data: (items) {
          if (items.isEmpty) return null;
          final unapproved = items.where((i) => i.isPending).length;
          final canCheckout = hh.isAdultOrOwner || hh.members.any((m) => m.customerId == hh.ownerId && m.canCheckout);
          final blocked = unapproved > 0 || !canCheckout;

          return SafeArea(
            child: Padding(
              padding: const EdgeInsets.fromLTRB(16, 8, 16, 12),
              child: Column(
                mainAxisSize: MainAxisSize.min,
                children: [
                  if (unapproved > 0)
                    Padding(
                      padding: const EdgeInsets.only(bottom: 6),
                      child: Text(
                        '$unapproved item(s) pending adult approval',
                        style: const TextStyle(color: DM.amberInk, fontWeight: FontWeight.w600, fontSize: 13),
                      ),
                    ),
                  FilledButton(
                    onPressed: blocked || _busy ? null : () => context.push('/checkout'),
                    child: const Text('Proceed to Consolidated Checkout'),
                  ),
                ],
              ),
            ),
          );
        },
        orElse: () => null,
      ),
      body: cartAsync.when(
        loading: () => const Center(child: CircularProgressIndicator()),
        error: (e, _) => StateMessage.error(e, () => ref.invalidate(householdCartProvider(hh.id))),
        data: (items) {
          if (items.isEmpty) {
            return const StateMessage(
              icon: Icons.shopping_basket_outlined,
              title: 'Shared cart is empty',
              message: 'Household members can add items from the catalog directly to this shared cart.',
            );
          }

          return ListView.builder(
            padding: const EdgeInsets.all(16),
            itemCount: items.length,
            itemBuilder: (ctx, i) {
              final item = items[i];
              return Panel(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Row(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Expanded(
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              Text(item.productName, style: const TextStyle(fontWeight: FontWeight.w800, fontSize: 15)),
                              if (item.skuCode.isNotEmpty)
                                Text('SKU: ${item.skuCode}', style: const TextStyle(color: DM.ink3, fontSize: 12)),
                              const SizedBox(height: 4),
                              Text('Added by ${item.addedByName}', style: const TextStyle(color: DM.blue, fontWeight: FontWeight.w600, fontSize: 12)),
                              if (item.itemNotes != null && item.itemNotes!.isNotEmpty)
                                Text('Note: "${item.itemNotes}"', style: const TextStyle(color: DM.ink2, fontStyle: FontStyle.italic, fontSize: 12)),
                            ],
                          ),
                        ),
                        Column(
                          crossAxisAlignment: CrossAxisAlignment.end,
                          children: [
                            Text(money(item.lineTotal, 'INR'), style: const TextStyle(fontWeight: FontWeight.w900, fontSize: 16)),
                            Text('Qty: ${item.quantity} · ${money(item.unitPrice, 'INR')}', style: const TextStyle(color: DM.ink3, fontSize: 12)),
                            const SizedBox(height: 6),
                            StatusPill(
                              item.isApproved
                                  ? 'Approved'
                                  : item.isPending
                                      ? 'Needs Approval'
                                      : 'Rejected',
                              tone: item.isApproved
                                  ? Tone.ok
                                  : item.isPending
                                      ? Tone.warn
                                      : Tone.crit,
                            ),
                          ],
                        ),
                      ],
                    ),
                    const Divider(height: 20),
                    Row(
                      mainAxisAlignment: MainAxisAlignment.spaceBetween,
                      children: [
                        if (hh.isAdultOrOwner && item.isPending) ...[
                          Row(
                            children: [
                              FilledButton.tonal(
                                onPressed: _busy ? null : () => _approveItem(hh.id, item.id, 'approved'),
                                style: FilledButton.styleFrom(
                                  backgroundColor: DM.okSoft,
                                  foregroundColor: DM.ok,
                                  minimumSize: const Size(80, 36),
                                ),
                                child: const Text('Approve'),
                              ),
                              const SizedBox(width: 8),
                              OutlinedButton(
                                onPressed: _busy ? null : () => _approveItem(hh.id, item.id, 'rejected'),
                                style: OutlinedButton.styleFrom(
                                  foregroundColor: DM.crit,
                                  side: const BorderSide(color: DM.critSoft),
                                  minimumSize: const Size(80, 36),
                                ),
                                child: const Text('Reject'),
                              ),
                            ],
                          ),
                        ] else ...[
                          const SizedBox(),
                        ],
                        IconButton(
                          icon: const Icon(Icons.delete_outline_rounded, color: DM.ink3),
                          onPressed: _busy ? null : () => _removeItem(hh.id, item.id),
                        ),
                      ],
                    ),
                  ],
                ),
              );
            },
          );
        },
      ),
    );
  }
}

/// Shared Shopping Lists screen.
class ShoppingListScreen extends ConsumerStatefulWidget {
  const ShoppingListScreen({super.key});

  @override
  ConsumerState<ShoppingListScreen> createState() => _ShoppingListScreenState();
}

class _ShoppingListScreenState extends ConsumerState<ShoppingListScreen> {
  bool _busy = false;

  Future<void> _addItemDialog(int hhId, int listId) async {
    final itemCtrl = TextEditingController();
    int qty = 1;

    final added = await showDialog<bool>(
      context: context,
      builder: (ctx) => StatefulBuilder(
        builder: (ctx, setDlgState) => AlertDialog(
          title: const Text('Add Shopping Item', style: TextStyle(fontWeight: FontWeight.w800)),
          content: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              TextField(
                controller: itemCtrl,
                decoration: const InputDecoration(labelText: 'Item Name', hintText: 'e.g. Organic Almond Milk'),
              ),
              const SizedBox(height: 12),
              Row(
                mainAxisAlignment: MainAxisAlignment.spaceBetween,
                children: [
                  const Text('Quantity:'),
                  Row(
                    children: [
                      IconButton(
                        icon: const Icon(Icons.remove_circle_outline),
                        onPressed: qty > 1 ? () => setDlgState(() => qty--) : null,
                      ),
                      Text('$qty', style: const TextStyle(fontWeight: FontWeight.w800, fontSize: 16)),
                      IconButton(
                        icon: const Icon(Icons.add_circle_outline),
                        onPressed: () => setDlgState(() => qty++),
                      ),
                    ],
                  ),
                ],
              ),
            ],
          ),
          actions: [
            TextButton(onPressed: () => Navigator.pop(ctx, false), child: const Text('Cancel')),
            FilledButton(onPressed: () => Navigator.pop(ctx, true), child: const Text('Add')),
          ],
        ),
      ),
    );

    if (added == true && itemCtrl.text.trim().isNotEmpty) {
      setState(() => _busy = true);
      try {
        await ref.read(familyRepoProvider).addShoppingListItem(
              hhId,
              listId,
              itemName: itemCtrl.text.trim(),
              quantity: qty,
            );
        ref.invalidate(householdShoppingListsProvider(hhId));
      } on ApiError catch (e) {
        if (mounted) toast(context, e.message);
      } finally {
        if (mounted) setState(() => _busy = false);
      }
    }
  }

  Future<void> _toggleItem(int hhId, int itemId) async {
    try {
      await ref.read(familyRepoProvider).toggleShoppingListItem(hhId, itemId);
      ref.invalidate(householdShoppingListsProvider(hhId));
    } on ApiError catch (e) {
      if (mounted) toast(context, e.message);
    }
  }

  @override
  Widget build(BuildContext context) {
    final hhAsync = ref.watch(currentHouseholdProvider);
    final hh = hhAsync.valueOrNull;

    if (hh == null) {
      return Scaffold(
        appBar: AppBar(title: const Text('Shopping Lists')),
        body: const StateMessage(
          icon: Icons.group_off_outlined,
          title: 'Not in a household',
          message: 'Join or create a household to use shared shopping lists.',
        ),
      );
    }

    final listsAsync = ref.watch(householdShoppingListsProvider(hh.id));

    return Scaffold(
      appBar: AppBar(
        title: const Text('Family Shopping Lists'),
        actions: [
          IconButton(
            icon: const Icon(Icons.refresh_rounded),
            onPressed: () => ref.invalidate(householdShoppingListsProvider(hh.id)),
          ),
        ],
      ),
      floatingActionButton: listsAsync.maybeWhen(
        data: (lists) => lists.isNotEmpty
            ? FloatingActionButton.extended(
                backgroundColor: DM.blue,
                icon: const Icon(Icons.add_rounded, color: Colors.white),
                label: const Text('Add Item', style: TextStyle(color: Colors.white)),
                onPressed: _busy ? null : () => _addItemDialog(hh.id, lists.first.id),
              )
            : null,
        orElse: () => null,
      ),
      body: listsAsync.when(
        loading: () => const Center(child: CircularProgressIndicator()),
        error: (e, _) => StateMessage.error(e, () => ref.invalidate(householdShoppingListsProvider(hh.id))),
        data: (lists) {
          if (lists.isEmpty) {
            return const StateMessage(
              icon: Icons.checklist_rounded,
              title: 'No shopping lists',
              message: 'Shopping lists help coordinate recurring needs and groceries across family members.',
            );
          }

          final list = lists.first;
          return ListView(
            padding: const EdgeInsets.all(16),
            children: [
              Panel(
                title: list.name,
                trailing: Text('${list.items.length} items', style: const TextStyle(color: DM.ink3)),
                child: list.items.isEmpty
                    ? const Padding(
                        padding: EdgeInsets.symmetric(vertical: 16),
                        child: Center(
                          child: Text('No items yet. Tap "+ Add Item" below!', style: TextStyle(color: DM.ink3)),
                        ),
                      )
                    : Column(
                        children: [
                          for (final item in list.items)
                            CheckboxListTile(
                              contentPadding: EdgeInsets.zero,
                              value: item.isChecked,
                              title: Text(
                                '${item.itemName} (${item.quantity})',
                                style: TextStyle(
                                  decoration: item.isChecked ? TextDecoration.lineThrough : null,
                                  color: item.isChecked ? DM.ink3 : DM.navy,
                                  fontWeight: FontWeight.w600,
                                ),
                              ),
                              subtitle: Text(
                                'Added by ${item.addedByName}${item.assignedToName != null ? ' · Assigned to ${item.assignedToName}' : ''}',
                                style: const TextStyle(fontSize: 12, color: DM.ink3),
                              ),
                              onChanged: (_) => _toggleItem(hh.id, item.id),
                            ),
                        ],
                      ),
              ),
              const SizedBox(height: 60), // Room for FAB
            ],
          );
        },
      ),
    );
  }
}

Future<bool> _confirm(BuildContext context, String title, String message, String action) async =>
    await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: Text(title, style: const TextStyle(fontWeight: FontWeight.w800)),
        content: Text(message),
        actions: [
          TextButton(onPressed: () => Navigator.pop(ctx, false), child: const Text('Cancel')),
          FilledButton(
            style: FilledButton.styleFrom(backgroundColor: DM.crit),
            onPressed: () => Navigator.pop(ctx, true),
            child: Text(action),
          ),
        ],
      ),
    ) ??
    false;
