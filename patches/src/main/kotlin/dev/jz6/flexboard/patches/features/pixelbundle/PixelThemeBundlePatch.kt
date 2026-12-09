package dev.jz6.flexboard.patches.features.pixelbundle

import app.morphe.patcher.Fingerprint
import app.morphe.patcher.extensions.InstructionExtensions.instructions
import app.morphe.patcher.extensions.InstructionExtensions.replaceInstruction
import app.morphe.patcher.patch.bytecodePatch
import app.morphe.patcher.util.proxy.mutableTypes.MutableMethod
import com.android.tools.smali.dexlib2.AccessFlags
import com.android.tools.smali.dexlib2.iface.instruction.NarrowLiteralInstruction
import com.android.tools.smali.dexlib2.iface.instruction.OneRegisterInstruction
import com.android.tools.smali.dexlib2.iface.instruction.TwoRegisterInstruction
import dev.jz6.flexboard.patches.shared.ANDROID_CONTEXT
import dev.jz6.flexboard.patches.shared.Constants.COMPATIBILITY_GBOARD
import dev.jz6.flexboard.patches.shared.assertRegisterCount
import dev.jz6.flexboard.patches.shared.basePatch
import dev.jz6.flexboard.patches.shared.branchTargetIndex
import dev.jz6.flexboard.patches.shared.callsMethod
import dev.jz6.flexboard.patches.shared.destinationRegisterOrNull
import dev.jz6.flexboard.patches.shared.invokeRegisterAt
import dev.jz6.flexboard.patches.shared.invokeRegisterCount
import dev.jz6.flexboard.patches.shared.opcodeName
import dev.jz6.flexboard.patches.shared.sole
import dev.jz6.flexboard.patches.shared.stringOrNull
import dev.jz6.flexboard.patches.shared.usesField

private const val RECEIVER_CLASS =
    "Lcom/google/android/libraries/inputmethod/pixelbundle/PixelBundleBroadcastReceiver;"
private const val RECEIVER_ON_RECEIVE =
    "$RECEIVER_CLASS->onReceive(${ANDROID_CONTEXT}Landroid/content/Intent;)V"

private const val SDK_INT_FIELD = "Landroid/os/Build\$VERSION;->SDK_INT:I"
private const val MANUFACTURER_FIELD = "Landroid/os/Build;->MANUFACTURER:Ljava/lang/String;"
private const val STRING_EQUALS = "Ljava/lang/String;->equals(Ljava/lang/Object;)Z"
private const val INTENT_GET_ACTION = "Landroid/content/Intent;->getAction()Ljava/lang/String;"

private const val ACTION_THEME_ADDED = "com.google.android.apps.pixel.bundle.action.THEME_ADDED"
private const val ACTION_THEME_REMOVED = "com.google.android.apps.pixel.bundle.action.THEME_REMOVED"
private const val REJECTED_LOG = "Rejected the broadcast. action:%s"

private const val ON_RECEIVE_REGISTERS = 10
private const val REQUIRED_SDK_INT = 36
private const val REQUIRED_MANUFACTURER = "Google"

private fun pixelBundleOnReceiveFingerprint() = Fingerprint(
    definingClass = RECEIVER_CLASS,
    name = "onReceive",
    parameters = listOf(ANDROID_CONTEXT, "Landroid/content/Intent;"),
    returnType = "V",
)

/**
 * Removes the Android 16 (`SDK_INT >= 36`) and `Build.MANUFACTURER == "Google"` device gates from
 * `PixelBundleBroadcastReceiver->onReceive`.
 *
 * ## Verified DEX & Manifest behaviour (`18.6.3`)
 * - `AndroidManifest.xml` registers `PixelBundleBroadcastReceiver` as `android:exported="true"`
 *   protected by `com.google.android.inputmethod.latin.pixelbundle.RECEIVER`
 *   (`signature|knownSigner`, `protectionLevel="0x8000002"`, `knownCerts="@0x7f030084"`), which
 *   `Install as Gboard Clone` renames to
 *   `dev.jz6.com.google.android.inputmethod.latin.pixelbundle.RECEIVER`. Manifest permissions are
 *   left untouched.
 * - `onReceive` gates incoming broadcasts on `Build.VERSION.SDK_INT >= 36` (`if-lt -> reject`)
 *   and `Build.MANUFACTURER.equals("Google")` (`if-eqz -> reject`), followed by a null-action
 *   guard (`Intent.getAction() == null` -> reject).
 * - Replacing only those two device-gate branches with `nop` preserves the null-action check and
 *   the `"Rejected the broadcast. action:%s"` reject block while letting `THEME_ADDED` and
 *   `THEME_REMOVED` back up/clear/restore `additional_keyboard_theme` (`0x7f1409e7`) via
 *   `pixel_bundle_backup_theme` (`0x7f140abe`) and trigger `ResetInputViewNotification`.
 * - Outbound `PixelBundleModule` (`Lqli;`) gRPC calls to
 *   `com.google.android.apps.pixel.customizationbundle` are intentionally left untouched because
 *   external system APKs and signature checks cannot be satisfied on non-Pixel builds.
 */
@Suppress("unused")
val pixelThemeBundlePatch = bytecodePatch(
    name = "Pixel Theme Bundle",
    description = "Removes the Android 16 (SDK 36+) and Google manufacturer checks from " +
        "PixelBundleBroadcastReceiver so THEME_ADDED and THEME_REMOVED broadcasts work on " +
        "non-Pixel or pre-Android 16 devices. Receiving live broadcasts from Pixel Customization " +
        "Bundle still requires that external APK and a matching signature|knownSigner permission. " +
        "Off by default.",
    default = false,
) {
    compatibleWith(COMPATIBILITY_GBOARD)

    dependsOn(basePatch)

    execute {
        pixelBundleOnReceiveFingerprint().method.removePixelBundleDeviceGates()
    }
}

private fun MutableMethod.removePixelBundleDeviceGates() {
    check(AccessFlags.PUBLIC.isSet(accessFlags)) {
        "$RECEIVER_ON_RECEIVE is no longer public"
    }
    check(!AccessFlags.STATIC.isSet(accessFlags)) {
        "$RECEIVER_ON_RECEIVE is unexpectedly static"
    }
    assertRegisterCount(ON_RECEIVE_REGISTERS, RECEIVER_ON_RECEIVE)
    val impl = implementation ?: error("$RECEIVER_ON_RECEIVE has no implementation")
    check(impl.tryBlocks.isEmpty()) {
        "$RECEIVER_ON_RECEIVE unexpectedly has try blocks"
    }

    val body = instructions.toList()
    check(body.count { it.stringOrNull() == ACTION_THEME_ADDED } == 1) {
        "$RECEIVER_ON_RECEIVE no longer contains $ACTION_THEME_ADDED"
    }
    check(body.count { it.stringOrNull() == ACTION_THEME_REMOVED } == 1) {
        "$RECEIVER_ON_RECEIVE no longer contains $ACTION_THEME_REMOVED"
    }
    check(body.count { it.stringOrNull() == REJECTED_LOG } == 1) {
        "$RECEIVER_ON_RECEIVE no longer contains $REJECTED_LOG"
    }

    val sdkIndex = body.withIndex()
        .filter { (_, insn) -> insn.opcodeName() == "SGET" && insn.usesField(SDK_INT_FIELD) }
        .sole { "Expected one SDK_INT read in $RECEIVER_ON_RECEIVE, found $it" }
        .index
    val sdkReg = body[sdkIndex].destinationRegisterOrNull()
        ?: error("$RECEIVER_ON_RECEIVE SDK_INT read has no destination register")

    val manufacturerIndex = body.withIndex()
        .filter { (_, insn) ->
            insn.opcodeName() == "SGET_OBJECT" && insn.usesField(MANUFACTURER_FIELD)
        }
        .sole { "Expected one MANUFACTURER read in $RECEIVER_ON_RECEIVE, found $it" }
        .index
    val manufacturerReg = body[manufacturerIndex].destinationRegisterOrNull()
        ?: error("$RECEIVER_ON_RECEIVE MANUFACTURER read has no destination register")

    check(sdkIndex < manufacturerIndex) {
        "$RECEIVER_ON_RECEIVE no longer checks SDK_INT before MANUFACTURER"
    }

    val minSdkMatch = (sdkIndex + 1 until manufacturerIndex)
        .mapNotNull { index ->
            val insn = body[index]
            if (insn is NarrowLiteralInstruction && insn.narrowLiteral == REQUIRED_SDK_INT) {
                index to insn
            } else {
                null
            }
        }
        .sole {
            "Expected one const #$REQUIRED_SDK_INT between SDK_INT and MANUFACTURER in " +
                "$RECEIVER_ON_RECEIVE, found $it"
        }
    val minSdkReg = (minSdkMatch.second as? OneRegisterInstruction)?.registerA
        ?: error("$RECEIVER_ON_RECEIVE const #$REQUIRED_SDK_INT has no destination register")

    val sdkBranchIndex = (sdkIndex + 1 until manufacturerIndex)
        .filter { index ->
            val insn = body[index]
            insn.opcodeName() == "IF_LT" &&
                insn is TwoRegisterInstruction &&
                insn.registerA == sdkReg &&
                insn.registerB == minSdkReg
        }
        .sole { "Expected one if-lt v$sdkReg, v$minSdkReg in $RECEIVER_ON_RECEIVE, found $it" }
    val rejectTarget = body.branchTargetIndex(sdkBranchIndex, "$RECEIVER_ON_RECEIVE SDK gate")

    check(manufacturerIndex + 4 < body.size) {
        "$RECEIVER_ON_RECEIVE manufacturer gate truncated"
    }
    val googleConst = body[manufacturerIndex + 1]
    check(googleConst.opcodeName() == "CONST_STRING" && googleConst.stringOrNull() == REQUIRED_MANUFACTURER) {
        "$RECEIVER_ON_RECEIVE no longer loads \"$REQUIRED_MANUFACTURER\" immediately after MANUFACTURER"
    }
    val googleReg = googleConst.destinationRegisterOrNull()
        ?: error("$RECEIVER_ON_RECEIVE \"$REQUIRED_MANUFACTURER\" load has no destination register")

    val equalsCall = body[manufacturerIndex + 2]
    check(
        equalsCall.callsMethod(STRING_EQUALS) &&
            equalsCall.invokeRegisterCount() == 2 &&
            setOf(equalsCall.invokeRegisterAt(0), equalsCall.invokeRegisterAt(1)) ==
            setOf(manufacturerReg, googleReg),
    ) {
        "$RECEIVER_ON_RECEIVE no longer compares MANUFACTURER against \"$REQUIRED_MANUFACTURER\""
    }

    val equalsResult = body[manufacturerIndex + 3]
    val eqReg = equalsResult.destinationRegisterOrNull()
    check(equalsResult.opcodeName() == "MOVE_RESULT" && eqReg != null) {
        "$RECEIVER_ON_RECEIVE no longer moves equals() result after String.equals"
    }

    val manufacturerBranchIndex = manufacturerIndex + 4
    val manufacturerBranch = body[manufacturerBranchIndex]
    check(
        manufacturerBranch.opcodeName() == "IF_EQZ" &&
            manufacturerBranch is OneRegisterInstruction &&
            manufacturerBranch.registerA == eqReg,
    ) {
        "$RECEIVER_ON_RECEIVE no longer branches with if-eqz on MANUFACTURER comparison"
    }
    check(
        body.branchTargetIndex(manufacturerBranchIndex, "$RECEIVER_ON_RECEIVE manufacturer gate") ==
            rejectTarget,
    ) {
        "$RECEIVER_ON_RECEIVE manufacturer gate no longer targets the same reject block as SDK gate"
    }

    // Confirm the null-action guard immediately follows so the reject block stays reachable.
    check(manufacturerBranchIndex + 3 < body.size) {
        "$RECEIVER_ON_RECEIVE null-action guard truncated"
    }
    val getActionCall = body[manufacturerBranchIndex + 1]
    val getActionResult = body[manufacturerBranchIndex + 2]
    val actionNullBranch = body[manufacturerBranchIndex + 3]
    val actionReg = getActionResult.destinationRegisterOrNull()
    check(
        getActionCall.callsMethod(INTENT_GET_ACTION) &&
            getActionResult.opcodeName() == "MOVE_RESULT_OBJECT" &&
            actionReg != null &&
            actionNullBranch.opcodeName() == "IF_EQZ" &&
            actionNullBranch is OneRegisterInstruction &&
            actionNullBranch.registerA == actionReg &&
            body.branchTargetIndex(
                manufacturerBranchIndex + 3,
                "$RECEIVER_ON_RECEIVE null-action guard",
            ) == rejectTarget,
    ) {
        "$RECEIVER_ON_RECEIVE no longer follows device gates with an Intent.getAction() null guard"
    }

    val rejectLogIndex = body.indexOfFirst { it.stringOrNull() == REJECTED_LOG }
    check(rejectLogIndex >= rejectTarget) {
        "$RECEIVER_ON_RECEIVE reject log appears before the reject target"
    }

    replaceInstruction(sdkBranchIndex, "nop")
    replaceInstruction(manufacturerBranchIndex, "nop")
}
