import java.util.Properties

plugins {
    id("com.android.application")
    id("kotlin-android")
    // The Flutter Gradle Plugin must be applied after the Android and Kotlin Gradle plugins.
    id("dev.flutter.flutter-gradle-plugin")
}

// Release signing: android/key.properties (storeFile, storePassword, keyAlias, keyPassword) points at an upload keystore
// kept outside source control (both are git-ignored). Without it, release builds fall back to the debug key and must
// not be uploaded to Google Play.
val keystoreProperties = Properties().apply {
    val f = rootProject.file("key.properties")
    if (f.exists()) f.inputStream().use { load(it) }
}

// Local environment variables: customer_app/.env (never committed, git-ignored)
fun loadDotEnv(file: File): Map<String, String> {
    if (!file.exists() || !file.isFile) return emptyMap()
    val map = mutableMapOf<String, String>()
    file.bufferedReader().useLines { lines ->
        for (rawLine in lines) {
            val line = rawLine.trim()
            if (line.isEmpty() || line.startsWith("#")) continue
            val eqIdx = line.indexOf('=')
            if (eqIdx > 0) {
                val key = line.substring(0, eqIdx).trim()
                var value = line.substring(eqIdx + 1).trim()
                if ((value.startsWith("\"") && value.endsWith("\"") && value.length >= 2) ||
                    (value.startsWith("'") && value.endsWith("'") && value.length >= 2)) {
                    value = value.substring(1, value.length - 1)
                }
                map[key] = value
            }
        }
    }
    return map
}

val dotEnvFile = rootProject.file("../.env").takeIf { it.exists() }
    ?: rootProject.file(".env").takeIf { it.exists() }
val dotEnv = dotEnvFile?.let { loadDotEnv(it) } ?: emptyMap()

android {
    namespace = "com.dealsmart.dealsmart_customer"
    compileSdk = flutter.compileSdkVersion
    ndkVersion = flutter.ndkVersion

    compileOptions {
        isCoreLibraryDesugaringEnabled = true   // flutter_local_notifications
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = JavaVersion.VERSION_17.toString()
    }

    defaultConfig {
        // Permanent once published to Google Play: change only with explicit approval, before the first upload.
        applicationId = "com.dealsmart.dealsmart_customer"
        // You can update the following values to match your application needs.
        // For more information, see: https://flutter.dev/to/review-gradle-config.
        minSdk = flutter.minSdkVersion
        targetSdk = flutter.targetSdkVersion
        versionCode = flutter.versionCode
        versionName = flutter.versionName

        // Google Maps API Key configuration precedence:
        // 1. Gradle Project Property: -PMAPS_API_KEY=... (CI/CD override)
        // 2. System Environment Variable: MAPS_API_KEY=... (shell/container override)
        // 3. Local customer_app/.env file: MAPS_API_KEY=... (local developer default)
        val mapsApiKey = (project.findProperty("MAPS_API_KEY") as? String)?.trim()?.takeIf { it.isNotEmpty() }
            ?: System.getenv("MAPS_API_KEY")?.trim()?.takeIf { it.isNotEmpty() }
            ?: dotEnv["MAPS_API_KEY"]?.trim()?.takeIf { it.isNotEmpty() }
            ?: ""

        manifestPlaceholders["MAPS_API_KEY"] = mapsApiKey
    }

    signingConfigs {
        if (keystoreProperties.containsKey("storeFile")) {
            create("release") {
                storeFile = file(keystoreProperties.getProperty("storeFile"))
                storePassword = keystoreProperties.getProperty("storePassword")
                keyAlias = keystoreProperties.getProperty("keyAlias")
                keyPassword = keystoreProperties.getProperty("keyPassword")
            }
        }
    }

    buildTypes {
        release {
            signingConfig = if (keystoreProperties.containsKey("storeFile")) signingConfigs.getByName("release")
                            else signingConfigs.getByName("debug")
            // Razorpay Checkout SDK keep rules (R8 would otherwise strip classes it loads reflectively)
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
        }
    }
}

flutter {
    source = "../.."
}

dependencies {
    coreLibraryDesugaring("com.android.tools:desugar_jdk_libs:2.1.4")
}
