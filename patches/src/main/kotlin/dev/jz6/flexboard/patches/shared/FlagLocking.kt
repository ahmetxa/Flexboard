package dev.jz6.flexboard.patches.shared

import app.morphe.patcher.Fingerprint
import app.morphe.patcher.extensions.InstructionExtensions.addInstructions
import app.morphe.patcher.extensions.InstructionExtensions.addInstructionsWithLabels
import app.morphe.patcher.extensions.InstructionExtensions.instructions
import app.morphe.patcher.patch.BytecodePatchContext
import app.morphe.patcher.util.smali.ExternalLabel
import com.android.tools.smali.dexlib2.AccessFlags

private const val FLAG_IMPL_CLASS = "Lodo;"
private const val FLAG_LAYER_CLASS = "Loet;"
private const val FLAG_NAME_FIELD = "$FLAG_IMPL_CLASS->a:Ljava/lang/String;"
private const val FLAG_DEFAULT_LAYER_FIELD = "$FLAG_LAYER_CLASS->a:$FLAG_LAYER_CLASS"
private const val FLAG_VALUES_METHOD = "$FLAG_LAYER_CLASS->values()[$FLAG_LAYER_CLASS"

private const val FLAG_CLINIT_REGISTERS = 1
private const val FLAG_SET_VALUE_REGISTERS = 4
private const val FLAG_SET_VALUE_PARAM_WORDS = 3

private const val LOCKED_FLAGS_CLASS = "Ldev/jz6/flexboard/extension/flags/LockedFlags;"
private const val LOCK_FLAG = "$LOCKED_FLAGS_CLASS->lock(Ljava/lang/String;)V"
private const val IS_FLAG_LOCKED = "$LOCKED_FLAGS_CLASS->isLocked(Ljava/lang/String;)Z"

private const val ALLOW_LABEL = "flexboard_allow_flag_write"
private const val DEFAULT_LABEL = "flexboard_default_flag_write"

/**
 * Flags whose patched or relied-upon `DEFAULT` values must survive runtime Phenotype sync and
 * persisted `flag_value` reloads, collected during patch `execute` and emitted once in
 * `basePatch.finalize`.
 */
internal val lockedPhenotypeFlags = mutableSetOf<String>()

/**
 * Registers [names] to be locked against non-`DEFAULT` flag layer writes in Gboard's flag store.
 *
 * Each name is interpolated directly into a smali `const-string`, so blanks and characters that
 * would break smali string syntax are rejected immediately.
 */
internal fun lockPhenotypeFlags(vararg names: String) {
    for (name in names) {
        require(name.isNotBlank()) { "Cannot lock a blank Phenotype flag name" }
        require(name.none { it == '"' || it == '\\' || it == '\n' || it == '\r' }) {
            "Phenotype flag name $name contains characters unsafe for smali const-string"
        }
        lockedPhenotypeFlags += name
    }
}

private fun flagImplStaticInitFingerprint() = Fingerprint(
    definingClass = FLAG_IMPL_CLASS,
    name = "<clinit>",
    parameters = emptyList(),
    returnType = "V",
)

private fun flagImplSetValueFingerprint() = Fingerprint(
    definingClass = FLAG_IMPL_CLASS,
    name = "q",
    parameters = listOf(FLAG_LAYER_CLASS, "Ljava/lang/Object;"),
    returnType = "Z",
)

/**
 * Emits runtime flag locks for every flag registered via [lockPhenotypeFlags].
 *
 * Flexboard's flag patches rewrite the compiled `DEFAULT` (`Loet;->a`) values. When Play Services
 * delivers baseline Phenotype values (`Loet;->c`) or `FlagPersistModuleProvider` reloads
 * `flag_value` on startup, every non-`DEFAULT` layer write enters `$FLAG_IMPL_CLASS->q`. Refusing
 * writes for locked flags there keeps every higher layer out while leaving unlocked flags intact.
 */
internal fun BytecodePatchContext.emitPhenotypeFlagLocks() {
    if (lockedPhenotypeFlags.isEmpty()) return

    checkFieldExists(FLAG_NAME_FIELD, "Phenotype flag locking")
    checkFieldExists(FLAG_DEFAULT_LAYER_FIELD, "Phenotype flag locking")
    checkMethodExists(FLAG_VALUES_METHOD, "Phenotype flag locking")

    val clinit = flagImplStaticInitFingerprint().method
    val clinitRegs = clinit.assertRegisterCount(FLAG_CLINIT_REGISTERS, "$FLAG_IMPL_CLASS-><clinit>()V")
    check(clinitRegs <= PACKED_INVOKE_REGISTER_LIMIT) {
        "$FLAG_IMPL_CLASS-><clinit>()V has $clinitRegs registers; v0 may exceed 35c limit"
    }
    val clinitBody = clinit.instructions.toList()
    check(clinitBody.isNotEmpty() && clinitBody.first().callsMethod(FLAG_VALUES_METHOD)) {
        "$FLAG_IMPL_CLASS-><clinit>()V no longer opens with $FLAG_VALUES_METHOD"
    }
    check(clinitBody.last().opcodeName() == "RETURN_VOID") {
        "$FLAG_IMPL_CLASS-><clinit>()V no longer ends with return-void"
    }
    val returnIndex = clinitBody.lastIndex
    for (flag in lockedPhenotypeFlags.sorted().asReversed()) {
        clinit.addInstructions(
            returnIndex,
            """
                const-string v0, "$flag"
                invoke-static { v0 }, $LOCK_FLAG
            """.trimIndent(),
        )
    }

    val setValue = flagImplSetValueFingerprint().method
    check(!AccessFlags.STATIC.isSet(setValue.accessFlags)) {
        "$FLAG_IMPL_CLASS->q(${FLAG_LAYER_CLASS}Ljava/lang/Object;)Z became static"
    }
    val setRegs = setValue.assertRegisterCount(
        FLAG_SET_VALUE_REGISTERS,
        "$FLAG_IMPL_CLASS->q(${FLAG_LAYER_CLASS}Ljava/lang/Object;)Z",
    )
    check(setRegs - FLAG_SET_VALUE_PARAM_WORDS >= 1) {
        "$FLAG_IMPL_CLASS->q(${FLAG_LAYER_CLASS}Ljava/lang/Object;)Z has no local scratch register below p0"
    }
    check(setRegs <= PACKED_INVOKE_REGISTER_LIMIT) {
        "$FLAG_IMPL_CLASS->q(${FLAG_LAYER_CLASS}Ljava/lang/Object;)Z register count $setRegs exceeds 35c nibble limit"
    }
    val body = setValue.instructions.toList()
    check(body.size >= 2 && body[0].opcodeName() == "SGET_OBJECT" && body[0].usesField(FLAG_DEFAULT_LAYER_FIELD)) {
        "$FLAG_IMPL_CLASS->q no longer opens with sget-object $FLAG_DEFAULT_LAYER_FIELD"
    }
    check(body[1].opcodeName() == "IF_NE") {
        "$FLAG_IMPL_CLASS->q no longer branches immediately on DEFAULT layer with if-ne"
    }

    val allowWrite = body.first()
    setValue.addInstructionsWithLabels(
        0,
        """
            sget-object v0, $FLAG_DEFAULT_LAYER_FIELD
            if-eq p1, v0, :$DEFAULT_LABEL
            iget-object v0, p0, $FLAG_NAME_FIELD
            invoke-static { v0 }, $IS_FLAG_LOCKED
            move-result v0
            if-eqz v0, :$ALLOW_LABEL
            const/4 v0, 0x0
            return v0
            :$DEFAULT_LABEL
            const/4 v0, 0x0
            goto :$ALLOW_LABEL
        """.trimIndent(),
        ExternalLabel(ALLOW_LABEL, allowWrite),
    )
}
