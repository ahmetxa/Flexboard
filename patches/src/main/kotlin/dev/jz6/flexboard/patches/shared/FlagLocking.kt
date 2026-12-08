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
private const val FLAG_LAZY_XML_FIELD = "$FLAG_IMPL_CLASS->k:Z"
private const val FLAG_DEFAULT_LAYER_FIELD = "$FLAG_LAYER_CLASS->a:$FLAG_LAYER_CLASS"
private const val FLAG_VALUES_METHOD = "$FLAG_LAYER_CLASS->values()[$FLAG_LAYER_CLASS"

private const val FLAG_CLINIT_REGISTERS = 1
private const val FLAG_SET_VALUE_REGISTERS = 4
private const val FLAG_SET_VALUE_PARAM_WORDS = 3
private const val FLAG_SET_DEFAULT_REGISTERS = 8
private const val FLAG_SET_DEFAULT_PARAM_WORDS = 3

private const val LOCKED_FLAGS_CLASS = "Ldev/jz6/flexboard/extension/flags/LockedFlags;"
private const val LOCK_FLAG = "$LOCKED_FLAGS_CLASS->lock(Ljava/lang/String;)V"
private const val IS_FLAG_LOCKED = "$LOCKED_FLAGS_CLASS->isLocked(Ljava/lang/String;)Z"
private const val OBJECTS_DEEP_EQUALS =
    "Lj\${'$'}/util/Objects;->deepEquals(Ljava/lang/Object;Ljava/lang/Object;)Z"
private const val FLAG_ALREADY_CREATED_PREFIX = "Flag ["
private const val FLAG_RESET_DISALLOWED_PREFIX = "Resetting default value is disallowed ["

private const val ALLOW_LABEL = "flexboard_allow_flag_write"
private const val DEFAULT_LABEL = "flexboard_default_flag_write"
private const val NOT_LOCKED_DEFAULT_LABEL = "flexboard_not_locked_default"
private const val KEEP_EXISTING_DEFAULT_LABEL = "flexboard_keep_existing_default"
private const val STORE_DEFAULT_LABEL = "flexboard_store_default"
private const val EXIT_MONITOR_LABEL = "flexboard_exit_monitor"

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

private fun flagImplSetDefaultFingerprint() = Fingerprint(
    definingClass = FLAG_IMPL_CLASS,
    name = "n",
    parameters = listOf("Ljava/lang/Object;", "Z"),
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

    // Some settings fragments (e.g. VoiceSettingsFragment) lazily re-declare flags from XML
    // preference strings with their stock defaults (`isLazyXml = true`), which throws
    // "Resetting default value is disallowed" when a locked flag's <clinit> default was patched.
    checkFieldExists(FLAG_LAZY_XML_FIELD, "Phenotype flag locking")
    val setDefault = flagImplSetDefaultFingerprint().method
    val setDefaultDescriptor = "$FLAG_IMPL_CLASS->n(Ljava/lang/Object;Z)Z"
    check(!AccessFlags.STATIC.isSet(setDefault.accessFlags)) {
        "$setDefaultDescriptor became static"
    }
    val defaultRegs = setDefault.assertRegisterCount(FLAG_SET_DEFAULT_REGISTERS, setDefaultDescriptor)
    check(defaultRegs - FLAG_SET_DEFAULT_PARAM_WORDS >= 1) {
        "$setDefaultDescriptor has no local scratch register below p0"
    }
    check(defaultRegs <= PACKED_INVOKE_REGISTER_LIMIT) {
        "$setDefaultDescriptor register count $defaultRegs exceeds 35c nibble limit"
    }
    val defaultImpl = setDefault.implementation ?: error("$setDefaultDescriptor has no implementation")
    check(defaultImpl.tryBlocks.size == 2) {
        "Expected 2 try blocks in $setDefaultDescriptor, found ${defaultImpl.tryBlocks.size}"
    }
    val defaultBody = setDefault.instructions.toList()
    check(
        defaultBody.size > 10 &&
            defaultBody[0].opcodeName() == "CONST_STRING" &&
            defaultBody[0].stringOrNull() == FLAG_ALREADY_CREATED_PREFIX &&
            defaultBody[0].destinationRegisterOrNull() == 0 &&
            defaultBody[1].stringOrNull() == FLAG_RESET_DISALLOWED_PREFIX,
    ) {
        "$setDefaultDescriptor no longer opens with its expected error message constants"
    }
    val deepEqualsIndex = defaultBody.indexOfSoleCall(OBJECTS_DEEP_EQUALS, setDefaultDescriptor)
    check(deepEqualsIndex > 1 && defaultBody[deepEqualsIndex - 1].opcodeName() == "IF_EQZ") {
        "$setDefaultDescriptor no longer guards $OBJECTS_DEEP_EQUALS with if-eqz"
    }
    val storeDefaultIndex = defaultBody.branchTargetIndex(
        deepEqualsIndex - 1,
        "$setDefaultDescriptor initial default store",
    )
    check(defaultBody[storeDefaultIndex].opcodeName() == "APUT_OBJECT") {
        "$setDefaultDescriptor initial default target at $storeDefaultIndex is not aput-object"
    }
    val monitorExitIndex = (deepEqualsIndex + 1 until storeDefaultIndex)
        .firstOrNull { defaultBody[it].opcodeName() == "MONITOR_EXIT" }
        ?: error("$setDefaultDescriptor has no monitor-exit between deepEquals and aput-object")
    check(
        deepEqualsIndex + 4 < monitorExitIndex &&
            defaultBody[deepEqualsIndex + 4].opcodeName() == "IF_NEZ" &&
            defaultBody.branchTargetIndex(deepEqualsIndex + 4, "$setDefaultDescriptor lazy-xml branch") ==
            monitorExitIndex,
    ) {
        "$setDefaultDescriptor no longer branches on isLazyXml to monitor-exit"
    }
    check(
        monitorExitIndex + 1 < storeDefaultIndex &&
            defaultBody[monitorExitIndex + 1].opcodeName().startsWith("GOTO") &&
            defaultBody[
                defaultBody.branchTargetIndex(
                    monitorExitIndex + 1,
                    "$setDefaultDescriptor monitor-exit return",
                ),
            ].opcodeName() == "RETURN",
    ) {
        "$setDefaultDescriptor monitor-exit no longer jumps to return"
    }

    setDefault.addInstructionsWithLabels(
        deepEqualsIndex,
        """
            iget-object v0, p0, $FLAG_NAME_FIELD
            invoke-static { v0 }, $IS_FLAG_LOCKED
            move-result v0
            if-eqz v0, :$NOT_LOCKED_DEFAULT_LABEL
            if-nez p2, :$KEEP_EXISTING_DEFAULT_LABEL
            iget-boolean v0, p0, $FLAG_LAZY_XML_FIELD
            if-eqz v0, :$NOT_LOCKED_DEFAULT_LABEL
            const/4 v0, 0x0
            iput-boolean v0, p0, $FLAG_LAZY_XML_FIELD
            goto :$STORE_DEFAULT_LABEL
            :$KEEP_EXISTING_DEFAULT_LABEL
            const/4 p1, 0x0
            goto :$EXIT_MONITOR_LABEL
            :$NOT_LOCKED_DEFAULT_LABEL
            const-string v0, "$FLAG_ALREADY_CREATED_PREFIX"
        """.trimIndent(),
        ExternalLabel(STORE_DEFAULT_LABEL, defaultBody[storeDefaultIndex]),
        ExternalLabel(EXIT_MONITOR_LABEL, defaultBody[monitorExitIndex]),
    )
}
