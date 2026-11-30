import 'package:flutter/material.dart';
import 'package:go_router/go_router.dart';

import '../../core/theme.dart';
import '../../core/ui.dart';

/// Help & support: support requests (tickets answered by DealsMart staff in the app), order complaints, returns.
/// No phone numbers or addresses are invented here.
class HelpScreen extends StatelessWidget {
  const HelpScreen({super.key});
  @override
  Widget build(BuildContext context) {
    Widget item(IconData icon, String title, String body, String? action, String? route) => Panel(child: Row(
          crossAxisAlignment: CrossAxisAlignment.start, children: [
            Icon(icon, color: DM.blue), const SizedBox(width: 12),
            Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Text(title, style: const TextStyle(fontWeight: FontWeight.w800)),
              const SizedBox(height: 2),
              Text(body, style: const TextStyle(color: DM.ink2, height: 1.4)),
              if (action != null) TextButton(style: TextButton.styleFrom(padding: EdgeInsets.zero), onPressed: () => context.push(route!), child: Text(action)),
            ])),
          ]));
    return Scaffold(
      appBar: AppBar(title: const Text('Help & support')),
      body: ListView(padding: const EdgeInsets.all(16), children: [
        item(Icons.support_agent_rounded, 'Ask DealsMart support', 'Send a message to our team and follow the conversation in the app.',
            'Contact support', '/support/new'),
        item(Icons.support_agent_rounded, 'A problem with an order', 'Open the order and choose "Feedback or complaint". The store replies in the app and you can follow the status there.',
            'Go to my orders', '/orders'),
        item(Icons.assignment_return_outlined, 'Returns and refunds', 'Delivered items can be returned from the order page within the return window. Track the refund on the return.',
            'My returns', '/returns'),
        item(Icons.cancel_outlined, 'Cancel an order', 'Orders can be cancelled until the store confirms them; after that you can request a cancellation until the order leaves the store.', null, null),
        item(Icons.lock_outline_rounded, 'Payments', 'Online payments are processed by Razorpay. An order counts as paid only after DealsMart confirms the payment; if a payment is still being confirmed you are never charged twice.', null, null),
        item(Icons.workspace_premium_outlined, 'Membership', 'Membership benefits apply automatically at checkout while your membership is active.', 'My membership', '/membership'),
      ]),
    );
  }
}
