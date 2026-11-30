/// Environment configuration (compile-time, never secrets):
///   flutter run --dart-define=API_BASE_URL=https://api.example.com --dart-define=ORG_CODE=DM
/// Local development defaults to the FastAPI dev server. Non-local URLs must be HTTPS (checked at startup).
class AppConfig {
  const AppConfig({required this.apiBaseUrl, required this.orgCode});

  final String apiBaseUrl;
  final String orgCode;

  static AppConfig fromEnvironment() {
    const base = String.fromEnvironment('API_BASE_URL', defaultValue: 'http://10.0.2.2:8000');
    const org = String.fromEnvironment('ORG_CODE', defaultValue: 'DM');
    final cfg = AppConfig(apiBaseUrl: base, orgCode: org);
    cfg.validate();
    return cfg;
  }

  static bool isLocalHost(String host) =>
      host == 'localhost' || host == '127.0.0.1' || host == '10.0.2.2' || host.endsWith('.local');

  /// Plain HTTP is only allowed for local development hosts (emulator loopback, localhost).
  void validate() {
    final uri = Uri.parse(apiBaseUrl);
    if (uri.scheme != 'https' && !isLocalHost(uri.host)) {
      throw StateError('API_BASE_URL must use HTTPS outside local development');
    }
  }
}
