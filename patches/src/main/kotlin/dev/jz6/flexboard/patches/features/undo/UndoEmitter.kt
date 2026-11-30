package dev.jz6.flexboard.patches.features.undo

import app.morphe.patcher.extensions.InstructionExtensions.addInstructionsWithLabels
import app.morphe.patcher.extensions.InstructionExtensions.instructions
import app.morphe.patcher.util.proxy.mutableTypes.MutableMethod
import app.morphe.patcher.util.smali.ExternalLabel
import com.android.tools.smali.dexlib2.iface.instruction.OneRegisterInstruction
import com.android.tools.smali.dexlib2.iface.instruction.ReferenceInstruction
import com.android.tools.smali.dexlib2.iface.instruction.TwoRegisterInstruction
import com.android.tools.smali.dexlib2.iface.reference.MethodReference
import dev.jz6.flexboard.patches.shared.assertRegisterCount
import dev.jz6.flexboard.patches.shared.callsMethod
import dev.jz6.flexboard.patches.shared.fieldDescriptor
import dev.jz6.flexboard.patches.shared.fieldReferenceOrNull
import dev.jz6.flexboard.patches.shared.destinationRegistersOrEmpty
import dev.jz6.flexboard.patches.shared.invokeRegisterAt
import dev.jz6.flexboard.patches.shared.invokeRegisterCount
import dev.jz6.flexboard.patches.shared.opcodeName
import dev.jz6.flexboard.patches.shared.sole
import dev.jz6.flexboard.patches.shared.validateScratchRegisters

/**
 * Asserted rather than adapted to. Every register below is read off the anchor instructions, but
 * the *scratch* choice rests on knowing what the rest of the handler and the epilogue do with
 * v1–v3, which is a property of this build. Failing loudly beats guessing in a 34-register method.
 */
private const val HANDLE_EVENT_REGISTER_COUNT = 36

/** How far back from the sole `Loto;->a(I)` call the handler's own prologue can be. */
private const val ANCHOR_SEARCH_WINDOW = 12

private const val NOT_RIGHTWARD_LABEL = "flexboard_not_rightward"
private const val UNDO_DONE_LABEL = "flexboard_undo_done"

/**
 * Registers the emitted block borrows (`slot`, `value`, `falseFlag`).
 *
 * Derived from CFG liveness (`preflight.live_free`) on `LatinIme->p(Loak;)Z` (18.6.3, 36
 * registers): at the `if-nez` insertion point (`pc 2649`), live registers are `{0, 1, 2, 3, 8, 9,
 * 12, 13}` (`v2` holds `Lfxy;`, read at `pc 3059`; `v3` is the suppression flag); at the handled
 * exit (`pc 3087`), only `{9, 12, 13}` are live. `v4`, `v5`, and `v6` are dead at both sites and
 * fit within the 4-bit nibble range (`< 16`) required by `35c` `invoke-virtual` calls.
 */
private val SCRATCH_REGISTERS = listOf(4, 5, 6)

/*
 * `flexboard_undo_enabled` used to live here, as a switch on Flexboard's settings screen.
 *
 * It was removed deliberately. Reading it meant reaching the preference store from inside the
 * dispatcher, which meant resolving the IME's `Context` out of a field on `AbstractIme` — and every
 * one of those steps is a name or a register that R8 re-rolls on each Gboard build. Undo is
 * strictly additive (swiping right did nothing before this patch existed) and Gboard fills the undo
 * slot whether or not Flexboard is installed, so "always on" costs a user nothing and costs the
 * next version bump one fewer derivation. The patch itself is still selectable in Morphe, which is
 * where turning a feature off belongs.
 */

/** Everything the emitted undo needs, read out of the handler that performs Gboard's own undo. */
private data class StockUndo(
    val slotField: String,
    val available: String,
    val get: String,
    val committableText: String,
    val recommit: String,
    val clear: String,
)

/**
 * Reads the stock `UNDO_MULTI_DELETION` handler and returns the members it uses.
 *
 * ## Why every one of these is derived rather than named
 *
 * Four of the six share their signature with siblings on the same class, so neither the name nor
 * the shape identifies them — only what Gboard's own undo does with them:
 *
 * | member | siblings with the same signature |
 * |---|---|
 * | re-commit | `s` and `t` on `AbstractIme`, both `(L…;Z)V`, both empty stubs on the base |
 * | available | `d`, `m`, `n` on the slot, all `()Z` |
 * | clear | nine `()V` methods on the slot |
 * | slot field | resolved with the slot type, so it cannot name a stale one |
 *
 * `0.0.3-dev.1` shipped the first of those wrong: it called `s`, which existed, verified and ran,
 * and silently did nothing. The other three were the same accident waiting to happen.
 *
 * ## The anchor
 *
 * The re-commit is matched by *shape* — `AbstractIme->…(L…;Z)V` — which occurs exactly once in the
 * whole 1,544-instruction dispatcher, so it needs no name to find. Everything else is then located
 * relative to it by register: the receiver of the `Optional` getter is the slot, and the field that
 * loaded that register is where the slot lives.
 */
private fun MutableMethod.resolveStockUndo(): StockUndo {
    val anchors = instructions.withIndex().filter { (_, instruction) ->
        val reference = (instruction as? ReferenceInstruction)?.reference as? MethodReference
        reference != null && RECOMMIT_PATTERN.matches(reference.toString())
    }
    val (recommitIndex, recommitInstruction) = anchors.sole {
        "Expected exactly one `$ABSTRACT_IME->…(L…;ZZ)V` call in $LATIN_IME->p — the stock undo's " +
            "re-commit — but found $it. Gboard's own undo no longer re-commits the way " +
            "this patch mirrors, so emitting a call here would be guessing at which method puts " +
            "the text back."
    }
    check(recommitInstruction.opcodeName() == "INVOKE_VIRTUAL") {
        "The stock re-commit in $LATIN_IME->p is no longer invoke-virtual"
    }
    val recommit = (recommitInstruction as ReferenceInstruction).reference.toString()
    val committableText = RECOMMIT_PATTERN.matchEntire(recommit)!!.groupValues[1]

    val from = maxOf(0, recommitIndex - RECOMMIT_SEARCH_WINDOW)

    // The Optional getter, whose receiver is the slot. Its return type is unique on the slot class,
    // so unlike its neighbours this one really can be found by shape alone.
    val getIndex = (recommitIndex - 1 downTo from).firstOrNull {
        val reference = (instructions[it] as? ReferenceInstruction)?.reference as? MethodReference
        reference?.returnType == OPTIONAL
    } ?: error(
        "No call returning $OPTIONAL within $RECOMMIT_SEARCH_WINDOW instructions before the " +
            "re-commit in $LATIN_IME->p — the stock undo no longer reads the slot through an " +
            "Optional, so the slot cannot be identified from here",
    )
    val get = (instructions[getIndex] as ReferenceInstruction).reference.toString()
    check(instructions[getIndex].opcodeName() == "INVOKE_VIRTUAL") {
        "The stock Optional getter is no longer invoke-virtual"
    }
    val slotRegister = instructions[getIndex].invokeRegisterAt(0)
    val slotType = get.substringBefore("->")

    // Called on the same register before the getter: "is there anything to put back".
    val available = (getIndex - 1 downTo from).firstNonNullOf(
        "No `$slotType->…()Z` called on v$slotRegister before the Optional getter",
    ) { callOnRegister(it, slotRegister, returning = "Z", on = slotType) }

    // And after the re-commit: "the slot is spent".
    val clearEnd = minOf(instructions.size, recommitIndex + 1 + RECOMMIT_SEARCH_WINDOW)
    val clear = (recommitIndex + 1 until clearEnd).firstNonNullOf(
        "No `$slotType->…()V` called on v$slotRegister after the re-commit",
    ) { callOnRegister(it, slotRegister, returning = "V", on = slotType) }

    // Whatever loaded the slot register is where the slot is kept.
    val slotField = (getIndex - 1 downTo from).firstNotNullOfOrNull {
        val instruction = instructions[it]
        val writesSlot = (instruction as? TwoRegisterInstruction)?.registerA == slotRegister
        if (instruction.opcodeName() == "IGET_OBJECT" && writesSlot) {
            instruction.fieldDescriptor()
        } else {
            null
        }
    } ?: error(
        "Nothing loads v$slotRegister with an `iget-object` before the Optional getter in " +
            "$LATIN_IME->p, so the field holding the undo slot cannot be identified",
    )
    check(slotField.endsWith(":$slotType")) {
        "The field loading the slot register is $slotField, which is not a $slotType"
    }

    return StockUndo(slotField, available, get, committableText, recommit, clear)
}

/**
 * The descriptor of an `invoke-virtual` on [register] with the given return type, or null.
 *
 * [on] is the class the call must be declared against. Without it this matched any zero-argument
 * call on the right register returning the right type — including one reached through a superclass
 * or interface spelling — while every caller's failure message names a specific class. Callers
 * that genuinely do not care pass null.
 */
private fun MutableMethod.callOnRegister(
    index: Int,
    register: Int,
    returning: String,
    on: String? = null,
): String? {
    val instruction = instructions[index]
    if (instruction.opcodeName() != "INVOKE_VIRTUAL") return null
    val reference = (instruction as? ReferenceInstruction)?.reference as? MethodReference
        ?: return null
    if (reference.returnType != returning || reference.parameterTypes.isNotEmpty()) return null
    if (on != null && reference.definingClass != on) return null
    return if (instruction.invokeRegisterCount() == 1 &&
        instruction.invokeRegisterAt(0) == register
    ) {
        reference.toString()
    } else {
        null
    }
}

/** [firstNotNullOfOrNull] that fails with a diagnosis rather than returning null. */
private inline fun IntProgression.firstNonNullOf(
    onMissing: String,
    transform: (Int) -> String?,
): String = firstNotNullOfOrNull(transform) ?: error("$onMissing in $LATIN_IME->p")

internal fun MutableMethod.undoOnRightwardScrub() {
    assertRegisterCount(HANDLE_EVENT_REGISTER_COUNT, "$LATIN_IME->p")

    // Read out of Gboard's own undo handler rather than pinned. Four of these share a signature
    // with siblings on the same class, so a written-down letter is exactly what fails silently.
    val stock = resolveStockUndo()

    // The finish handler is reached only through a packed-switch, whose keys never appear in the
    // instruction stream, so it is anchored on the one call that is unique to it instead.
    val takeText = instructions.withIndex().filter { (_, it) -> it.callsMethod(SCRUB_STATE_TAKE_TEXT) }
    val takeTextIndex = takeText.sole {
        "Expected exactly one call to $SCRUB_STATE_TAKE_TEXT in $LATIN_IME->p, found " +
            "$it — SCRUB_DELETE_FINISH can no longer be told apart from its siblings"
    }.index

    // The handler's prologue, found by its shape rather than by the field's name:
    //
    //     move-result   vCount            <- the signed word count
    //     iget-object   vState, vThis, ?  <- LatinIme->R:Loto;
    //     iget-boolean  vFlag, vState, ?  <- Loto;->b:Z (suppression flag)
    //     if-nez        vFlag, :handled
    val flagCandidates =
        (takeTextIndex - 1 downTo maxOf(2, takeTextIndex - ANCHOR_SEARCH_WINDOW))
            .filter {
                instructions[it - 2].opcodeName() == "MOVE_RESULT" &&
                    instructions[it - 1].opcodeName() == "IGET_OBJECT" &&
                    instructions[it].opcodeName() == "IGET_BOOLEAN" &&
                    instructions[it + 1].opcodeName() == "IF_NEZ"
            }
    val flagIndex = flagCandidates.sole {
        "Expected exactly one `move-result` / `iget-object` / `iget-boolean` / `if-nez` run " +
            "within $ANCHOR_SEARCH_WINDOW instructions before $SCRUB_STATE_TAKE_TEXT, found " +
            "$it — the SCRUB_DELETE_FINISH prologue has changed shape, and the " +
            "suppression flag can no longer be told apart from its neighbours by position"
    }

    val countMove = instructions[flagIndex - 2]
    check(countMove.opcodeName() == "MOVE_RESULT") {
        "Expected `move-result` before the scrub-state read, found `${countMove.opcode.name}`"
    }
    val countRegister = (countMove as OneRegisterInstruction).registerA

    val stateRead = instructions[flagIndex - 1] as TwoRegisterInstruction
    val stateRegister = stateRead.registerA
    val thisRegister = stateRead.registerB

    val flagRead = instructions[flagIndex] as TwoRegisterInstruction
    val flagRegister = flagRead.registerA
    val suppressedField = flagRead.fieldDescriptor()

    val test = instructions[flagIndex + 1]
    check(test.opcodeName() == "IF_NEZ") {
        "Expected `if-nez` immediately after the read of $suppressedField, found " +
            "`${test.opcode.name}` — the handled-exit branch this patch relies on is gone"
    }
    val testedRegister = (test as OneRegisterInstruction).registerA
    check(testedRegister == flagRegister) {
        "The `if-nez` tests v$testedRegister, not the suppression flag in v$flagRegister"
    }

    // The slot field is declared on LatinIme, and the scrub-state field read right here is a
    // direct local proof that `thisRegister` holds LatinIme and `stateRegister` holds the scrub
    // state whose suppression flag is tested immediately after.
    val slotOwner = stock.slotField.substringBefore("->")
    check(slotOwner == LATIN_IME) {
        "The undo slot moved to $slotOwner; the nearby LatinIme field read needs re-derivation"
    }
    val scrubStateClass = SCRUB_STATE_TAKE_TEXT.substringBefore("->")
    check(
        stateRead.fieldReferenceOrNull()?.definingClass == slotOwner &&
            stateRead.fieldDescriptor().endsWith(":$scrubStateClass"),
    ) {
        "Expected `${stateRead.fieldDescriptor()}` to load $scrubStateClass off $slotOwner"
    }
    check(
        flagRead.registerB == stateRegister &&
            flagRead.fieldReferenceOrNull()?.definingClass == scrubStateClass,
    ) {
        "Expected $suppressedField to be read off v$stateRegister ($scrubStateClass), " +
            "found v${flagRead.registerB}"
    }

    val (slot, value, falseFlag) = SCRATCH_REGISTERS

    // The shared check rather than a local distinctness test. The hand-rolled version this replaces
    // caught collisions but not the nibble range, and the emission below includes a `35c` invoke,
    // whose registers are four bits each — a scratch slot above v15 would assemble and then fail to
    // verify on a device, which is the one place this project cannot read the error from.
    validateScratchRegisters(
        scratch = SCRATCH_REGISTERS,
        avoid = listOf(countRegister, stateRegister, thisRegister, flagRegister, 12, 13),
        what = "$LATIN_IME->p",
        registerCount = HANDLE_EVENT_REGISTER_COUNT,
    )

    // A leftward or empty scrub leaves on the first comparison with nothing touched, which is what
    // keeps Gboard's own path byte-identical in the common case.
    addInstructionsWithLabels(
        flagIndex + 1,
        """
            if-lez v$countRegister, :$NOT_RIGHTWARD_LABEL
            iget-object v$slot, v$thisRegister, ${stock.slotField}
            invoke-virtual { v$slot }, ${stock.available}
            move-result v$value
            if-eqz v$value, :$UNDO_DONE_LABEL
            invoke-virtual { v$slot }, ${stock.get}
            move-result-object v$value
            invoke-virtual { v$value }, $OPTIONAL_IS_PRESENT
            move-result v$flagRegister
            if-eqz v$flagRegister, :$UNDO_DONE_LABEL
            invoke-virtual { v$value }, $OPTIONAL_GET
            move-result-object v$value
            check-cast v$value, ${stock.committableText}
            const/4 v$flagRegister, 0x1
            const/4 v$falseFlag, 0x0
            invoke-virtual { v$thisRegister, v$value, v$flagRegister, v$falseFlag }, ${stock.recommit}
            invoke-virtual { v$slot }, ${stock.clear}
            :$UNDO_DONE_LABEL
            const/4 v$flagRegister, 0x1
        """,
        // The stock `if-nez`, captured before the insertion shifts indices. A leftward or empty
        // scrub skips straight to it with the flag untouched, so Gboard's own path runs unchanged;
        // a rightward one falls into it with the flag forced on, and Gboard branches to its own
        // handled exit. Nothing here has to name that exit, which is reachable only through the
        // packed-switch.
        ExternalLabel(NOT_RIGHTWARD_LABEL, test),
    )
}
