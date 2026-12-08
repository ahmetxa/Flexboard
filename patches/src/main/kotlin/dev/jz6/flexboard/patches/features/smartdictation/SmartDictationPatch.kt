package dev.jz6.flexboard.patches.features.smartdictation

import app.morphe.patcher.Fingerprint
import app.morphe.patcher.extensions.InstructionExtensions.addInstruction
import app.morphe.patcher.extensions.InstructionExtensions.instructions
import app.morphe.patcher.extensions.InstructionExtensions.replaceInstruction
import app.morphe.patcher.patch.bytecodePatch
import app.morphe.patcher.util.proxy.mutableTypes.MutableMethod
import com.android.tools.smali.dexlib2.AccessFlags
import com.android.tools.smali.dexlib2.iface.instruction.OffsetInstruction
import com.android.tools.smali.dexlib2.iface.instruction.OneRegisterInstruction
import com.android.tools.smali.dexlib2.iface.instruction.ReferenceInstruction
import com.android.tools.smali.dexlib2.iface.reference.TypeReference
import dev.jz6.flexboard.patches.shared.Constants.COMPATIBILITY_GBOARD
import dev.jz6.flexboard.patches.shared.PACKED_INVOKE_REGISTER_LIMIT
import dev.jz6.flexboard.patches.shared.assertRegisterCount
import dev.jz6.flexboard.patches.shared.basePatch
import dev.jz6.flexboard.patches.shared.branchTargetIndex
import dev.jz6.flexboard.patches.shared.callsMethod
import dev.jz6.flexboard.patches.shared.codeAddresses
import dev.jz6.flexboard.patches.shared.destinationRegisterOrNull
import dev.jz6.flexboard.patches.shared.destinationRegistersOrEmpty
import dev.jz6.flexboard.patches.shared.flagHolderClinit
import dev.jz6.flexboard.patches.shared.forceFlagsOn
import dev.jz6.flexboard.patches.shared.invokeRegisterAt
import dev.jz6.flexboard.patches.shared.lockPhenotypeFlags
import dev.jz6.flexboard.patches.shared.longFlagCallIndex
import dev.jz6.flexboard.patches.shared.opcodeName
import dev.jz6.flexboard.patches.shared.registersRead
import dev.jz6.flexboard.patches.shared.sole
import dev.jz6.flexboard.patches.shared.stringOrNull
import dev.jz6.flexboard.patches.shared.toDescriptor
import dev.jz6.flexboard.patches.shared.usesField

private const val SE_EVALUATOR_CLASS = "Lvbx;"
private const val SE_RESULT_CLASS = "Lsxh;"
private const val SE_REASON_CLASS = "Lsxf;"
private const val SE_EVAL_METHOD = "$SE_EVALUATOR_CLASS->e()$SE_RESULT_CLASS"
private const val SE_EVAL_REGISTERS = 7

private const val PIXEL_2025_SUPPLIER_FIELD = "$SE_EVALUATOR_CLASS->f:Ljava/lang/Object;"
private const val SUPPLIER_GET = "Lwbb;->get()Ljava/lang/Object;"
private const val BOOLEAN_VALUE = "Ljava/lang/Boolean;->booleanValue()Z"
private const val UNSUPPORTED_DEVICE_LOG =
    "Speech enhancement is disabled because device model is not supported [SD]"
private const val UNSUPPORTED_DEVICE_REASON = "$SE_REASON_CLASS->c:$SE_REASON_CLASS"
private const val TTS_PACKAGE = "com.google.android.tts"
private const val AICORE_PACKAGE = "com.google.android.aicore"

private const val ASR_POLICY_FLAG = "asr_enhancement_policy"
private const val POLICY_ENUM_CLASS = "Luxo;"
private const val POLICY_DEFAULT_FIELD = "$POLICY_ENUM_CLASS->a:$POLICY_ENUM_CLASS"
private const val POLICY_VALUE_FIELD = "$POLICY_ENUM_CLASS->e:I"

private fun speechEnhancementEligibilityFingerprint() = Fingerprint(
    definingClass = SE_EVALUATOR_CLASS,
    name = "e",
    parameters = emptyList(),
    returnType = SE_RESULT_CLASS,
)

/**
 * Unlocks Gboard's consolidated in-process Smart Dictation (`NgaExtension`) with S3 fallback and
 * removes the `PIXEL_2025_EXPERIENCE` device gate for Speech Enhancement while preserving the
 * `com.google.android.tts` and `com.google.android.aicore` safety checks.
 *
 * ## Verified DEX behaviour (`18.6.3`)
 * - Consolidated Smart Dictation runs in-process (`Liml;` -> `Lsll;` -> `Lsmz;`/`Lstp;`) without
 *   any external `com.google.android.googlequicksearchbox` Binder handshake.
 * - Resigned monolithic APKs lack `libdictation_jni.so` (`dictation_feature_split`). Enabling
 *   `disable_advanced_features_in_smart_dictation` (`Lsbr;->O`) propagates `Leqh;->H/I/J = true`
 *   in `Limv;->a()`, skipping the `Lsmi;->a()` native-split check in `Lsmz;->j` and missing MDD
 *   dictation packs (`Lsdx;` in `Lsmz;->d`), while `enable_s3_as_fallback_in_smart_dictation`
 *   (`Lsbr;->M`) routes ASR through S3 (`Lsva;` / `speechs3proto2-pa.googleapis.com`) when SBG
 *   (`com.google.android.tts`) is unavailable or the locale is outside SBG's allowlist.
 * - `enable_nga` (`Liix;->a`), `enable_advanced_features_in_consolidated_sd_stack` (`Lsbr;->R`),
 *   and `support_sd_on_all_imes` (`Lsbr;->U`) activate `NgaExtension` (`Lijx;`) and surface
 *   Assistant voice typing (`0x7f14092b`) and Auto-punctuation (`0x7f14092c`) in Voice settings
 *   (`Lezt;->d`).
 * - `Lvbx;->e()Lsxh;` checks `Lrhf;(ctx, 15)` (`PIXEL_2025_EXPERIENCE`, stored in `Lvbx;->f`)
 *   and `Lsbr;->i` (`asr_enhancement_policy`), which is compiled via `Luxo;->a.e` + `int-to-long`
 *   rather than a `const-wide` literal. Setting `asr_enhancement_policy` to `1`
 *   (`FALLBACK_ON_LOW_CONFIDENCE`) and overriding `Lvbx;->f`'s `booleanValue()` result to `true`
 *   unlocks Speech Enhancement on devices that have compatible `com.google.android.tts` and
 *   `com.google.android.aicore` packages while keeping both version checks intact.
 * - All forced flags share hoisted `0x0` registers in `Liix;-><clinit>()` and `Lsbr;-><clinit>()`
 *   and are isolated and locked via `FlagLocking`.
 */
@Suppress("unused")
val smartDictationPatch = bytecodePatch(
    name = "Smart Dictation",
    description = "Enables Gboard's consolidated Smart Dictation (NgaExtension) with S3 cloud " +
        "fallback (bypassing the missing dictation_feature_split native library) and removes the " +
        "Pixel 2025 feature check from Speech Enhancement while keeping Google TTS and AICore " +
        "version checks intact. Off by default.",
    default = false,
) {
    compatibleWith(COMPATIBILITY_GBOARD)

    dependsOn(basePatch)

    execute {
        forceFlagsOn(
            "enable_nga",
            "enable_advanced_features_in_consolidated_sd_stack",
            "enable_s3_as_fallback_in_smart_dictation",
            "disable_advanced_features_in_smart_dictation",
            "support_sd_on_all_imes",
            "enable_speech_enhancement_for_multilang_users",
            isolating = setOf(
                "enable_nga",
                "enable_advanced_features_in_consolidated_sd_stack",
                "enable_s3_as_fallback_in_smart_dictation",
                "disable_advanced_features_in_smart_dictation",
                "support_sd_on_all_imes",
                "enable_speech_enhancement_for_multilang_users",
            ),
        )

        flagHolderClinit(ASR_POLICY_FLAG).forceAsrEnhancementPolicy()
        lockPhenotypeFlags(ASR_POLICY_FLAG)

        speechEnhancementEligibilityFingerprint().method.bypassPixelExperienceGate()
    }
}

private fun MutableMethod.forceAsrEnhancementPolicy() {
    val descriptor = toDescriptor()
    val body = instructions.toList()
    val nameIndex = body.withIndex()
        .filter { (_, insn) -> insn.stringOrNull() == ASR_POLICY_FLAG }
        .sole { "Expected one \"$ASR_POLICY_FLAG\" literal in $descriptor, found $it" }
        .index

    val callIndex = longFlagCallIndex(body, nameIndex)
        ?: error("\"$ASR_POLICY_FLAG\" in $descriptor is no longer followed by Lodl;->c(Ljava/lang/String;J)Lodi;")
    check(callIndex == nameIndex + 2) {
        "\"$ASR_POLICY_FLAG\" in $descriptor changed spacing before Lodl;->c (callIndex=$callIndex, nameIndex=$nameIndex)"
    }
    check(nameIndex >= 2) {
        "\"$ASR_POLICY_FLAG\" in $descriptor is missing Luxo;->a.e setup"
    }
    check(body[nameIndex - 2].opcodeName() == "SGET_OBJECT" && body[nameIndex - 2].usesField(POLICY_DEFAULT_FIELD)) {
        "\"$ASR_POLICY_FLAG\" in $descriptor no longer reads $POLICY_DEFAULT_FIELD at index ${nameIndex - 2}"
    }
    check(body[nameIndex - 1].opcodeName() == "IGET" && body[nameIndex - 1].usesField(POLICY_VALUE_FIELD)) {
        "\"$ASR_POLICY_FLAG\" in $descriptor no longer reads $POLICY_VALUE_FIELD at index ${nameIndex - 1}"
    }

    val lowReg = body[callIndex].invokeRegisterAt(1)
    check(lowReg in 0..255) {
        "\"$ASR_POLICY_FLAG\" in $descriptor uses v$lowReg outside 8-bit const-wide/16 range"
    }
    val convertInsn = body[nameIndex + 1]
    check(convertInsn.opcodeName() == "INT_TO_LONG" && convertInsn.destinationRegisterOrNull() == lowReg) {
        "\"$ASR_POLICY_FLAG\" in $descriptor no longer converts enum id via int-to-long into v$lowReg"
    }

    val pairRegs = setOf(lowReg, lowReg + 1)
    val nextWrite = (callIndex + 1 until body.size).firstOrNull { index ->
        body[index].destinationRegistersOrEmpty().any { it in pairRegs }
    } ?: body.size
    val laterReader = (callIndex + 1 until nextWrite).firstOrNull { index ->
        body[index].registersRead().any { it in pairRegs }
    }
    check(laterReader == null) {
        "\"$ASR_POLICY_FLAG\" in $descriptor shares v$lowReg/v${lowReg + 1} with a later reader at index $laterReader"
    }

    replaceInstruction(nameIndex + 1, "const-wide/16 v$lowReg, 0x1")
}

private fun MutableMethod.bypassPixelExperienceGate() {
    check(AccessFlags.PUBLIC.isSet(accessFlags)) {
        "$SE_EVAL_METHOD is no longer public"
    }
    check(!AccessFlags.STATIC.isSet(accessFlags)) {
        "$SE_EVAL_METHOD is unexpectedly static"
    }
    assertRegisterCount(SE_EVAL_REGISTERS, SE_EVAL_METHOD)
    val impl = implementation ?: error("$SE_EVAL_METHOD has no implementation")
    check(impl.tryBlocks.isEmpty()) {
        "$SE_EVAL_METHOD unexpectedly has try blocks"
    }

    val body = instructions.toList()
    val unsupportedLogIndex = body.withIndex()
        .filter { (_, insn) -> insn.stringOrNull() == UNSUPPORTED_DEVICE_LOG }
        .sole { "Expected one \"$UNSUPPORTED_DEVICE_LOG\" literal in $SE_EVAL_METHOD, found $it" }
        .index
    check(body.count { it.stringOrNull() == TTS_PACKAGE } == 1) {
        "$SE_EVAL_METHOD no longer checks $TTS_PACKAGE"
    }
    check(body.count { it.stringOrNull() == AICORE_PACKAGE } == 1) {
        "$SE_EVAL_METHOD no longer checks $AICORE_PACKAGE"
    }

    check(body.size > 6) {
        "$SE_EVAL_METHOD is unexpectedly short"
    }
    check(body[0].opcodeName() == "IGET_OBJECT" && body[0].usesField(PIXEL_2025_SUPPLIER_FIELD)) {
        "$SE_EVAL_METHOD no longer opens by reading $PIXEL_2025_SUPPLIER_FIELD"
    }
    val supplierCallIndex = (0..5)
        .filter { body[it].callsMethod(SUPPLIER_GET) }
        .sole { "Expected one $SUPPLIER_GET call in opening of $SE_EVAL_METHOD, found $it" }
    check(
        supplierCallIndex + 4 < body.size &&
            body[supplierCallIndex + 1].opcodeName() == "MOVE_RESULT_OBJECT" &&
            body[supplierCallIndex + 2].opcodeName() == "CHECK_CAST" &&
            ((body[supplierCallIndex + 2] as? ReferenceInstruction)?.reference as? TypeReference)?.type ==
            "Ljava/lang/Boolean;" &&
            body[supplierCallIndex + 3].callsMethod(BOOLEAN_VALUE),
    ) {
        "$SE_EVAL_METHOD no longer unboxes $PIXEL_2025_SUPPLIER_FIELD via Boolean.booleanValue()"
    }

    val moveIndex = supplierCallIndex + 4
    val moveInsn = body[moveIndex]
    val flagReg = moveInsn.destinationRegisterOrNull()
    check(moveInsn.opcodeName() == "MOVE_RESULT" && flagReg != null) {
        "$SE_EVAL_METHOD no longer stores booleanValue() result via move-result"
    }
    check(flagReg < PACKED_INVOKE_REGISTER_LIMIT) {
        "$SE_EVAL_METHOD flagReg v$flagReg exceeds 4-bit const/4 limit"
    }

    val branchIndex = (moveIndex + 1..minOf(moveIndex + 3, body.lastIndex))
        .filter { index ->
            val insn = body[index]
            insn.opcodeName() == "IF_EQZ" &&
                insn is OneRegisterInstruction &&
                insn.registerA == flagReg
        }
        .sole {
            "Expected one if-eqz v$flagReg after booleanValue() in $SE_EVAL_METHOD, found $it"
        }
    check((moveIndex + 1 until branchIndex).none { flagReg in body[it].destinationRegistersOrEmpty() }) {
        "$SE_EVAL_METHOD overwrites v$flagReg between move-result and if-eqz"
    }

    val rejectTarget = body.branchTargetIndex(branchIndex, "$SE_EVAL_METHOD PIXEL_2025_EXPERIENCE gate")
    check(unsupportedLogIndex >= rejectTarget) {
        "$SE_EVAL_METHOD unsupported-device log moved before branch target"
    }
    check(
        (rejectTarget until body.size).any {
            body[it].opcodeName() == "SGET_OBJECT" && body[it].usesField(UNSUPPORTED_DEVICE_REASON)
        },
    ) {
        "$SE_EVAL_METHOD reject block no longer returns $UNSUPPORTED_DEVICE_REASON"
    }

    val addresses = body.codeAddresses()
    val insertOffset = addresses[moveIndex + 1]
    check(
        body.withIndex().none { (index, insn) ->
            val op = insn.opcodeName()
            (op.startsWith("GOTO") || op.startsWith("IF_")) &&
                insn is OffsetInstruction &&
                addresses[index] + insn.codeOffset == insertOffset
        },
    ) {
        "$SE_EVAL_METHOD has a branch landing immediately after PIXEL_2025_EXPERIENCE move-result"
    }

    addInstruction(moveIndex + 1, "const/4 v$flagReg, 0x1")
}
