package dev.jz6.flexboard.patches.features.translate

import app.morphe.patcher.patch.bytecodePatch
import dev.jz6.flexboard.patches.shared.Constants.COMPATIBILITY_GBOARD
import dev.jz6.flexboard.patches.shared.basePatch
import dev.jz6.flexboard.patches.shared.forceFlagsOn
import dev.jz6.flexboard.patches.shared.lockPhenotypeFlags

/**
 * Exposes Gboard's built-in on-device translation path (`offline_translate`).
 *
 * ## Verified DEX behaviour (`18.6.3`)
 * - `Lkfp;->B:Lodi;` declares `offline_translate` (`Lodl;->a(Ljava/lang/String;Z)Lodi;`, stock
 *   default `false`) with an unshared `const/4 v1, #0` register and zero branches in `<clinit>`.
 * - `Lkfp;->fw(Loyq;Landroid/view/inputmethod/EditorInfo;ZLjava/util/Map;Loax;)Z` is the sole
 *   reader: when `Build.VERSION.SDK_INT >= 31` and `Lkfp;->B` is `true`, it wraps
 *   `Lcom/google/android/apps/inputmethod/libs/translate/SystemTranslateProvider;` inside `Lkeb;`
 *   alongside the online `GoogleCloudTranslator` (`Lkdy;`).
 * - `Lkey;->a:Lodi;` (`config_translate`, stock default `true`) gates module registration for
 *   `Lkfp;`, so it is locked via [lockPhenotypeFlags] alongside `offline_translate` to prevent
 *   Play Services Phenotype sync or `flag_value` reloads from overriding either layer.
 * - `SystemTranslateProvider` queries `Context.getSystemService("translation")`
 *   (`android.view.translation.TranslationManager`) for `STATE_ON_DEVICE == 3` capabilities and
 *   handles `RuntimeException` / `Exception` failures via `FluentFuture` fallback.
 *
 * ## Runtime requirements & opt-in status
 * Requires Android 12+ (`SDK_INT >= 31`), on-device translation language packs provided by the
 * system translation service (e.g., Android System Intelligence), and an explicit source language
 * (not Auto-detect); pairs without local packs fall back to online translation. Verified on a
 * non-Pixel device with zero crashes (`SystemTranslateProvider` instantiated and falls back cleanly
 * to online translation when the ROM lacks a system translation service); kept `default = false`
 * because on-device packs depend on the device's system translation service.
 */
@Suppress("unused")
val offlineTranslatePatch = bytecodePatch(
    name = "Offline Translate",
    description = "Enables Gboard's on-device translation path using Android 12+'s system " +
        "TranslationManager instead of requiring network access for every request. Requires " +
        "downloaded on-device language packs from the device's system translation service (e.g. " +
        "Android System Intelligence) and an explicit source language (not Auto-detect); pairs " +
        "without local packs fall back to online translation. Off by default.",
    default = false,
) {
    compatibleWith(COMPATIBILITY_GBOARD)

    dependsOn(basePatch)

    execute {
        forceFlagsOn(
            "offline_translate",
        )

        lockPhenotypeFlags(
            "config_translate",
        )
    }
}
