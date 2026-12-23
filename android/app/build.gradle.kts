plugins {
    id("com.android.application")
    id("com.chaquo.python")
}

fun prop(name: String): String? = findProperty(name) as String?

android {
    namespace = "rdbot.phone"
    compileSdk = 36
    buildToolsVersion = "36.0.0"
    enableKotlin = false            // 全是 Java，不用 AGP 9 內建的 Kotlin

    defaultConfig {
        applicationId = "rdbot.phone"
        minSdk = 26
        targetSdk = 34              // 35 以上會強制畫到狀態列底下
        versionCode = prop("versionCode")?.toInt() ?: 1
        versionName = prop("versionName") ?: "dev"
        ndk {
            abiFilters += (prop("abi") ?: "arm64-v8a").split(",")
        }
    }

    buildTypes {
        getByName("release") {
            isMinifyEnabled = false
            signingConfig = signingConfigs.getByName("debug")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}

chaquopy {
    defaultConfig {
        version = "3.13"
        prop("buildPython")?.let { buildPython(it) }
        pip {
            install("numpy==1.26.2")
            install("pillow==11.0.0")
        }
    }
}
