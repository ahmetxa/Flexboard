package dev.jz6.flexboard.patches.features.writingtools

import app.morphe.patcher.patch.bytecodePatch
import dev.jz6.flexboard.patches.shared.Constants.COMPATIBILITY_GBOARD
import dev.jz6.flexboard.patches.shared.basePatch
import dev.jz6.flexboard.patches.shared.forceFlagsOn
import dev.jz6.flexboard.patches.shared.forceStringFlags
import dev.jz6.flexboard.patches.shared.lockPhenotypeFlags

/**
 * Unlocks Gboard's server-backed Writing Tools (Rewrite styles, Proofread, and Writing Tools v2 open
 * prompt) via `WRITING_TOOLS_V2_BACKEND_TYPE_GBOARD_SERVER` (`GenAiGrpcClient`) without enabling
 * on-device AICore / SAPI inference.
 *
 * ## Verified DEX & device behaviour (`18.6.3`)
 * - `Lolr;->a` (`enable_writing_tools_v2`) uses `Lodl;->m(Ljava/lang/String;Z)Lodi;` with a
 *   `0x1` (`allowOverride`) parameter; rewriting it to `Lodl;->a` switches the compiled default
 *   to `true` without needing `isolating` (per `PhenotypeFlags.kt`).
 * - `Lhqr;->a` (`writing_helper`), `Lhqr;->t` (`writing_tools`), `Lhqr;->u`
 *   (`writing_tools_enable_stable_entrance`), `Lhqr;->M` (`enable_writing_tools_for_minors`), and
 *   `Lpmi;->n` (`enable_writing_tools_v2_on_toolbar`) all share hoisted `0x0` default registers in
 *   their `<clinit>`s and therefore require `isolating`.
 * - Setting `enable_writing_tools_for_minors` (`Lhqr;->M`) makes `Lhky;->a()` publish `Lhky;->a`
 *   unconditionally, bypassing GMS `GoogleAuth.API` (`Lmtd;->b`) on resigned builds.
 * - `Lhqr;->b` (`writing_helper_supported_language_tags`, stock `"en-US"`) is rewritten to `"*"`
 *   so `Lqas` and `Lqvc` accept all languages including `tr-TR` and `en-US`.
 * - With `Lhhg;->a` (`writing_tools_enable_hybrid`) and `Lipl;->a` (`enable_on_device_proofread`)
 *   kept `false` and `Lolr;->j` (`writing_tools_v2_backend_type`) locked at stock `1L`
 *   (`GBOARD_SERVER`), `Lojs;->d` and `Lglp;->am` route Writing Tools requests directly to `Lojq;`
 *   (`GenAiGrpcClient` -> `ImagenService`), while keeping `Lolr;->X`
 *   (`writing_tools_v2_enable_prompt_download`), `Lolr;->q` (multi-role), and `Lolr;->ai`
 *   (screenshot context) locked at stock `false`.
 * - Device-verified on a non-Pixel device (`aicore=False`, `tr-TR`): Rewrite styles (Rephrase /
 *   Professional via `ImagenService/TextStylization`) work live from the server in English and
 *   Turkish, whereas server `ProofRead` returns `NOT_FOUND` and the Writing Tools v2 open prompt
 *   response format is currently incompatible (`getInstructionClassesFromAiResponse():468`); both
 *   degrade cleanly without crashing.
 */
@Suppress("unused")
val writingToolsPatch = bytecodePatch(
    name = "Writing Tools",
    description = "Unlocks Gboard's server-backed Writing Tools (Rewrite styles via GBOARD_SERVER / " +
        "GenAiGrpcClient; verified live for Rephrase and Professional) without requiring AICore " +
        "or on-device SAPI models. Server Proofread currently returns NOT_FOUND and open prompt " +
        "responses are incompatible, degrading cleanly without crashing. Off by default.",
    default = false,
) {
    compatibleWith(COMPATIBILITY_GBOARD)

    dependsOn(basePatch)

    execute {
        forceFlagsOn(
            "enable_writing_tools_v2",
            "writing_helper",
            "writing_tools",
            "writing_tools_enable_stable_entrance",
            "enable_writing_tools_for_minors",
            "enable_writing_tools_v2_on_toolbar",
            isolating = setOf(
                "writing_helper",
                "writing_tools",
                "writing_tools_enable_stable_entrance",
                "enable_writing_tools_for_minors",
                "enable_writing_tools_v2_on_toolbar",
            ),
        )

        forceStringFlags(
            mapOf(
                "writing_helper_supported_language_tags" to "*",
            ),
        )

        lockPhenotypeFlags(
            "writing_tools_v2_backend_type",
            "config_proofread",
            "writing_tools_v2_enable_prompt_download",
            "writing_tools_enable_hybrid",
            "writing_tools_v2_enable_multi_role_prompt",
            "writing_tools_v2_enable_screenshot_context",
        )
    }
}
