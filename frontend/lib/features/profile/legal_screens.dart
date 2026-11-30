import 'package:flutter/material.dart';
import 'package:url_launcher/url_launcher.dart';

import '../../core/theme.dart';

Future<void> _launchWebUrl(String url) async {
  final uri = Uri.parse(url);
  try {
    await launchUrl(uri, mode: LaunchMode.externalApplication);
  } catch (_) {}
}

/// Privacy Policy Screen with official https://iyov.ai/privacy-policy integration
class PrivacyPolicyScreen extends StatelessWidget {
  const PrivacyPolicyScreen({super.key});

  static const String liveUrl = 'https://iyov.ai/privacy-policy';

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: const Color(0xFFF8FAFC),
      appBar: AppBar(
        title: const Text('Privacy Policy'),
        centerTitle: false,
        backgroundColor: Colors.white,
        elevation: 0,
        scrolledUnderElevation: 1,
        actions: [
          IconButton(
            icon: const Icon(Icons.open_in_new_rounded, color: Color(0xFF0052D4)),
            tooltip: 'Open in browser ($liveUrl)',
            onPressed: () => _launchWebUrl(liveUrl),
          ),
        ],
      ),
      body: ListView(
        padding: const EdgeInsets.fromLTRB(16, 16, 16, 32),
        children: [
          // Live URL Header Card
          Container(
            padding: const EdgeInsets.all(18),
            decoration: BoxDecoration(
              gradient: const LinearGradient(
                colors: [Color(0xFF0F172A), Color(0xFF1E3A8A)],
                begin: Alignment.topLeft,
                end: Alignment.bottomRight,
              ),
              borderRadius: BorderRadius.circular(20),
              boxShadow: [
                BoxShadow(
                  color: const Color(0xFF1E3A8A).withValues(alpha: 0.25),
                  blurRadius: 14,
                  offset: const Offset(0, 5),
                ),
              ],
            ),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  children: [
                    Container(
                      padding: const EdgeInsets.all(10),
                      decoration: BoxDecoration(
                        color: Colors.white.withValues(alpha: 0.15),
                        borderRadius: BorderRadius.circular(12),
                      ),
                      child: const Icon(Icons.shield_rounded, color: Color(0xFF60A5FA), size: 24),
                    ),
                    const SizedBox(width: 12),
                    const Expanded(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text(
                            'Privacy Policy',
                            style: TextStyle(
                              color: Colors.white,
                              fontSize: 18,
                              fontWeight: FontWeight.w800,
                            ),
                          ),
                          SizedBox(height: 2),
                          Text(
                            'IYOV — Threshing Floor Group Pvt Limited',
                            style: TextStyle(
                              color: Colors.white70,
                              fontSize: 12,
                              fontWeight: FontWeight.w500,
                            ),
                          ),
                        ],
                      ),
                    ),
                  ],
                ),
                const SizedBox(height: 12),
                const Text(
                  'Effective: January 1, 2025 • Last Updated: June 2026',
                  style: TextStyle(color: Color(0xFF94A3B8), fontSize: 11.5, fontWeight: FontWeight.w500),
                ),
                const SizedBox(height: 14),
                // Tap to open live web link
                Material(
                  color: Colors.white.withValues(alpha: 0.12),
                  borderRadius: BorderRadius.circular(12),
                  child: InkWell(
                    onTap: () => _launchWebUrl(liveUrl),
                    borderRadius: BorderRadius.circular(12),
                    child: Padding(
                      padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 11),
                      child: Row(
                        children: [
                          const Icon(Icons.language_rounded, color: Color(0xFF93C5FD), size: 18),
                          const SizedBox(width: 10),
                          const Expanded(
                            child: Column(
                              crossAxisAlignment: CrossAxisAlignment.start,
                              children: [
                                Text(
                                  'Official Live Web Policy',
                                  style: TextStyle(color: Colors.white, fontSize: 12.5, fontWeight: FontWeight.w700),
                                ),
                                SizedBox(height: 1),
                                Text(
                                  liveUrl,
                                  style: TextStyle(
                                    color: Color(0xFF93C5FD),
                                    fontSize: 11.5,
                                    decoration: TextDecoration.underline,
                                    decorationColor: Color(0xFF93C5FD),
                                  ),
                                  overflow: TextOverflow.ellipsis,
                                ),
                              ],
                            ),
                          ),
                          const SizedBox(width: 8),
                          Container(
                            padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4),
                            decoration: BoxDecoration(
                              color: const Color(0xFF0052D4),
                              borderRadius: BorderRadius.circular(8),
                            ),
                            child: const Row(
                              mainAxisSize: MainAxisSize.min,
                              children: [
                                Text('Open', style: TextStyle(color: Colors.white, fontSize: 11, fontWeight: FontWeight.w700)),
                                SizedBox(width: 4),
                                Icon(Icons.open_in_new_rounded, color: Colors.white, size: 12),
                              ],
                            ),
                          ),
                        ],
                      ),
                    ),
                  ),
                ),
              ],
            ),
          ),
          const SizedBox(height: 16),

          // Key Highlights Summary
          Container(
            padding: const EdgeInsets.all(14),
            decoration: BoxDecoration(
              color: const Color(0xFFEFF6FF),
              borderRadius: BorderRadius.circular(16),
              border: Border.all(color: const Color(0xFFBFDBFE)),
            ),
            child: const Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  children: [
                    Icon(Icons.verified_outlined, color: Color(0xFF1D4ED8), size: 18),
                    SizedBox(width: 8),
                    Text('Summary of Key Commitments', style: TextStyle(color: Color(0xFF1E3A8A), fontWeight: FontWeight.w800, fontSize: 13.5)),
                  ],
                ),
                SizedBox(height: 8),
                Text('• We never sell your personal data to third parties.', style: TextStyle(color: Color(0xFF1E40AF), fontSize: 12.5, height: 1.4)),
                SizedBox(height: 4),
                Text('• We collect only the data needed to manage accounts, orders, and services.', style: TextStyle(color: Color(0xFF1E40AF), fontSize: 12.5, height: 1.4)),
                SizedBox(height: 4),
                Text('• You can request access, correction, or deletion of your data at any time.', style: TextStyle(color: Color(0xFF1E40AF), fontSize: 12.5, height: 1.4)),
                SizedBox(height: 4),
                Text('• Data is encrypted in transit (TLS 1.2+) and at rest (AES-256) on AWS (India ap-south-1).', style: TextStyle(color: Color(0xFF1E40AF), fontSize: 12.5, height: 1.4)),
              ],
            ),
          ),
          const SizedBox(height: 16),

          const _PolicySection(
            icon: Icons.info_outline_rounded,
            title: '1. Introduction & Platform Scope',
            content:
                'Threshing Floor Group Pvt Limited ("we", "our", or "us") operates the platform services accessible at https://iyov.ai (also at tfgverify.com) and associated sub-domains.\n\n'
                'This Privacy Policy explains what personal data we collect, why we collect it, how we use and protect it, and the rights you have over your data. It applies to all customers and users of our platform and applications.\n\n'
                'By accessing or using our services, you agree to the collection and use of information as described in this policy. If you do not agree, please discontinue use.',
          ),

          const _PolicySection(
            icon: Icons.apartment_rounded,
            title: '2. Who We Are & Controller Details',
            content:
                'Data Controller: Threshing Floor Group Pvt Limited\n\n'
                '• India Office: T-Hub, Plot No 1/C, Sy No 83/1, Raidurgam, Knowledge City Rd, Panmaktha, Hyderabad, Telangana 500032, India\n'
                '• Delivery Centre: STPI, DivyaSree Solitaire Building, 15, Inorbit Mall Road, Madhapur, Hyderabad, Telangana 500081, India\n'
                '• USA Office: 2245 Texas Drive Suite 300, Sugar Land, TX 77479, USA\n'
                '• Phone: +91 888 60 99002 | +91 888 69 19192\n'
                '• Email: connect@tfgroup.ai\n'
                '• Website: https://iyov.ai\n\n'
                'For Indian users, we comply with the Digital Personal Data Protection Act, 2023 (DPDP Act) and the Information Technology Act, 2000. For users in other jurisdictions, we adhere to applicable local privacy laws.',
          ),

          const _PolicySection(
            icon: Icons.person_search_outlined,
            title: '3. Personal Data We Collect',
            content:
                '3.1 Data You Provide Directly:\n'
                '• Identity Data: Full name, phone number, email address, and profile credentials.\n'
                '• Contact & Delivery Data: Residential and delivery addresses, saved addresses, and location coordinates.\n'
                '• Shopping & Order Data: Items browsed, cart contents, order history, and store ratings.\n'
                '• Payment Data: Billing name, address, and GST numbers (where applicable). Payment card and UPI details are securely processed by PCI-DSS compliant payment gateways and are never stored on our servers.\n'
                '• Communications: Support tickets, feedback, and messages submitted via the customer app.\n\n'
                '3.2 Data Collected Automatically:\n'
                '• Device & Browser Data: IP address, operating system, device model, and unique identifiers.\n'
                '• Usage & Log Data: Pages visited, features utilized, session duration, and server logs.\n'
                '• Push Notification Tokens: Used solely to deliver order tracking and status updates.',
          ),

          const _PolicySection(
            icon: Icons.settings_suggest_outlined,
            title: '4. How We Use Your Data',
            content:
                'We use your data strictly for legitimate operational purposes:\n\n'
                '• Creating and managing your customer account and authentication.\n'
                '• Processing orders, verifying store inventory, and dispatching deliveries.\n'
                '• Sending transactional alerts (order confirmation, live dispatch, and delivery updates).\n'
                '• Providing customer care, managing return requests, and issuing refunds.\n'
                '• Detecting and preventing unauthorized transactions, fraud, or security breaches.\n'
                '• Fulfilling legal, statutory, tax, and accounting compliance obligations.',
          ),

          const _PolicySection(
            icon: Icons.gavel_rounded,
            title: '5. Legal Basis for Processing (DPDP / GDPR)',
            content:
                'We process personal data under recognized lawful bases:\n\n'
                '• Contract Performance: Processing necessary to deliver ordered goods and services.\n'
                '• Legitimate Interests: Platform integrity, fraud prevention, and performance enhancement.\n'
                '• Consent: Where you have given explicit consent, which you may withdraw at any time.\n'
                '• Legal Obligation: Compliance with applicable laws and statutory requirements.',
          ),

          const _PolicySection(
            icon: Icons.share_outlined,
            title: '6. Data Sharing & Third Parties',
            content:
                'We do not sell your personal data. We share information only as follows:\n\n'
                '• Fulfillment & Delivery Partners: Minimal delivery details (recipient name, address, and contact number) are shared strictly to fulfill and deliver orders.\n'
                '• Cloud Infrastructure: Hosted on Amazon Web Services (AWS) data centres in India (ap-south-1) with enterprise security.\n'
                '• Payment Gateways: Authorized, PCI-DSS compliant processors for secure payment settlement.\n'
                '• Legal & Regulatory Disclosures: When required by law, court order, or governmental authorities.',
          ),

          const _PolicySection(
            icon: Icons.lock_clock_outlined,
            title: '7. Data Retention & Erasure',
            content:
                'We retain personal data only for as long as necessary for business, customer support, and statutory requirements:\n\n'
                '• Account Data: Maintained during active account status plus statutory periods following closure.\n'
                '• Order & Tax Records: Retained in accordance with Indian commercial and tax statutes.\n'
                '• Security Logs: Anonymized after 90 days; deleted within 12 months.\n'
                '• Upon retention expiry, records are permanently deleted or securely anonymized.',
          ),

          const _PolicySection(
            icon: Icons.security_rounded,
            title: '8. Security Measures',
            content:
                'We maintain rigorous technical and organizational safeguards:\n\n'
                '• Encryption: End-to-end encryption in transit (TLS 1.2+) and sensitive data encryption at rest (AES-256).\n'
                '• Access Controls: Role-based access control (RBAC), multi-factor authentication, and strict least-privilege policies.\n'
                '• Infrastructure Protection: Virtual Private Clouds (VPC), firewalls, regular security audits, and penetration tests.',
          ),

          const _PolicySection(
            icon: Icons.verified_user_outlined,
            title: '9. Your Rights & Account Deletion',
            content:
                'Under the DPDP Act 2023 and applicable privacy frameworks, you have the right to:\n\n'
                '• Access & Correction: View and update your profile information in Account Settings.\n'
                '• Data Portability: Request an export of your personal information.\n'
                '• Account & Data Deletion: Request account deletion directly in Account Security or by writing to connect@tfgroup.ai.\n'
                '• Consent Withdrawal: Opt out of non-essential communications at any time.',
          ),

          const _PolicySection(
            icon: Icons.support_agent_rounded,
            title: '10. Grievance Redressal (India)',
            content:
                'In accordance with the Information Technology Act, 2000 and the DPDP Act 2023:\n\n'
                '• Grievance Officer: Privacy & Compliance Team\n'
                '• Email: grievance@tfgroup.ai\n'
                '• Response Time: Within 30 days of receipt of grievance\n\n'
                'You may also contact: connect@tfgroup.ai | +91 888 60 99002',
          ),

          const _PolicySection(
            icon: Icons.contact_mail_outlined,
            title: '11. Contact Us',
            content:
                'Threshing Floor Group Pvt Limited\n\n'
                '• Website: https://iyov.ai\n'
                '• Email: connect@tfgroup.ai\n'
                '• Phone: +91 888 60 99002 | +91 888 69 19192\n'
                '• India Office: T-Hub, Plot No 1/C, Sy No 83/1, Raidurgam, Knowledge City Rd, Hyderabad, Telangana 500032, India\n'
                '• USA Office: 2245 Texas Drive Suite 300, Sugar Land, TX 77479, USA',
          ),

          const SizedBox(height: 12),

          // External Link Action Button
          OutlinedButton.icon(
            style: OutlinedButton.styleFrom(
              foregroundColor: const Color(0xFF0052D4),
              side: const BorderSide(color: Color(0xFFBFDBFE)),
              backgroundColor: Colors.white,
              padding: const EdgeInsets.symmetric(vertical: 14),
              shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16)),
            ),
            onPressed: () => _launchWebUrl(liveUrl),
            icon: const Icon(Icons.open_in_new_rounded, size: 18),
            label: const Text(
              'View Live on iyov.ai/privacy-policy',
              style: TextStyle(fontWeight: FontWeight.w700, fontSize: 14),
            ),
          ),
        ],
      ),
    );
  }
}

/// Terms of Service Screen with official https://iyov.ai/terms-of-service integration
class TermsOfServiceScreen extends StatelessWidget {
  const TermsOfServiceScreen({super.key});

  static const String liveUrl = 'https://iyov.ai/terms-of-service';

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: const Color(0xFFF8FAFC),
      appBar: AppBar(
        title: const Text('Terms of Service'),
        centerTitle: false,
        backgroundColor: Colors.white,
        elevation: 0,
        scrolledUnderElevation: 1,
        actions: [
          IconButton(
            icon: const Icon(Icons.open_in_new_rounded, color: Color(0xFF0052D4)),
            tooltip: 'Open in browser ($liveUrl)',
            onPressed: () => _launchWebUrl(liveUrl),
          ),
        ],
      ),
      body: ListView(
        padding: const EdgeInsets.fromLTRB(16, 16, 16, 32),
        children: [
          // Live URL Header Card
          Container(
            padding: const EdgeInsets.all(18),
            decoration: BoxDecoration(
              gradient: const LinearGradient(
                colors: [Color(0xFF0F172A), Color(0xFF312E81)],
                begin: Alignment.topLeft,
                end: Alignment.bottomRight,
              ),
              borderRadius: BorderRadius.circular(20),
              boxShadow: [
                BoxShadow(
                  color: const Color(0xFF312E81).withValues(alpha: 0.25),
                  blurRadius: 14,
                  offset: const Offset(0, 5),
                ),
              ],
            ),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  children: [
                    Container(
                      padding: const EdgeInsets.all(10),
                      decoration: BoxDecoration(
                        color: Colors.white.withValues(alpha: 0.15),
                        borderRadius: BorderRadius.circular(12),
                      ),
                      child: const Icon(Icons.description_rounded, color: Color(0xFFA5B4FC), size: 24),
                    ),
                    const SizedBox(width: 12),
                    const Expanded(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text(
                            'Terms of Service',
                            style: TextStyle(
                              color: Colors.white,
                              fontSize: 18,
                              fontWeight: FontWeight.w800,
                            ),
                          ),
                          SizedBox(height: 2),
                          Text(
                            'IYOV — Threshing Floor Group Pvt Limited',
                            style: TextStyle(
                              color: Colors.white70,
                              fontSize: 12,
                              fontWeight: FontWeight.w500,
                            ),
                          ),
                        ],
                      ),
                    ),
                  ],
                ),
                const SizedBox(height: 12),
                const Text(
                  'Effective: January 1, 2025 • Last Updated: June 2026',
                  style: TextStyle(color: Color(0xFF94A3B8), fontSize: 11.5, fontWeight: FontWeight.w500),
                ),
                const SizedBox(height: 14),
                Material(
                  color: Colors.white.withValues(alpha: 0.12),
                  borderRadius: BorderRadius.circular(12),
                  child: InkWell(
                    onTap: () => _launchWebUrl(liveUrl),
                    borderRadius: BorderRadius.circular(12),
                    child: Padding(
                      padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 11),
                      child: Row(
                        children: [
                          const Icon(Icons.language_rounded, color: Color(0xFFA5B4FC), size: 18),
                          const SizedBox(width: 10),
                          const Expanded(
                            child: Column(
                              crossAxisAlignment: CrossAxisAlignment.start,
                              children: [
                                Text(
                                  'Official Live Web Terms',
                                  style: TextStyle(color: Colors.white, fontSize: 12.5, fontWeight: FontWeight.w700),
                                ),
                                SizedBox(height: 1),
                                Text(
                                  liveUrl,
                                  style: TextStyle(
                                    color: Color(0xFFA5B4FC),
                                    fontSize: 11.5,
                                    decoration: TextDecoration.underline,
                                    decorationColor: Color(0xFFA5B4FC),
                                  ),
                                  overflow: TextOverflow.ellipsis,
                                ),
                              ],
                            ),
                          ),
                          const SizedBox(width: 8),
                          Container(
                            padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4),
                            decoration: BoxDecoration(
                              color: const Color(0xFF4338CA),
                              borderRadius: BorderRadius.circular(8),
                            ),
                            child: const Row(
                              mainAxisSize: MainAxisSize.min,
                              children: [
                                Text('Open', style: TextStyle(color: Colors.white, fontSize: 11, fontWeight: FontWeight.w700)),
                                SizedBox(width: 4),
                                Icon(Icons.open_in_new_rounded, color: Colors.white, size: 12),
                              ],
                            ),
                          ),
                        ],
                      ),
                    ),
                  ),
                ),
              ],
            ),
          ),
          const SizedBox(height: 16),

          const _PolicySection(
            icon: Icons.handshake_outlined,
            title: '1. Acceptance of Terms',
            content:
                'These Terms of Service ("Terms") constitute a legally binding agreement between you and Threshing Floor Group Pvt Limited ("Company", "we", "us", or "our") governing your access to and use of our platform and applications accessible at https://iyov.ai and related services.\n\n'
                'By registering an account, accessing, or placing orders on the application, you agree to be bound by these Terms and our Privacy Policy. If you do not agree, do not use the application.',
          ),

          const _PolicySection(
            icon: Icons.apps_rounded,
            title: '2. Description of Services',
            content:
                'We provide an integrated e-commerce and retail platform connecting customers with nearest fulfillment centers and retail branches for product discovery, orders, electronic payments, and doorstep deliveries.\n\n'
                'We reserve the right to modify, enhance, or discontinue any feature with reasonable notice where feasible.',
          ),

          const _PolicySection(
            icon: Icons.manage_accounts_outlined,
            title: '3. Account Registration & Responsibilities',
            content:
                '• You must provide accurate, complete, and current information when creating an account.\n'
                '• You are responsible for safeguarding your login credentials and one-time passwords (OTP).\n'
                '• You must notify us immediately at connect@tfgroup.ai of any unauthorized access to your account.\n'
                '• We are not liable for losses resulting from failure to maintain credential confidentiality.',
          ),

          const _PolicySection(
            icon: Icons.shopping_bag_outlined,
            title: '4. Orders, Catalog & Pricing',
            content:
                '• Hyperlocal Pricing: Product prices, promotions, and availability reflect live stock at your selected store.\n'
                '• Order Acceptance: Order placement constitutes an offer to purchase. Acceptance occurs when an order is confirmed by the store for dispatch.\n'
                '• Substitutions & Weight Variances: Fresh produce and packaged items sold by weight may carry slight variances; itemized invoices reflect final fulfilled weights.',
          ),

          const _PolicySection(
            icon: Icons.payments_outlined,
            title: '5. Payments & Billing',
            content:
                '• Digital Payments: Supported via UPI, Net Banking, credit/debit cards processed through secure, PCI-DSS compliant gateways.\n'
                '• Cash on Delivery: Available for eligible orders and delivery addresses.\n'
                '• Invoicing: Comprehensive GST tax invoices are provided electronically upon delivery completion.',
          ),

          const _PolicySection(
            icon: Icons.assignment_return_outlined,
            title: '6. Returns, Cancellations & Refunds',
            content:
                '• Doorstep Quality Verification: Customers are encouraged to verify perishable items upon delivery.\n'
                '• Return Window: Non-perishable packaged items can be returned within eligible return windows via Account > Returns.\n'
                '• Refunds: Approved refunds are processed to the original payment method within standard banking timelines (typically 3–5 business days).',
          ),

          const _PolicySection(
            icon: Icons.copyright_outlined,
            title: '7. Intellectual Property',
            content:
                'The platform, logos, algorithms, and application designs are the exclusive intellectual property of Threshing Floor Group Pvt Limited. Unauthorized copying, decompilation, or scraping without written consent is strictly prohibited.',
          ),

          const _PolicySection(
            icon: Icons.shield_outlined,
            title: '8. Limitation of Liability',
            content:
                'To the maximum extent permitted by applicable law, Threshing Floor Group Pvt Limited shall not be liable for indirect, incidental, or consequential damages resulting from service usage or delivery delays caused by events beyond reasonable control (such as severe weather, roadblocks, or system outages).',
          ),

          const _PolicySection(
            icon: Icons.gavel_rounded,
            title: '9. Governing Law & Dispute Resolution',
            content:
                'These Terms are governed by and construed in accordance with the laws of India. Any disputes arising out of or related to these Terms shall be subject to the exclusive jurisdiction of the competent courts in Hyderabad, Telangana, India.',
          ),

          const _PolicySection(
            icon: Icons.contact_phone_outlined,
            title: '10. Contact Information',
            content:
                'Threshing Floor Group Pvt Limited\n\n'
                '• Website: https://iyov.ai\n'
                '• Terms: https://iyov.ai/terms-of-service\n'
                '• Email: connect@tfgroup.ai\n'
                '• Phone: +91 888 60 99002 | +91 888 69 19192\n'
                '• India Office: T-Hub, Hyderabad, Telangana 500032, India\n'
                '• USA Office: 2245 Texas Drive Suite 300, Sugar Land, TX 77479, USA',
          ),

          const SizedBox(height: 12),

          // External Link Action Button
          OutlinedButton.icon(
            style: OutlinedButton.styleFrom(
              foregroundColor: const Color(0xFF4338CA),
              side: const BorderSide(color: Color(0xFFC7D2FE)),
              backgroundColor: Colors.white,
              padding: const EdgeInsets.symmetric(vertical: 14),
              shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16)),
            ),
            onPressed: () => _launchWebUrl(liveUrl),
            icon: const Icon(Icons.open_in_new_rounded, size: 18),
            label: const Text(
              'View Live on iyov.ai/terms-of-service',
              style: TextStyle(fontWeight: FontWeight.w700, fontSize: 14),
            ),
          ),
        ],
      ),
    );
  }
}

class _PolicySection extends StatelessWidget {
  const _PolicySection({
    required this.icon,
    required this.title,
    required this.content,
  });

  final IconData icon;
  final String title;
  final String content;

  @override
  Widget build(BuildContext context) {
    return Container(
      margin: const EdgeInsets.only(bottom: 12),
      decoration: BoxDecoration(
        color: Colors.white,
        borderRadius: BorderRadius.circular(16),
        border: Border.all(color: const Color(0xFFE2E8F0)),
        boxShadow: [
          BoxShadow(
            color: const Color(0xFF0F1E38).withValues(alpha: 0.02),
            blurRadius: 6,
            offset: const Offset(0, 2),
          ),
        ],
      ),
      child: Theme(
        data: Theme.of(context).copyWith(dividerColor: Colors.transparent),
        child: ExpansionTile(
          initiallyExpanded: true,
          tilePadding: const EdgeInsets.symmetric(horizontal: 16, vertical: 4),
          leading: Container(
            width: 36,
            height: 36,
            decoration: BoxDecoration(
              color: const Color(0xFFF1F5F9),
              borderRadius: BorderRadius.circular(10),
            ),
            alignment: Alignment.center,
            child: Icon(icon, color: DM.blue, size: 20),
          ),
          title: Text(
            title,
            style: const TextStyle(
              fontSize: 14.5,
              fontWeight: FontWeight.w700,
              color: Color(0xFF1E293B),
            ),
          ),
          childrenPadding: const EdgeInsets.fromLTRB(16, 0, 16, 16),
          children: [
            Text(
              content,
              style: const TextStyle(
                fontSize: 13,
                height: 1.55,
                color: Color(0xFF475569),
              ),
            ),
          ],
        ),
      ),
    );
  }
}
