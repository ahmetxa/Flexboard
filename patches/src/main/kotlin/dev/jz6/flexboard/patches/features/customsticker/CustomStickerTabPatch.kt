package dev.jz6.flexboard.patches.features.customsticker

import app.morphe.patcher.Fingerprint
import app.morphe.patcher.extensions.InstructionExtensions.addInstruction
import app.morphe.patcher.extensions.InstructionExtensions.instructions
import app.morphe.patcher.extensions.InstructionExtensions.replaceInstruction
import app.morphe.patcher.patch.bytecodePatch
import app.morphe.patcher.util.proxy.mutableTypes.MutableMethod
import com.android.tools.smali.dexlib2.AccessFlags
import com.android.tools.smali.dexlib2.iface.instruction.NarrowLiteralInstruction
import com.android.tools.smali.dexlib2.iface.instruction.OffsetInstruction
import com.android.tools.smali.dexlib2.iface.instruction.OneRegisterInstruction
import com.android.tools.smali.dexlib2.iface.instruction.TwoRegisterInstruction
import dev.jz6.flexboard.patches.shared.ANDROID_CONTEXT
import dev.jz6.flexboard.patches.shared.Constants.COMPATIBILITY_GBOARD
import dev.jz6.flexboard.patches.shared.PACKED_INVOKE_REGISTER_LIMIT
import dev.jz6.flexboard.patches.shared.assertRegisterCount
import dev.jz6.flexboard.patches.shared.basePatch
import dev.jz6.flexboard.patches.shared.branchTargetIndex
import dev.jz6.flexboard.patches.shared.callsMethod
import dev.jz6.flexboard.patches.shared.codeAddresses
import dev.jz6.flexboard.patches.shared.destinationRegisterOrNull
import dev.jz6.flexboard.patches.shared.forceFlagsOn
import dev.jz6.flexboard.patches.shared.forceStringFlags
import dev.jz6.flexboard.patches.shared.indexOfSoleCall
import dev.jz6.flexboard.patches.shared.lockPhenotypeFlags
import dev.jz6.flexboard.patches.shared.opcodeName
import dev.jz6.flexboard.patches.shared.sole
import dev.jz6.flexboard.patches.shared.stringOrNull
import dev.jz6.flexboard.patches.shared.usesField

private const val MODULE_PROVIDER_CLASS = "Liuz;"
private const val MODULE_DEF_CLASS = "Lqaz;"
private const val MODULE_DEF_METHOD = "$MODULE_PROVIDER_CLASS->getModuleDef($ANDROID_CONTEXT)$MODULE_DEF_CLASS"
private const val COMPONENT_TAG_CLASS = "Lqfh;"
private const val SET_REQUIRED_COMPONENTS = "Lqaq;->h([$COMPONENT_TAG_CLASS)V"
private const val USER_UNLOCKED_COMPONENT = "Lpdf;->b:$COMPONENT_TAG_CLASS"
private const val ADULT_ACCOUNT_COMPONENT = "Lmtd;->d:$COMPONENT_TAG_CLASS"
private const val MODULE_DEF_REGISTERS = 11

private const val CORPUS_VIEW_MODEL_CLASS = "Liwz;"
private const val METRICS_CLASS = "Lpya;"
private const val OPTIONAL_CLASS = "Lwad;"
private const val CORPUS_ITEM_METHOD =
    "$CORPUS_VIEW_MODEL_CLASS->a(${ANDROID_CONTEXT}${METRICS_CLASS}Landroid/view/inputmethod/EditorInfo;Z)$OPTIONAL_CLASS"

private const val PREF_READ_BOOLEAN = "Lqpn;->am(Ljava/lang/String;ZZ)Z"
private const val STRING_CONTAINS = "Lacao;->x(Ljava/lang/String;Ljava/lang/String;Z)Z"

private const val HIDE_PREF_KEY = "hide_custom_sticker_tab"
private const val CREATIVE_ASSISTANT_PACKAGE = "com.google.android.apps.pixel.creativeassistant"
private const val STUB_MARKER = "stub"
private const val MYTHWEAVER_UNAVAILABLE_LOG = "Mythweaver is not available for custom stickers: %s"

private const val ENABLED_EXPRESSION_TYPES =
    "smiley,gif_search_result,sticker_search_result,custom_sticker,emoticon,rich_symbol"

private const val CORPUS_ITEM_REGISTERS = 10
private const val AVAILABLE_STATUS = 3
private const val STUB_STATUS = 1

private fun customStickerModuleDefFingerprint() = Fingerprint(
    definingClass = MODULE_PROVIDER_CLASS,
    name = "getModuleDef",
    parameters = listOf(ANDROID_CONTEXT),
    returnType = MODULE_DEF_CLASS,
)

private fun customStickerCorpusItemFingerprint() = Fingerprint(
    definingClass = CORPUS_VIEW_MODEL_CLASS,
    name = "a",
    parameters = listOf(ANDROID_CONTEXT, METRICS_CLASS, "Landroid/view/inputmethod/EditorInfo;", "Z"),
    returnType = OPTIONAL_CLASS,
)

/**
 * Unlocks Gboard's Custom Stickers expression tab (`CustomStickerTabKeyboard`) on non-Pixel /
 * non-Creative-Assistant devices and keeps it usable as a local sticker viewer when
 * `com.google.android.apps.pixel.creativeassistant` is absent.
 *
 * ## Verified DEX behaviour (`18.6.3`)
 * - `Livh;->b` (`enable_custom_sticker_tab`) shares a hoisted `0x0` default register with
 *   `Livh;->d` (`enable_custom_sticker_tab_loading_indicator`) and must be isolated.
 * - `Livh;->c` (`custom_sticker_tab_locales`) defaults to `""`, which `Lqat;->a` treats as
 *   matching all locales; locking it prevents Play Services / stale disk flags from narrowing it.
 * - `Lgux;->a` (`enabled_expression_keyboard_types`, read by `ExpressionCorpusManager` `Lgva;->a`)
 *   omits `custom_sticker` in stock Gboard, which would otherwise drop `Livg;->b` from the
 *   expression navbar even with `enable_custom_sticker_tab` enabled.
 * - `Liuz;->getModuleDef` uses `Lhxe(12)` (`Lmlb;->y(Lmjw;)Z`), which already allows normal
 *   touch input (`!= VK_OVER_STYLUS`), and requires `Lmtd;->d` (`AdultAccount`), which resigned
 *   builds never receive because GMS `GoogleAuth.API` fails with `DEVELOPER_ERROR` inside
 *   `AccountsStatusCheckerModule` (`Lmto;`). Replacing `Lmtd;->d` with `Lpdf;->b`
 *   (`IMS_UserUnlocked`, already in the same `[Lqfh;` array and deduplicated by `Lwim;->o`)
 *   removes the `AdultAccount` blocker without spoofing `AdultAccount` globally.
 * - `Liwz;->a` (`CustomStickerCorpusItemViewModel.getExpressionCorpusItem`) hides the tab when
 *   either the Room-backed deprecation preference `hide_custom_sticker_tab` (`Livb;`) is `true`
 *   or `PackageManager.getPackageInfo("com.google.android.apps.pixel.creativeassistant", 0)` is
 *   missing or has `"stub"` in `versionName`. Bypassing only those two gates inside `Liwz;->a`
 *   lets `CustomStickerTabKeyboard` open cleanly; `Lixg`/`Liwd`/`Lshg` degrade Mythweaver
 *   connection failure to local `custom_sticker_metadata` stickers, and `Lhvp`/`Lhlq` handle
 *   missing Gemini / Pixel Studio activities via `Lpdw;->a` with a snackbar instead of crashing.
 */
@Suppress("unused")
val customStickerTabPatch = bytecodePatch(
    name = "Custom Sticker Tab",
    description = "Enables the Custom stickers tab in Gboard's expression panel and bypasses the " +
        "Pixel Studio (creativeassistant) package/stub and empty-history deprecation gates so " +
        "the tab opens without crashing. AI sticker generation still requires Pixel Studio. " +
        "Off by default.",
    default = false,
) {
    compatibleWith(COMPATIBILITY_GBOARD)

    dependsOn(basePatch)

    execute {
        forceFlagsOn(
            "enable_custom_sticker_tab",
            isolating = setOf("enable_custom_sticker_tab"),
        )

        forceStringFlags(
            mapOf(
                "enabled_expression_keyboard_types" to ENABLED_EXPRESSION_TYPES,
            ),
        )

        lockPhenotypeFlags(
            "custom_sticker_tab_locales",
        )

        customStickerModuleDefFingerprint().method.dropAdultAccountComponentGate()
        customStickerCorpusItemFingerprint().method.allowCustomStickerTabWithoutMythweaver()
    }
}

private fun MutableMethod.dropAdultAccountComponentGate() {
    check(AccessFlags.PUBLIC.isSet(accessFlags)) {
        "$MODULE_DEF_METHOD is no longer public"
    }
    check(!AccessFlags.STATIC.isSet(accessFlags)) {
        "$MODULE_DEF_METHOD is unexpectedly static"
    }
    assertRegisterCount(MODULE_DEF_REGISTERS, MODULE_DEF_METHOD)
    val impl = implementation ?: error("$MODULE_DEF_METHOD has no implementation")
    check(impl.tryBlocks.isEmpty()) {
        "$MODULE_DEF_METHOD unexpectedly has try blocks"
    }

    val body = instructions.toList()
    val setComponentsIndex = body.indexOfSoleCall(SET_REQUIRED_COMPONENTS, MODULE_DEF_METHOD)
    val userUnlockedIndex = (0 until setComponentsIndex)
        .filter { index ->
            body[index].opcodeName() == "SGET_OBJECT" && body[index].usesField(USER_UNLOCKED_COMPONENT)
        }
        .sole {
            "Expected one $USER_UNLOCKED_COMPONENT sget-object before $SET_REQUIRED_COMPONENTS in " +
                "$MODULE_DEF_METHOD, found $it"
        }
    val adultAccountIndex = (userUnlockedIndex + 1 until setComponentsIndex)
        .filter { index ->
            body[index].opcodeName() == "SGET_OBJECT" && body[index].usesField(ADULT_ACCOUNT_COMPONENT)
        }
        .sole {
            "Expected one $ADULT_ACCOUNT_COMPONENT sget-object between $USER_UNLOCKED_COMPONENT and " +
                "$SET_REQUIRED_COMPONENTS in $MODULE_DEF_METHOD, found $it"
        }
    val tagReg = body[adultAccountIndex].destinationRegisterOrNull()
        ?: error("$MODULE_DEF_METHOD $ADULT_ACCOUNT_COMPONENT read has no destination register")
    check(tagReg in 0..255) {
        "$MODULE_DEF_METHOD component register v$tagReg exceeds 8-bit sget-object range"
    }
    check(
        adultAccountIndex + 1 < setComponentsIndex &&
            body[adultAccountIndex + 1].opcodeName() == "APUT_OBJECT",
    ) {
        "$MODULE_DEF_METHOD no longer stores $ADULT_ACCOUNT_COMPONENT with aput-object"
    }

    replaceInstruction(adultAccountIndex, "sget-object v$tagReg, $USER_UNLOCKED_COMPONENT")
}

private fun MutableMethod.allowCustomStickerTabWithoutMythweaver() {
    check(AccessFlags.PUBLIC.isSet(accessFlags)) {
        "$CORPUS_ITEM_METHOD is no longer public"
    }
    check(!AccessFlags.STATIC.isSet(accessFlags)) {
        "$CORPUS_ITEM_METHOD is unexpectedly static"
    }
    assertRegisterCount(CORPUS_ITEM_REGISTERS, CORPUS_ITEM_METHOD)
    val impl = implementation ?: error("$CORPUS_ITEM_METHOD has no implementation")
    check(impl.tryBlocks.size == 1) {
        "Expected 1 try block around getPackageInfo in $CORPUS_ITEM_METHOD, found ${impl.tryBlocks.size}"
    }

    val body = instructions.toList()
    val hideKeyIndex = body.withIndex()
        .filter { (_, insn) -> insn.stringOrNull() == HIDE_PREF_KEY }
        .sole { "Expected one \"$HIDE_PREF_KEY\" string in $CORPUS_ITEM_METHOD, found $it" }
        .index
    val pkgIndex = body.withIndex()
        .filter { (_, insn) -> insn.stringOrNull() == CREATIVE_ASSISTANT_PACKAGE }
        .sole { "Expected one \"$CREATIVE_ASSISTANT_PACKAGE\" string in $CORPUS_ITEM_METHOD, found $it" }
        .index
    val stubLiteralIndex = body.withIndex()
        .filter { (_, insn) -> insn.stringOrNull() == STUB_MARKER }
        .sole { "Expected one \"$STUB_MARKER\" string in $CORPUS_ITEM_METHOD, found $it" }
        .index
    check(body.count { it.stringOrNull() == MYTHWEAVER_UNAVAILABLE_LOG } == 1) {
        "$CORPUS_ITEM_METHOD no longer logs \"$MYTHWEAVER_UNAVAILABLE_LOG\""
    }
    check(hideKeyIndex < pkgIndex && pkgIndex < stubLiteralIndex) {
        "$CORPUS_ITEM_METHOD gates are out of expected order"
    }

    // Gate 1: hide_custom_sticker_tab deprecation preference.
    val hideCallIndex = body.indexOfSoleCall(PREF_READ_BOOLEAN, CORPUS_ITEM_METHOD)
    check(hideCallIndex > hideKeyIndex && hideCallIndex < pkgIndex) {
        "$PREF_READ_BOOLEAN call in $CORPUS_ITEM_METHOD moved outside the deprecation gate"
    }
    val hideMoveIndex = hideCallIndex + 1
    val hideMove = body.getOrNull(hideMoveIndex)
        ?: error("$CORPUS_ITEM_METHOD truncated after $PREF_READ_BOOLEAN")
    val hideReg = hideMove.destinationRegisterOrNull()
    check(hideMove.opcodeName() == "MOVE_RESULT" && hideReg != null) {
        "$CORPUS_ITEM_METHOD no longer stores $PREF_READ_BOOLEAN result with move-result"
    }
    check(hideReg < PACKED_INVOKE_REGISTER_LIMIT) {
        "$CORPUS_ITEM_METHOD hideReg v$hideReg exceeds 4-bit const/4 limit"
    }
    val hideBranchIndex = (hideMoveIndex + 1 until pkgIndex)
        .filter { index ->
            val insn = body[index]
            insn.opcodeName() == "IF_EQZ" &&
                insn is OneRegisterInstruction &&
                insn.registerA == hideReg
        }
        .sole {
            "Expected one if-eqz v$hideReg after $PREF_READ_BOOLEAN in $CORPUS_ITEM_METHOD, found $it"
        }
    check(hideBranchIndex > hideMoveIndex) {
        "$CORPUS_ITEM_METHOD deprecation branch precedes move-result"
    }
    val addresses = body.codeAddresses()
    val insertOffset = addresses[hideMoveIndex + 1]
    check(
        body.withIndex().none { (index, insn) ->
            val op = insn.opcodeName()
            (op.startsWith("GOTO") || op.startsWith("IF_")) &&
                insn is OffsetInstruction &&
                addresses[index] + insn.codeOffset == insertOffset
        },
    ) {
        "$CORPUS_ITEM_METHOD has a branch landing immediately after $PREF_READ_BOOLEAN move-result"
    }

    // Gate 2: creativeassistant PackageInfo / "stub" versionName check.
    val availableConstMatch = (pkgIndex + 1 until stubLiteralIndex)
        .mapNotNull { index ->
            val insn = body[index]
            if (insn is NarrowLiteralInstruction && insn.narrowLiteral == AVAILABLE_STATUS) {
                index to insn
            } else {
                null
            }
        }
        .sole {
            "Expected one const #$AVAILABLE_STATUS between package name and \"$STUB_MARKER\" in " +
                "$CORPUS_ITEM_METHOD, found $it"
        }
    val availableConstIndex = availableConstMatch.first
    val availableReg = (availableConstMatch.second as? OneRegisterInstruction)?.registerA
        ?: error("$CORPUS_ITEM_METHOD const #$AVAILABLE_STATUS has no destination register")
    check(availableReg < PACKED_INVOKE_REGISTER_LIMIT) {
        "$CORPUS_ITEM_METHOD availableReg v$availableReg exceeds 4-bit move limit"
    }

    check(availableConstIndex + 3 < stubLiteralIndex) {
        "$CORPUS_ITEM_METHOD null-versionName branch truncated"
    }
    val nullCheck = body[availableConstIndex + 1]
    val statusReg = (nullCheck as? OneRegisterInstruction)?.registerA
    check(
        nullCheck.opcodeName() == "IF_NEZ" &&
            statusReg != null &&
            statusReg < PACKED_INVOKE_REGISTER_LIMIT &&
            statusReg != availableReg,
    ) {
        "$CORPUS_ITEM_METHOD no longer checks versionName == null with if-nez after const #$AVAILABLE_STATUS"
    }

    val notInstalledIndex = availableConstIndex + 2
    val notInstalledMove = body[notInstalledIndex]
    check(
        notInstalledMove.opcodeName() == "MOVE" &&
            notInstalledMove.destinationRegisterOrNull() == statusReg,
    ) {
        "$CORPUS_ITEM_METHOD no longer assigns absent status via move into v$statusReg"
    }
    val notInstalledGotoIndex = availableConstIndex + 3
    check(body[notInstalledGotoIndex].opcodeName().startsWith("GOTO")) {
        "$CORPUS_ITEM_METHOD no longer jumps to status check after absent assignment"
    }
    val statusCheckIndex = body.branchTargetIndex(
        notInstalledGotoIndex,
        "$CORPUS_ITEM_METHOD absent status branch",
    )

    val stubCallIndex = body.indexOfSoleCall(STRING_CONTAINS, CORPUS_ITEM_METHOD)
    check(stubCallIndex > stubLiteralIndex && stubCallIndex + 4 < statusCheckIndex) {
        "$CORPUS_ITEM_METHOD stub string check moved out of expected range"
    }
    val stubMove = body[stubCallIndex + 1]
    val stubBranch = body[stubCallIndex + 2]
    val stubIndex = stubCallIndex + 3
    val stubAssign = body[stubIndex]
    val stubGotoIndex = stubCallIndex + 4
    check(
        stubMove.opcodeName() == "MOVE_RESULT" &&
            stubMove.destinationRegisterOrNull() == statusReg &&
            stubBranch.opcodeName() == "IF_EQZ" &&
            (stubBranch as? OneRegisterInstruction)?.registerA == statusReg &&
            stubAssign.opcodeName() == "CONST_4" &&
            (stubAssign as? NarrowLiteralInstruction)?.narrowLiteral == STUB_STATUS &&
            stubAssign.destinationRegisterOrNull() == statusReg &&
            body[stubGotoIndex].opcodeName().startsWith("GOTO") &&
            body.branchTargetIndex(stubGotoIndex, "$CORPUS_ITEM_METHOD stub branch") == statusCheckIndex,
    ) {
        "$CORPUS_ITEM_METHOD stub check shape changed"
    }

    val statusCheck = body[statusCheckIndex]
    check(
        statusCheck.opcodeName() == "IF_EQ" &&
            statusCheck is TwoRegisterInstruction &&
            setOf(statusCheck.registerA, statusCheck.registerB) == setOf(statusReg, availableReg),
    ) {
        "$CORPUS_ITEM_METHOD no longer compares v$statusReg against v$availableReg at $statusCheckIndex"
    }

    // Apply edits in descending instruction index order so earlier indices stay valid.
    check(hideMoveIndex + 1 < notInstalledIndex && notInstalledIndex < stubIndex) {
        "$CORPUS_ITEM_METHOD edit sites are not strictly ordered"
    }
    replaceInstruction(stubIndex, "move v$statusReg, v$availableReg")
    replaceInstruction(notInstalledIndex, "move v$statusReg, v$availableReg")
    addInstruction(hideMoveIndex + 1, "const/4 v$hideReg, 0x0")
}
