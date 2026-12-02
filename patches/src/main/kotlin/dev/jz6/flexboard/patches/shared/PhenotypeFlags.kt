package dev.jz6.flexboard.patches.shared

import app.morphe.patcher.extensions.InstructionExtensions.addInstruction
import app.morphe.patcher.extensions.InstructionExtensions.instructions
import app.morphe.patcher.extensions.InstructionExtensions.replaceInstruction
import app.morphe.patcher.patch.BytecodePatchContext
import app.morphe.patcher.util.proxy.mutableTypes.MutableMethod
import com.android.tools.smali.dexlib2.iface.instruction.Instruction
import com.android.tools.smali.dexlib2.iface.instruction.OneRegisterInstruction
import com.android.tools.smali.dexlib2.iface.instruction.SwitchPayload
import com.android.tools.smali.dexlib2.iface.instruction.WideLiteralInstruction

/**
 * Flipping or overriding the compiled-in default of Gboard's Phenotype flags.
 *
 * ## Why any of this is necessary
 *
 * Phenotype registers flags per package **and signing identity**. A Morphe build is resigned, so
 * GMS never attributes the flags to Gboard, the sync never lands, and every flag keeps whatever
 * default was compiled into the APK. On 18.0.3 the corrected scan finds 662 booleans shipping
 * `false` (and one unresolved default). Most are
 * genuinely off for everyone — experiments, staged rollouts, dead code — but the ones Google
 * enables server-side are simply lost on a patched build, with no error and no setting to notice.
 *
 * ## The shape, and the trap underneath it
 *
 * Each flag is a triple in some class's `<clinit>`:
 *
 * ```
 * const-string   v0, "enable_grammar_checker"
 * const/4        v1, 0x0                      <- the default; 0x0 becomes 0x1
 * invoke-static  {v0, v1}, Lodl;->a(Ljava/lang/String;Z)Lodi;
 * ```
 *
 * Some boolean flags use `Lodl;->m(Ljava/lang/String;Z)Lodi;`, which always hardcodes default
 * `false` inside `Lodl;->m` and passes its boolean parameter as `allowOverride` (`Lodo` vs
 * `Lodf`). Long flags use `Lodl;->c(Ljava/lang/String;J)Lodi;` and string flags use
 * `Lodl;->e(Ljava/lang/String;Ljava/lang/String;)Lodi;`.
 *
 * The name is a string, so R8 cannot move it, and it is the only durable anchor here. But the
 * default register is *reused* down the whole method — six flags in `Lika;` all pass `v1`, and
 * long/string `<clinit>`s hoist constants across sibling flags as well — so "find a constant near
 * the name" is not enough. A flag may inherit a constant written before its name, or a later flag
 * may reuse the constant this flag writes. The helpers check both directions; a shared value is
 * refused unless explicitly listed in `isolating`, which inserts an override scoped to that one
 * flag's factory call.
 */
private const val BOOLEAN_FLAG_FACTORY = "Lodl;->a(Ljava/lang/String;Z)Lodi;"
private const val BOOLEAN_FLAG_RELEASE_OFF_FACTORY = "Lodl;->m(Ljava/lang/String;Z)Lodi;"
private const val LONG_FLAG_FACTORY = "Lodl;->c(Ljava/lang/String;J)Lodi;"
private const val STRING_FLAG_FACTORY = "Lodl;->e(Ljava/lang/String;Ljava/lang/String;)Lodi;"

/** How far after the name the factory call may sit before this stops looking like the triple. */
private const val FACTORY_WINDOW = 5

/**
 * Forces the named boolean Phenotype flags on by rewriting their compiled-in defaults.
 *
 * By default a flag must load its own constant between its name and the factory call. Flags listed
 * in [isolating] are the exception: Gboard hoists one zero and feeds it to several flags in the
 * same `<clinit>`, so there is no constant belonging to the flag alone. Those get a dedicated
 * constant inserted for their call; the shared register is restored when later code reads it,
 * leaving every sibling on the original zero.
 *
 * [isolating] is opt-in rather than a silent fallback. The strict rule exists because flipping a
 * shared constant turns on flags nobody asked for, and a fallback would hide exactly that.
 */
internal fun BytecodePatchContext.forceFlagsOn(
    vararg names: String,
    isolating: Set<String> = emptySet(),
) {
    forceBooleanFlags(names.associateWith { true }, isolating = isolating)
}

/**
 * Forces the named boolean Phenotype [flags] to their requested boolean values (`true` or `false`),
 * supporting both `Lodl;->a(Ljava/lang/String;Z)Lodi;` and `Lodl;->m(Ljava/lang/String;Z)Lodi;`,
 * and registers all touched flags in [lockPhenotypeFlags].
 */
internal fun BytecodePatchContext.forceBooleanFlags(
    flags: Map<String, Boolean>,
    isolating: Set<String> = emptySet(),
) {
    checkMethodExists(BOOLEAN_FLAG_FACTORY, "the Phenotype boolean flag factory")
    checkMethodExists(BOOLEAN_FLAG_RELEASE_OFF_FACTORY, "the Phenotype release-off boolean flag factory")
    forceTypedFlags(
        flags = flags,
        isolating = isolating,
        typeLabel = "boolean",
        expectedFactoryDescription = "$BOOLEAN_FLAG_FACTORY or $BOOLEAN_FLAG_RELEASE_OFF_FACTORY",
        findCallIndex = ::booleanFlagCallIndex,
    ) { name, nameIndex, body, target, isIsolating ->
        rewriteBooleanFlagDefault(name, nameIndex, body, target, isIsolating)
    }
}

/**
 * Forces the named `long` Phenotype [flags] (`Lodl;->c(Ljava/lang/String;J)Lodi;`) to their
 * requested values, with shared-register detection / [isolating] overrides and [lockPhenotypeFlags]
 * registration.
 */
internal fun BytecodePatchContext.forceLongFlags(
    flags: Map<String, Long>,
    isolating: Set<String> = emptySet(),
) {
    checkMethodExists(LONG_FLAG_FACTORY, "the Phenotype long flag factory")
    forceTypedFlags(
        flags = flags,
        isolating = isolating,
        typeLabel = "long",
        expectedFactoryDescription = LONG_FLAG_FACTORY,
        findCallIndex = ::longFlagCallIndex,
    ) { name, nameIndex, body, target, isIsolating ->
        rewriteLongFlagDefault(name, nameIndex, body, target, isIsolating)
    }
}

/**
 * Forces the named `String` Phenotype [flags] (`Lodl;->e(Ljava/lang/String;Ljava/lang/String;)Lodi;`)
 * to their requested values, with shared-register detection / [isolating] overrides and
 * [lockPhenotypeFlags] registration.
 */
internal fun BytecodePatchContext.forceStringFlags(
    flags: Map<String, String>,
    isolating: Set<String> = emptySet(),
) {
    checkMethodExists(STRING_FLAG_FACTORY, "the Phenotype string flag factory")
    forceTypedFlags(
        flags = flags,
        isolating = isolating,
        typeLabel = "string",
        expectedFactoryDescription = STRING_FLAG_FACTORY,
        findCallIndex = ::stringFlagCallIndex,
    ) { name, nameIndex, body, target, isIsolating ->
        rewriteStringFlagDefault(name, nameIndex, body, target, isIsolating)
    }
}

private fun <T> BytecodePatchContext.forceTypedFlags(
    flags: Map<String, T>,
    isolating: Set<String>,
    typeLabel: String,
    expectedFactoryDescription: String,
    findCallIndex: (List<Instruction>, Int) -> Int?,
    rewrite: MutableMethod.(String, Int, List<Instruction>, T, Boolean) -> Unit,
) {
    require(isolating.all { it in flags }) {
        "isolating names a flag that is not being forced: ${(isolating - flags.keys).sorted()}"
    }
    if (flags.isEmpty()) return

    val wanted = flags.keys

    // One pass over every class: the flags are spread across unrelated <clinit>s, and resolving
    // each by its own fingerprint would mean hardcoding obfuscated class letters that move on every
    // Gboard build. The name string is the only durable anchor.
    val holders = methodsMatching { method ->
        method.name == "<clinit>" &&
            method.implementation?.instructions?.any { it.stringOrNull() in wanted } == true
    }

    val flipped = mutableSetOf<String>()
    val mentioned = mutableSetOf<String>()
    val elsewhere = mutableMapOf<String, MutableList<String>>()

    for (holder in holders) {
        val body = holder.implementation?.instructions?.toList() ?: continue
        val descriptor = holder.toDescriptor()
        val mutable = mutableClassDefBy(holder.definingClass).methods
            .single { it.toDescriptor() == descriptor }

        // Descending, so an earlier rewrite cannot shift the index of a later one in the same method.
        val sites = body.withIndex()
            .filter { (_, instruction) -> instruction.stringOrNull() in wanted }
            .sortedByDescending { it.index }
        for ((nameIndex, instruction) in sites) {
            val name = instruction.stringOrNull()!!
            mentioned += name
            if (findCallIndex(body, nameIndex) == null) {
                elsewhere.getOrPut(name) { mutableListOf() } += descriptor
                continue
            }
            mutable.rewrite(name, nameIndex, body, flags.getValue(name), name in isolating)
            flipped += name
        }
    }

    val wrongType = (mentioned - flipped).filter { it in elsewhere }
    check(wrongType.isEmpty()) {
        wrongType.sorted().joinToString("; ") { name ->
            "\"$name\" is named in ${elsewhere[name]?.sorted()} but none of those is followed by " +
                "$expectedFactoryDescription within $FACTORY_WINDOW instructions"
        } + " — the flag exists and is no longer a $typeLabel, and writing one into it would corrupt it"
    }

    val missing = wanted - flipped
    check(missing.isEmpty()) {
        "These Phenotype flags are not declared anywhere in the dex: ${missing.sorted()} — " +
            "Gboard has renamed or dropped them; silently enabling only a subset is not success."
    }

    lockPhenotypeFlags(*wanted.toTypedArray())
}

/**
 * Index of the boolean-flag factory call (`Lodl;->a` or `Lodl;->m`) this flag name feeds, or
 * `null` when it feeds none.
 */
internal fun booleanFlagCallIndex(body: List<Instruction>, nameIndex: Int): Int? {
    val nameRegister = (body.getOrNull(nameIndex) as? OneRegisterInstruction)?.registerA
        ?: return null
    for (index in nameIndex + 1 until minOf(nameIndex + 1 + FACTORY_WINDOW, body.size)) {
        // A subsequent name starts another declaration; never borrow that flag's boolean call.
        if (body[index].stringOrNull() != null) return null
        val insn = body[index]
        if ((insn.callsMethod(BOOLEAN_FLAG_FACTORY) || insn.callsMethod(BOOLEAN_FLAG_RELEASE_OFF_FACTORY)) &&
            insn.invokeRegisterCount() == 2 &&
            insn.invokeRegisterAt(0) == nameRegister
        ) {
            return index
        }
    }
    return null
}

/**
 * Index of the long-flag factory call (`Lodl;->c`) this flag name feeds, or `null` when it
 * feeds none.
 */
internal fun longFlagCallIndex(body: List<Instruction>, nameIndex: Int): Int? {
    val nameRegister = (body.getOrNull(nameIndex) as? OneRegisterInstruction)?.registerA
        ?: return null
    for (index in nameIndex + 1 until minOf(nameIndex + 1 + FACTORY_WINDOW, body.size)) {
        if (body[index].stringOrNull() != null) return null
        val insn = body[index]
        if (insn.callsMethod(LONG_FLAG_FACTORY) &&
            insn.invokeRegisterCount() == 3 &&
            insn.invokeRegisterAt(0) == nameRegister &&
            insn.invokeRegisterAt(2) == insn.invokeRegisterAt(1) + 1
        ) {
            return index
        }
    }
    return null
}

/**
 * Index of the string-flag factory call (`Lodl;->e`) this flag name feeds, or `null` when it
 * feeds none. Unlike boolean/long declarations, the flag's own default `const-string` may sit
 * between [nameIndex] and the factory call, so scanning stops on [nameRegister] overwrite or
 * another `Lodl;->` factory call rather than on every string literal.
 */
internal fun stringFlagCallIndex(body: List<Instruction>, nameIndex: Int): Int? {
    val nameRegister = (body.getOrNull(nameIndex) as? OneRegisterInstruction)?.registerA
        ?: return null
    for (index in nameIndex + 1 until minOf(nameIndex + 1 + FACTORY_WINDOW, body.size)) {
        val insn = body[index]
        if (insn.callsMethod(STRING_FLAG_FACTORY) &&
            insn.invokeRegisterCount() == 2 &&
            insn.invokeRegisterAt(0) == nameRegister
        ) {
            return index
        }
        if (nameRegister in insn.destinationRegistersOrEmpty()) return null
        if (insn.methodDescriptorOrNull()?.startsWith("Lodl;->") == true) return null
    }
    return null
}

/** Escapes [value] for embedding inside a smali `const-string vN, "..."` instruction. */
internal fun escapeSmaliString(value: String): String = buildString(value.length) {
    for (ch in value) {
        when (ch) {
            '\\' -> append("\\\\")
            '"' -> append("\\\"")
            '\n' -> append("\\n")
            '\r' -> append("\\r")
            '\t' -> append("\\t")
            '\b' -> append("\\b")
            '\u000C' -> append("\\f")
            else -> if (ch.code < 0x20 || ch.code == 0x7F) {
                append("\\u%04x".format(ch.code))
            } else {
                append(ch)
            }
        }
    }
}

private fun findDefaultConstIndex(
    body: List<Instruction>,
    nameIndex: Int,
    callIndex: Int,
    targetRegisters: Set<Int>,
    name: String,
    descriptor: String,
): Pair<Int?, Int> {
    val ownIndex = (nameIndex + 1 until callIndex).lastOrNull { index ->
        body[index].destinationRegistersOrEmpty().any { it in targetRegisters }
    }
    val constIndex = ownIndex
        ?: (0 until nameIndex).lastOrNull { index ->
            body[index].destinationRegistersOrEmpty().any { it in targetRegisters }
        }
        ?: error(
            "\"$name\" in $descriptor reads ${targetRegisters.sorted().joinToString { "v$it" }} as " +
                "its default but nothing in this <clinit> ever writes it — the call no longer has " +
                "the shape this patch understands",
        )
    return ownIndex to constIndex
}

private fun forwardUsage(
    body: List<Instruction>,
    callIndex: Int,
    registers: Set<Int>,
): Pair<Int, Int?> {
    val nextWrite = (callIndex + 1 until body.size).firstOrNull { index ->
        body[index].destinationRegistersOrEmpty().any { it in registers }
    } ?: body.size
    val laterReader = (callIndex + 1 until nextWrite).firstOrNull { index ->
        body[index].registersRead().any { it in registers }
    }
    return nextWrite to laterReader
}

private fun restoreIndexAfterCall(body: List<Instruction>, callIndex: Int): Int {
    val movesResult = body.getOrNull(callIndex + 1)?.opcodeName()?.startsWith("MOVE_RESULT") == true
    return callIndex + if (movesResult) 2 else 1
}

private fun assertSafeControlFlow(
    body: List<Instruction>,
    constIndex: Int,
    nameIndex: Int,
    callIndex: Int,
    restoreIndex: Int,
    nextWrite: Int,
    name: String,
    descriptor: String,
) {
    check(body.none { it is SwitchPayload || it.opcodeName().endsWith("SWITCH") }) {
        "\"$name\" holder $descriptor contains a switch; control flow needs a CFG check"
    }
    for ((i, insn) in body.withIndex()) {
        val op = insn.opcodeName()
        if (!op.startsWith("GOTO") && !op.startsWith("IF_")) continue
        val target = body.branchTargetIndex(i, "\"$name\" in $descriptor")
        check(target > i) {
            "\"$name\" holder $descriptor has a backward branch ($i -> $target); control flow needs a CFG check"
        }
        check(!(i < constIndex && target > constIndex)) {
            "\"$name\" holder $descriptor has control flow ($i -> $target) that can skip the default constant at $constIndex"
        }
        check(i !in nameIndex until restoreIndex) {
            "\"$name\" holder $descriptor has a control flow branch at $i inside the flag declaration"
        }
        check(target !in (nameIndex + 1)..restoreIndex) {
            "\"$name\" holder $descriptor has control flow ($i -> $target) landing inside the flag declaration"
        }
        check(!(nextWrite < body.size && i in (callIndex + 1) until nextWrite && target > nextWrite)) {
            "\"$name\" holder $descriptor has control flow ($i -> $target) that can bypass the overwrite at $nextWrite"
        }
    }
}

internal fun MutableMethod.rewriteBooleanFlagDefault(
    name: String,
    nameIndex: Int,
    body: List<Instruction>,
    target: Boolean,
    isolating: Boolean,
) {
    val descriptor = toDescriptor()

    val callIndex = booleanFlagCallIndex(body, nameIndex)
        ?: error(
            "\"$name\" in $descriptor is not followed by $BOOLEAN_FLAG_FACTORY or " +
                "$BOOLEAN_FLAG_RELEASE_OFF_FACTORY within $FACTORY_WINDOW instructions — it is no " +
                "longer a boolean flag, and whatever it is now would be corrupted by writing a boolean into it",
        )
    val callInsn = body[callIndex]
    val nameRegister = callInsn.invokeRegisterAt(0)
    val booleanRegister = callInsn.invokeRegisterAt(1)
    check(booleanRegister != nameRegister) {
        "\"$name\" in $descriptor shares v$booleanRegister between flag name and boolean default"
    }
    check(booleanRegister in 0..255) {
        "\"$name\" in $descriptor uses v$booleanRegister outside 8-bit const range"
    }

    val (ownIndex, constIndex) = findDefaultConstIndex(
        body, nameIndex, callIndex, setOf(booleanRegister), name, descriptor,
    )
    val literal = when (val instruction = body[constIndex]) {
        // Order matters: NarrowLiteralInstruction extends WideLiteralInstruction, so the wide arm
        // matches both. A const-wide reaching here would be replaced by a narrow const and orphan
        // its high half, so refuse it by name rather than by interface.
        is WideLiteralInstruction -> {
            check(
                instruction.opcodeName().startsWith("CONST") &&
                    !instruction.opcodeName().startsWith("CONST_WIDE"),
            ) {
                "\"$name\"'s default in $descriptor is a ${instruction.opcodeName()} — a " +
                    "non-boolean write; this patch cannot replace it with a boolean literal"
            }
            instruction.wideLiteral
        }
        else -> error("\"$name\"'s default in $descriptor is not a literal")
    }
    check(literal == 0L || literal == 1L) {
        "\"$name\" in $descriptor has non-boolean literal $literal"
    }

    val (nextWrite, laterReader) = forwardUsage(body, callIndex, setOf(booleanRegister))
    val restoreIndex = restoreIndexAfterCall(body, callIndex)

    val isReleaseOffFactory = callInsn.callsMethod(BOOLEAN_FLAG_RELEASE_OFF_FACTORY)
    if (isReleaseOffFactory) {
        check(target) {
            "\"$name\" in $descriptor uses $BOOLEAN_FLAG_RELEASE_OFF_FACTORY which already " +
                "defaults to false — forcing false would claim credit for nothing"
        }
        if (literal == 1L) {
            check(!isolating) {
                "\"$name\" in $descriptor already passes 0x1 to $BOOLEAN_FLAG_RELEASE_OFF_FACTORY " +
                    "so rewriting the factory call does not modify v$booleanRegister; drop it from isolating"
            }
            assertSafeControlFlow(body, constIndex, nameIndex, callIndex, restoreIndex, nextWrite, name, descriptor)
            replaceBooleanReleaseOffCall(callIndex, callInsn, nameRegister, booleanRegister)
            return
        }
    } else {
        val targetLiteral = if (target) 1L else 0L
        check(literal != targetLiteral) {
            "\"$name\" already defaults to $literal in $descriptor, not ${1L - targetLiteral} — " +
                "this patch would be claiming credit for nothing and hiding a real change"
        }
    }

    assertSafeControlFlow(body, constIndex, nameIndex, callIndex, restoreIndex, nextWrite, name, descriptor)

    val targetLiteral = if (target) 1L else 0L
    if (ownIndex == null || laterReader != null) {
        check(isolating) {
            val why = if (ownIndex == null) {
                "takes its default from a register loaded before the flag's own name"
            } else {
                "shares its default with ${body[laterReader!!].stringOrNull()?.let { "\"$it\"" } ?: "a later read"} " +
                    "at index $laterReader, which reads v$booleanRegister before anything rewrites it"
            }
            "\"$name\" in $descriptor $why — the constant is shared with other flags in this " +
                "<clinit>, and rewriting it would affect them too. Pass it in isolating = ... to " +
                "give it a constant of its own instead."
        }
        if (isReleaseOffFactory) {
            replaceBooleanReleaseOffCall(callIndex, callInsn, nameRegister, booleanRegister)
        }
        if (laterReader != null) {
            emitBooleanConst(restoreIndex, booleanRegister, literal, replace = false)
        }
        emitBooleanConst(callIndex, booleanRegister, targetLiteral, replace = false)
        return
    }

    check(!isolating) {
        "\"$name\" in $descriptor loads its own default and nothing later reads it, so it no " +
            "longer needs the isolating emission — drop it from isolating = ... rather than " +
            "leave a claim about Gboard's bytecode that stopped being true."
    }
    if (isReleaseOffFactory) {
        replaceBooleanReleaseOffCall(callIndex, callInsn, nameRegister, booleanRegister)
    }
    emitBooleanConst(constIndex, booleanRegister, targetLiteral, replace = true)
}

private fun MutableMethod.replaceBooleanReleaseOffCall(
    callIndex: Int,
    callInsn: Instruction,
    nameRegister: Int,
    booleanRegister: Int,
) {
    if (callInsn.opcodeName().endsWith("_RANGE")) {
        check(booleanRegister == nameRegister + 1) {
            "Range invoke at $callIndex has non-consecutive registers v$nameRegister, v$booleanRegister"
        }
        replaceInstruction(
            callIndex,
            "invoke-static/range { v$nameRegister .. v$booleanRegister }, $BOOLEAN_FLAG_FACTORY",
        )
    } else {
        check(nameRegister < PACKED_INVOKE_REGISTER_LIMIT && booleanRegister < PACKED_INVOKE_REGISTER_LIMIT) {
            "Packed invoke at $callIndex uses register >= 16 (v$nameRegister, v$booleanRegister)"
        }
        replaceInstruction(
            callIndex,
            "invoke-static { v$nameRegister, v$booleanRegister }, $BOOLEAN_FLAG_FACTORY",
        )
    }
}

private fun MutableMethod.emitBooleanConst(
    index: Int,
    register: Int,
    literal: Long,
    replace: Boolean,
) {
    val hex = literal.toString(16)
    if (register < PACKED_INVOKE_REGISTER_LIMIT) {
        if (replace) replaceInstruction(index, "const/4 v$register, 0x$hex")
        else addInstruction(index, "const/4 v$register, 0x$hex")
    } else {
        if (replace) replaceInstruction(index, "const/16 v$register, 0x$hex")
        else addInstruction(index, "const/16 v$register, 0x$hex")
    }
}

internal fun MutableMethod.rewriteLongFlagDefault(
    name: String,
    nameIndex: Int,
    body: List<Instruction>,
    target: Long,
    isolating: Boolean,
) {
    val descriptor = toDescriptor()

    val callIndex = longFlagCallIndex(body, nameIndex)
        ?: error(
            "\"$name\" in $descriptor is not followed by $LONG_FLAG_FACTORY within " +
                "$FACTORY_WINDOW instructions — it is no longer a long flag",
        )
    val callInsn = body[callIndex]
    val nameRegister = callInsn.invokeRegisterAt(0)
    val lowReg = callInsn.invokeRegisterAt(1)
    val highReg = callInsn.invokeRegisterAt(2)
    check(nameRegister != lowReg && nameRegister != highReg) {
        "\"$name\" in $descriptor shares v$nameRegister with long pair v$lowReg/v$highReg"
    }
    check(lowReg in 0..255) {
        "\"$name\" in $descriptor uses v$lowReg outside 8-bit const-wide range"
    }

    val pairRegs = setOf(lowReg, highReg)
    val (ownIndex, constIndex) = findDefaultConstIndex(
        body, nameIndex, callIndex, pairRegs, name, descriptor,
    )
    val constInsn = body[constIndex]
    check(constInsn is WideLiteralInstruction && constInsn.opcodeName().startsWith("CONST_WIDE")) {
        "\"$name\"'s default in $descriptor is a ${constInsn.opcodeName()}, expected CONST_WIDE*"
    }
    check((constInsn as OneRegisterInstruction).registerA == lowReg) {
        "\"$name\"'s default in $descriptor writes v${constInsn.registerA} instead of v$lowReg"
    }
    val literal = constInsn.wideLiteral
    check(literal != target) {
        "\"$name\" already defaults to $literal in $descriptor — forcing $target would be a no-op"
    }

    val (nextWrite, laterReader) = forwardUsage(body, callIndex, pairRegs)
    val restoreIndex = restoreIndexAfterCall(body, callIndex)
    assertSafeControlFlow(body, constIndex, nameIndex, callIndex, restoreIndex, nextWrite, name, descriptor)

    if (ownIndex == null || laterReader != null) {
        check(isolating) {
            val why = if (ownIndex == null) {
                "takes its long default from registers loaded before the flag's own name"
            } else {
                "shares its long default with index $laterReader, which reads v$lowReg/v$highReg before anything rewrites them"
            }
            "\"$name\" in $descriptor $why — pass it in isolating = ... to give it a constant of its own instead."
        }
        if (laterReader != null) {
            emitWideConst(restoreIndex, lowReg, literal, replace = false)
        }
        emitWideConst(callIndex, lowReg, target, replace = false)
        return
    }

    check(!isolating) {
        "\"$name\" in $descriptor loads its own long default and nothing later reads it, so drop " +
            "it from isolating = ..."
    }
    emitWideConst(constIndex, lowReg, target, replace = true)
}

private fun formatIntSmaliHex(value: Long): String =
    if (value < 0L) "-0x${(-value).toString(16)}" else "0x${value.toString(16)}"

private fun formatWideSmaliLiteral(value: Long): String = when {
    value == Long.MIN_VALUE -> "-0x8000000000000000L"
    value < 0L -> "-0x${(-value).toString(16)}L"
    else -> "0x${value.toString(16)}L"
}

private fun MutableMethod.emitWideConst(
    index: Int,
    register: Int,
    value: Long,
    replace: Boolean,
) {
    when {
        value in Short.MIN_VALUE.toLong()..Short.MAX_VALUE.toLong() -> {
            val lit = formatIntSmaliHex(value)
            if (replace) replaceInstruction(index, "const-wide/16 v$register, $lit")
            else addInstruction(index, "const-wide/16 v$register, $lit")
        }
        value in Int.MIN_VALUE.toLong()..Int.MAX_VALUE.toLong() -> {
            // Omit 'L' suffix: smali's fixed_32bit_literal rejects positive long_literals in LiteralTools.checkInt.
            val lit = formatIntSmaliHex(value)
            if (replace) replaceInstruction(index, "const-wide/32 v$register, $lit")
            else addInstruction(index, "const-wide/32 v$register, $lit")
        }
        else -> {
            val lit = formatWideSmaliLiteral(value)
            if (replace) replaceInstruction(index, "const-wide v$register, $lit")
            else addInstruction(index, "const-wide v$register, $lit")
        }
    }
}

internal fun MutableMethod.rewriteStringFlagDefault(
    name: String,
    nameIndex: Int,
    body: List<Instruction>,
    target: String,
    isolating: Boolean,
) {
    val descriptor = toDescriptor()

    val callIndex = stringFlagCallIndex(body, nameIndex)
        ?: error(
            "\"$name\" in $descriptor is not followed by $STRING_FLAG_FACTORY within " +
                "$FACTORY_WINDOW instructions — it is no longer a string flag",
        )
    val callInsn = body[callIndex]
    val nameRegister = callInsn.invokeRegisterAt(0)
    val stringRegister = callInsn.invokeRegisterAt(1)
    check(stringRegister != nameRegister) {
        "\"$name\" in $descriptor shares v$stringRegister between flag name and string default"
    }
    check(stringRegister in 0..255) {
        "\"$name\" in $descriptor uses v$stringRegister outside 8-bit const-string range"
    }

    val (ownIndex, constIndex) = findDefaultConstIndex(
        body, nameIndex, callIndex, setOf(stringRegister), name, descriptor,
    )
    val constInsn = body[constIndex]
    check(constInsn.opcodeName().startsWith("CONST_STRING")) {
        "\"$name\"'s default in $descriptor is a ${constInsn.opcodeName()}, expected CONST_STRING*"
    }
    val current = constInsn.stringOrNull()
        ?: error("\"$name\"'s default in $descriptor carries no string literal")
    check(current != target) {
        "\"$name\" already defaults to \"$current\" in $descriptor — forcing the same value would be a no-op"
    }

    val (nextWrite, laterReader) = forwardUsage(body, callIndex, setOf(stringRegister))
    val restoreIndex = restoreIndexAfterCall(body, callIndex)
    assertSafeControlFlow(body, constIndex, nameIndex, callIndex, restoreIndex, nextWrite, name, descriptor)

    if (ownIndex == null || laterReader != null) {
        check(isolating) {
            val why = if (ownIndex == null) {
                "takes its string default from a register loaded before the flag's own name"
            } else {
                "shares its string default with index $laterReader, which reads v$stringRegister before anything rewrites it"
            }
            "\"$name\" in $descriptor $why — pass it in isolating = ... to give it a constant of its own instead."
        }
        if (laterReader != null) {
            val escapedOriginal = escapeSmaliString(current)
            addInstruction(restoreIndex, "const-string v$stringRegister, \"$escapedOriginal\"")
        }
        val escapedTarget = escapeSmaliString(target)
        addInstruction(callIndex, "const-string v$stringRegister, \"$escapedTarget\"")
        return
    }

    check(!isolating) {
        "\"$name\" in $descriptor loads its own string default and nothing later reads it, so drop " +
            "it from isolating = ..."
    }
    val escapedTarget = escapeSmaliString(target)
    replaceInstruction(constIndex, "const-string v$stringRegister, \"$escapedTarget\"")
}

/**
 * The `<clinit>` that declares [flag], found by carrying the flag name rather than by being named.
 *
 * A `Fingerprint` with `accessFlags = listOf(STATIC)` does **not** match these: a static
 * initialiser is `STATIC | CONSTRUCTOR` (0x10008), and asking for one flag of the two matched
 * nothing and failed the patch on a device with "Failed to match the fingerprint" and no
 * indication of which. `forceFlagsOn` never had the problem because it resolves holders this way,
 * which is the approach both long-flag rewrites should have used from the start.
 */
internal fun BytecodePatchContext.flagHolderClinit(flag: String): MutableMethod {
    val holder = methodsMatching { method ->
        if (method.name != "<clinit>") return@methodsMatching false
        val body = method.implementation?.instructions?.toList() ?: return@methodsMatching false
        body.withIndex().any { (nameIndex, instruction) ->
            instruction.stringOrNull() == flag && longFlagCallIndex(body, nameIndex) != null
        }
    }.sole {
        "Expected exactly one <clinit> declaring \"$flag\", found $it. The flag is either gone " +
            "or now declared in more than one place, and rewriting the wrong one would be silent."
    }
    // The mutable counterpart, resolved by descriptor the same way forceFlagsOn does it: the
    // immutable Method is what the search returns, and only the mutable one can be written to.
    val descriptor = holder.toDescriptor()
    return mutableClassDefBy(holder.definingClass).methods.single { it.toDescriptor() == descriptor }
}
