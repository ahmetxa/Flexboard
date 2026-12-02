package dev.jz6.flexboard.patches

import app.morphe.patcher.extensions.InstructionExtensions.instructions
import app.morphe.patcher.util.proxy.mutableTypes.MutableMethod
import com.android.tools.smali.dexlib2.AccessFlags
import com.android.tools.smali.dexlib2.Opcode
import com.android.tools.smali.dexlib2.iface.instruction.Instruction
import com.android.tools.smali.dexlib2.iface.instruction.WideLiteralInstruction
import com.android.tools.smali.dexlib2.immutable.ImmutableMethod
import com.android.tools.smali.dexlib2.immutable.ImmutableMethodImplementation
import com.android.tools.smali.dexlib2.immutable.instruction.ImmutableInstruction10t
import com.android.tools.smali.dexlib2.immutable.instruction.ImmutableInstruction10x
import com.android.tools.smali.dexlib2.immutable.instruction.ImmutableInstruction11n
import com.android.tools.smali.dexlib2.immutable.instruction.ImmutableInstruction11x
import com.android.tools.smali.dexlib2.immutable.instruction.ImmutableInstruction21c
import com.android.tools.smali.dexlib2.immutable.instruction.ImmutableInstruction21s
import com.android.tools.smali.dexlib2.immutable.instruction.ImmutableInstruction21t
import com.android.tools.smali.dexlib2.immutable.instruction.ImmutableInstruction31i
import com.android.tools.smali.dexlib2.immutable.instruction.ImmutableInstruction35c
import com.android.tools.smali.dexlib2.immutable.instruction.ImmutableInstruction3rc
import com.android.tools.smali.dexlib2.immutable.instruction.ImmutableInstruction51l
import com.android.tools.smali.dexlib2.immutable.reference.ImmutableMethodReference
import com.android.tools.smali.dexlib2.immutable.reference.ImmutableStringReference
import dev.jz6.flexboard.patches.shared.booleanFlagCallIndex
import dev.jz6.flexboard.patches.shared.callsMethod
import dev.jz6.flexboard.patches.shared.destinationRegistersOrEmpty
import dev.jz6.flexboard.patches.shared.escapeSmaliString
import dev.jz6.flexboard.patches.shared.longFlagCallIndex
import dev.jz6.flexboard.patches.shared.opcodeName
import dev.jz6.flexboard.patches.shared.rewriteBooleanFlagDefault
import dev.jz6.flexboard.patches.shared.rewriteLongFlagDefault
import dev.jz6.flexboard.patches.shared.rewriteStringFlagDefault
import dev.jz6.flexboard.patches.shared.stringFlagCallIndex
import dev.jz6.flexboard.patches.shared.stringOrNull

private val BOOL_A = ImmutableMethodReference("Lodl;", "a", listOf("Ljava/lang/String;", "Z"), "Lodi;")
private val BOOL_M = ImmutableMethodReference("Lodl;", "m", listOf("Ljava/lang/String;", "Z"), "Lodi;")
private val LONG_C = ImmutableMethodReference("Lodl;", "c", listOf("Ljava/lang/String;", "J"), "Lodi;")
private val STR_E = ImmutableMethodReference("Lodl;", "e", listOf("Ljava/lang/String;", "Ljava/lang/String;"), "Lodi;")

private const val BOOL_A_DESC = "Lodl;->a(Ljava/lang/String;Z)Lodi;"
private const val BOOL_M_DESC = "Lodl;->m(Ljava/lang/String;Z)Lodi;"
private const val LONG_C_DESC = "Lodl;->c(Ljava/lang/String;J)Lodi;"
private const val STR_E_DESC = "Lodl;->e(Ljava/lang/String;Ljava/lang/String;)Lodi;"

private fun constStr(reg: Int, value: String): Instruction =
    ImmutableInstruction21c(Opcode.CONST_STRING, reg, ImmutableStringReference(value))

private fun const4(reg: Int, value: Int): Instruction =
    ImmutableInstruction11n(Opcode.CONST_4, reg, value)

private fun constWide16(reg: Int, value: Int): Instruction =
    ImmutableInstruction21s(Opcode.CONST_WIDE_16, reg, value)

private fun constWide32(reg: Int, value: Int): Instruction =
    ImmutableInstruction31i(Opcode.CONST_WIDE_32, reg, value)

private fun constWide64(reg: Int, value: Long): Instruction =
    ImmutableInstruction51l(Opcode.CONST_WIDE, reg, value)

private fun invoke2(ref: ImmutableMethodReference, r0: Int, r1: Int): Instruction =
    ImmutableInstruction35c(Opcode.INVOKE_STATIC, 2, r0, r1, 0, 0, 0, ref)

private fun invoke2Range(ref: ImmutableMethodReference, start: Int): Instruction =
    ImmutableInstruction3rc(Opcode.INVOKE_STATIC_RANGE, start, 2, ref)

private fun invokeLong(r0: Int, rLow: Int): Instruction =
    ImmutableInstruction35c(Opcode.INVOKE_STATIC, 3, r0, rLow, rLow + 1, 0, 0, LONG_C)

private fun moveResultObj(reg: Int): Instruction =
    ImmutableInstruction11x(Opcode.MOVE_RESULT_OBJECT, reg)

private fun returnVoid(): Instruction =
    ImmutableInstruction10x(Opcode.RETURN_VOID)

private fun clinitMethod(registerCount: Int, instructions: List<Instruction>): MutableMethod =
    MutableMethod(
        ImmutableMethod(
            "Ltest/Flags;",
            "<clinit>",
            emptyList(),
            "V",
            AccessFlags.STATIC.value or AccessFlags.CONSTRUCTOR.value,
            null,
            null,
            ImmutableMethodImplementation(registerCount, instructions, null, null),
        ),
    )

internal fun phenotypeFlagsTests() {
    typedCallIndexTests()
    booleanRewriterTests()
    longRewriterTests()
    stringRewriterTests()
}

private fun typedCallIndexTests() {
    val boolA = listOf(constStr(0, "b_a"), const4(1, 0), invoke2(BOOL_A, 0, 1))
    equal("booleanFlagCallIndex resolves Lodl;->a", "2", booleanFlagCallIndex(boolA, 0).toString())

    val boolM = listOf(constStr(0, "b_m"), const4(1, 1), invoke2(BOOL_M, 0, 1))
    equal("booleanFlagCallIndex resolves Lodl;->m", "2", booleanFlagCallIndex(boolM, 0).toString())

    val longDecl = listOf(constStr(0, "l_c"), constWide16(1, 1), invokeLong(0, 1))
    equal("longFlagCallIndex resolves Lodl;->c", "2", longFlagCallIndex(longDecl, 0).toString())
    equal("booleanFlagCallIndex rejects Lodl;->c", "null", booleanFlagCallIndex(longDecl, 0).toString())

    val nonConsecutiveLong = listOf(
        constStr(0, "bad_l"),
        constWide16(1, 1),
        ImmutableInstruction35c(Opcode.INVOKE_STATIC, 3, 0, 1, 3, 0, 0, LONG_C),
    )
    equal("longFlagCallIndex rejects non-consecutive wide pair", "null", longFlagCallIndex(nonConsecutiveLong, 0).toString())

    val strDecl = listOf(constStr(0, "s_e"), constStr(1, ""), invoke2(STR_E, 0, 1))
    equal("stringFlagCallIndex resolves Lodl;->e across default const-string", "2", stringFlagCallIndex(strDecl, 0).toString())
    equal("booleanFlagCallIndex rejects Lodl;->e", "null", booleanFlagCallIndex(strDecl, 0).toString())

    val strOverwrittenName = listOf(constStr(0, "s_other"), constStr(0, "next_flag"), constStr(1, ""), invoke2(STR_E, 0, 1))
    equal("stringFlagCallIndex stops if nameRegister is overwritten", "null", stringFlagCallIndex(strOverwrittenName, 0).toString())
    equal("stringFlagCallIndex still resolves the later flag", "3", stringFlagCallIndex(strOverwrittenName, 1).toString())

    val strOtherFactory = listOf(constStr(0, "s_wrong"), const4(1, 0), invoke2(BOOL_A, 0, 1), invoke2(STR_E, 0, 1))
    equal("stringFlagCallIndex stops at another Lodl;-> call", "null", stringFlagCallIndex(strOtherFactory, 0).toString())
}

private fun booleanRewriterTests() {
    // Lodl;->a private false -> true
    run {
        val m = clinitMethod(3, listOf(constStr(0, "f1"), const4(1, 0), invoke2(BOOL_A, 0, 1), moveResultObj(0), returnVoid()))
        val body = m.instructions.toList()
        accepts("Lodl;->a private false -> true") {
            m.rewriteBooleanFlagDefault("f1", 0, body, target = true, isolating = false)
        }
        val out = m.instructions.toList()
        equal("Lodl;->a false -> true writes 1", "1", (out[1] as WideLiteralInstruction).wideLiteral.toString())
    }

    // Lodl;->a private true -> false
    run {
        val m = clinitMethod(3, listOf(constStr(0, "f2"), const4(1, 1), invoke2(BOOL_A, 0, 1), moveResultObj(0), returnVoid()))
        val body = m.instructions.toList()
        accepts("Lodl;->a private true -> false") {
            m.rewriteBooleanFlagDefault("f2", 0, body, target = false, isolating = false)
        }
        val out = m.instructions.toList()
        equal("Lodl;->a true -> false writes 0", "0", (out[1] as WideLiteralInstruction).wideLiteral.toString())
    }

    // No-op rejections
    run {
        val m = clinitMethod(3, listOf(constStr(0, "f_on"), const4(1, 1), invoke2(BOOL_A, 0, 1), returnVoid()))
        val body = m.instructions.toList()
        rejects("Lodl;->a true -> true rejected", "already defaults") {
            m.rewriteBooleanFlagDefault("f_on", 0, body, target = true, isolating = false)
        }
        val m0 = clinitMethod(3, listOf(constStr(0, "f_off"), const4(1, 0), invoke2(BOOL_A, 0, 1), returnVoid()))
        val body0 = m0.instructions.toList()
        rejects("Lodl;->a false -> false rejected", "already defaults") {
            m0.rewriteBooleanFlagDefault("f_off", 0, body0, target = false, isolating = false)
        }
    }

    // Shared forward / inherited rejection + isolating restore
    run {
        val insns = listOf(
            constStr(0, "shared_first"),
            const4(1, 0),
            invoke2(BOOL_A, 0, 1),
            moveResultObj(0),
            constStr(0, "shared_second"),
            invoke2(BOOL_A, 0, 1),
            moveResultObj(1),
            returnVoid(),
        )
        val mReject = clinitMethod(3, insns)
        rejects("shared forward boolean rejected without isolating", "isolating") {
            mReject.rewriteBooleanFlagDefault("shared_first", 0, mReject.instructions.toList(), target = true, isolating = false)
        }
        rejects("shared inherited boolean rejected without isolating", "isolating") {
            mReject.rewriteBooleanFlagDefault("shared_second", 4, mReject.instructions.toList(), target = true, isolating = false)
        }

        val mIsoFirst = clinitMethod(3, insns)
        accepts("isolated boolean with later reader inserts override and restore") {
            mIsoFirst.rewriteBooleanFlagDefault("shared_first", 0, mIsoFirst.instructions.toList(), target = true, isolating = true)
        }
        val outFirst = mIsoFirst.instructions.toList()
        equal("override inserted before invoke", "1", (outFirst[2] as WideLiteralInstruction).wideLiteral.toString())
        equal("invoke stays at index 3", "true", outFirst[3].callsMethod(BOOL_A_DESC).toString())
        equal("move-result stays welded at index 4", "MOVE_RESULT_OBJECT", outFirst[4].opcodeName())
        equal("restore inserted after move-result at index 5", "0", (outFirst[5] as WideLiteralInstruction).wideLiteral.toString())

        // Second flag has no later reader and move-result-object overwrites v1 -> must NOT restore v1!
        val mIsoSecond = clinitMethod(3, insns)
        accepts("isolated boolean without later reader omits restore") {
            mIsoSecond.rewriteBooleanFlagDefault("shared_second", 4, mIsoSecond.instructions.toList(), target = true, isolating = true)
        }
        val outSecond = mIsoSecond.instructions.toList()
        equal("no restore inserted after move-result-object v1", "RETURN_VOID", outSecond[8].opcodeName())
        equal("override inserted before second invoke", "1", (outSecond[5] as WideLiteralInstruction).wideLiteral.toString())
    }

    // Stale isolating on private flag rejected
    run {
        val m = clinitMethod(3, listOf(constStr(0, "priv"), const4(1, 0), invoke2(BOOL_A, 0, 1), returnVoid()))
        rejects("stale isolating on private boolean rejected", "no longer needs") {
            m.rewriteBooleanFlagDefault("priv", 0, m.instructions.toList(), target = true, isolating = true)
        }
    }

    // Lodl;->m with allowOverride = 1: forcing true rewrites factory to Lodl;->a and keeps v1 = 1
    run {
        val m = clinitMethod(3, listOf(constStr(0, "wt_v2"), const4(1, 1), invoke2(BOOL_M, 0, 1), moveResultObj(0), returnVoid()))
        accepts("Lodl;->m(1) -> true rewrites to Lodl;->a") {
            m.rewriteBooleanFlagDefault("wt_v2", 0, m.instructions.toList(), target = true, isolating = false)
        }
        val out = m.instructions.toList()
        equal("Lodl;->m invoke became Lodl;->a", "true", out[2].callsMethod(BOOL_A_DESC).toString())
        equal("Lodl;->m(1) keeps register literal 1", "1", (out[1] as WideLiteralInstruction).wideLiteral.toString())

        val mIso = clinitMethod(3, listOf(constStr(0, "wt_v2"), const4(1, 1), invoke2(BOOL_M, 0, 1), returnVoid()))
        rejects("Lodl;->m(1) rejects isolating=true", "isolating") {
            mIso.rewriteBooleanFlagDefault("wt_v2", 0, mIso.instructions.toList(), target = true, isolating = true)
        }
        rejects("Lodl;->m forcing false rejected", "already defaults to false") {
            mIso.rewriteBooleanFlagDefault("wt_v2", 0, mIso.instructions.toList(), target = false, isolating = false)
        }
    }

    // Lodl;->m with allowOverride = 0: private and shared
    run {
        val mPriv = clinitMethod(3, listOf(constStr(0, "muse"), const4(1, 0), invoke2(BOOL_M, 0, 1), returnVoid()))
        accepts("Lodl;->m(0) private -> true rewrites factory and literal") {
            mPriv.rewriteBooleanFlagDefault("muse", 0, mPriv.instructions.toList(), target = true, isolating = false)
        }
        val outPriv = mPriv.instructions.toList()
        equal("Lodl;->m(0) literal becomes 1", "1", (outPriv[1] as WideLiteralInstruction).wideLiteral.toString())
        equal("Lodl;->m(0) invoke becomes Lodl;->a", "true", outPriv[2].callsMethod(BOOL_A_DESC).toString())

        val sharedM = listOf(
            constStr(0, "muse_s"),
            const4(1, 0),
            invoke2(BOOL_M, 0, 1),
            moveResultObj(0),
            constStr(0, "later_flag"),
            invoke2(BOOL_A, 0, 1),
            returnVoid(),
        )
        val mSharedRej = clinitMethod(3, sharedM)
        rejects("Lodl;->m(0) shared rejected without isolating", "isolating") {
            mSharedRej.rewriteBooleanFlagDefault("muse_s", 0, mSharedRej.instructions.toList(), target = true, isolating = false)
        }
        val mSharedOk = clinitMethod(3, sharedM)
        accepts("Lodl;->m(0) shared isolated rewrites call and restores v1=0") {
            mSharedOk.rewriteBooleanFlagDefault("muse_s", 0, mSharedOk.instructions.toList(), target = true, isolating = true)
        }
        val outShared = mSharedOk.instructions.toList()
        equal("Lodl;->m(0) isolated override is 1", "1", (outShared[2] as WideLiteralInstruction).wideLiteral.toString())
        equal("Lodl;->m(0) isolated call became Lodl;->a", "true", outShared[3].callsMethod(BOOL_A_DESC).toString())
        equal("Lodl;->m(0) isolated restores 0", "0", (outShared[5] as WideLiteralInstruction).wideLiteral.toString())

        // Range invoke for Lodl;->m(1)
        val mRange = clinitMethod(3, listOf(constStr(0, "wt_range"), const4(1, 1), invoke2Range(BOOL_M, 0), returnVoid()))
        accepts("Lodl;->m(1) range invoke rewrites to Lodl;->a/range") {
            mRange.rewriteBooleanFlagDefault("wt_range", 0, mRange.instructions.toList(), target = true, isolating = false)
        }
        val outRange = mRange.instructions.toList()
        equal("range invoke opcode preserved", "INVOKE_STATIC_RANGE", outRange[2].opcodeName())
        equal("range invoke target is Lodl;->a", "true", outRange[2].callsMethod(BOOL_A_DESC).toString())
    }

    // Control flow & wrong factory rejected
    run {
        val branchy = clinitMethod(3, listOf(
            constStr(0, "cfg"),
            const4(1, 0),
            ImmutableInstruction10t(Opcode.GOTO, 1),
            invoke2(BOOL_A, 0, 1),
            returnVoid(),
        ))
        rejects("boolean rewriter rejects control flow", "control flow") {
            branchy.rewriteBooleanFlagDefault("cfg", 0, branchy.instructions.toList(), target = true, isolating = false)
        }

        val wrong = clinitMethod(4, listOf(constStr(0, "long_not_bool"), constWide16(1, 0), invokeLong(0, 1), returnVoid()))
        rejects("boolean rewriter rejects long factory", "no longer a boolean flag") {
            wrong.rewriteBooleanFlagDefault("long_not_bool", 0, wrong.instructions.toList(), target = true, isolating = false)
        }

        // Lmjx;-style unrelated forward branch between hoisted const and flag declaration is safe.
        val lmjxStyle = clinitMethod(3, listOf(
            const4(1, 0),
            const4(0, 1),
            ImmutableInstruction21t(Opcode.IF_NEZ, 0, 3),
            const4(0, 0),
            constStr(0, "rambler_toolbar"),
            invoke2(BOOL_A, 0, 1),
            moveResultObj(0),
            constStr(0, "later_flag"),
            invoke2(BOOL_A, 0, 1),
            returnVoid(),
        ))
        accepts("unrelated forward branch before flag declaration is allowed") {
            lmjxStyle.rewriteBooleanFlagDefault("rambler_toolbar", 4, lmjxStyle.instructions.toList(), target = true, isolating = true)
        }

        // Forward branch skipping default constant is rejected.
        val skipConst = clinitMethod(3, listOf(
            ImmutableInstruction21t(Opcode.IF_NEZ, 0, 3),
            const4(1, 0),
            constStr(0, "skip_const"),
            invoke2(BOOL_A, 0, 1),
            returnVoid(),
        ))
        rejects("branch skipping default constant is rejected", "skip the default constant") {
            skipConst.rewriteBooleanFlagDefault("skip_const", 2, skipConst.instructions.toList(), target = true, isolating = true)
        }

        // Backward branch (loop) is rejected.
        val backward = clinitMethod(3, listOf(
            const4(1, 0),
            constStr(0, "loop_flag"),
            invoke2(BOOL_A, 0, 1),
            ImmutableInstruction10t(Opcode.GOTO, -6),
            returnVoid(),
        ))
        rejects("backward branch in clinit is rejected", "backward branch") {
            backward.rewriteBooleanFlagDefault("loop_flag", 1, backward.instructions.toList(), target = true, isolating = true)
        }

        // Forward branch bypassing nextWrite to a later reader is rejected.
        val bypassOverwrite = clinitMethod(3, listOf(
            constStr(0, "bypass_nw"),
            const4(1, 0),
            invoke2(BOOL_A, 0, 1),
            moveResultObj(0),
            ImmutableInstruction21t(Opcode.IF_NEZ, 0, 3),
            const4(1, 0),
            constStr(0, "after_nw"),
            invoke2(BOOL_A, 0, 1),
            returnVoid(),
        ))
        rejects("branch bypassing overwrite before later read is rejected", "bypass the overwrite") {
            bypassOverwrite.rewriteBooleanFlagDefault("bypass_nw", 0, bypassOverwrite.instructions.toList(), target = true, isolating = false)
        }
    }
}

private fun longRewriterTests() {
    // Private rewrites across const-wide/16, const-wide/32, const-wide (including negative & Long.MIN_VALUE / MAX_VALUE)
    val cases = listOf(
        Triple("small_pos", 1L, 2L) to "CONST_WIDE_16",
        Triple("small_neg", 1L, -5L) to "CONST_WIDE_16",
        Triple("mid_pos", 100L, 100_000L) to "CONST_WIDE_32",
        Triple("mid_neg", 100L, -100_000L) to "CONST_WIDE_32",
        Triple("big_pos", 0L, 3_000_000_000L) to "CONST_WIDE",
        Triple("long_min", 0L, Long.MIN_VALUE) to "CONST_WIDE",
        Triple("long_max", 0L, Long.MAX_VALUE) to "CONST_WIDE",
    )
    for ((triple, expectedOp) in cases) {
        val (flag, stock, target) = triple
        val m = clinitMethod(4, listOf(constStr(0, flag), constWide64(1, stock), invokeLong(0, 1), moveResultObj(0), returnVoid()))
        accepts("long private rewrite $flag ($stock -> $target)") {
            m.rewriteLongFlagDefault(flag, 0, m.instructions.toList(), target = target, isolating = false)
        }
        val out = m.instructions.toList()
        equal("long $flag opcode is $expectedOp", expectedOp, out[1].opcodeName())
        equal("long $flag literal equals $target", target.toString(), (out[1] as WideLiteralInstruction).wideLiteral.toString())
        equal("long $flag keeps Lodl;->c", "true", out[2].callsMethod(LONG_C_DESC).toString())
    }

    // No-op rejection
    run {
        val m = clinitMethod(4, listOf(constStr(0, "l_same"), constWide16(1, 42), invokeLong(0, 1), returnVoid()))
        rejects("long no-op rejected", "already defaults to 42") {
            m.rewriteLongFlagDefault("l_same", 0, m.instructions.toList(), target = 42L, isolating = false)
        }
    }

    // Shared long register pair (inherited & forward, plus high-half read!)
    run {
        val sharedInsns = listOf(
            constStr(0, "sapi_proof"),
            constWide16(1, 1),
            invokeLong(0, 1),
            moveResultObj(0),
            constStr(0, "sapi_rewrite"),
            invokeLong(0, 1),
            moveResultObj(0),
            returnVoid(),
        )
        val mRej = clinitMethod(4, sharedInsns)
        rejects("long forward shared rejected without isolating", "isolating") {
            mRej.rewriteLongFlagDefault("sapi_proof", 0, mRej.instructions.toList(), target = 99L, isolating = false)
        }
        rejects("long inherited shared rejected without isolating", "isolating") {
            mRej.rewriteLongFlagDefault("sapi_rewrite", 4, mRej.instructions.toList(), target = 99L, isolating = false)
        }

        val mIsoFirst = clinitMethod(4, sharedInsns)
        accepts("long isolated first inserts override and restores 1L") {
            mIsoFirst.rewriteLongFlagDefault("sapi_proof", 0, mIsoFirst.instructions.toList(), target = 99L, isolating = true)
        }
        val outFirst = mIsoFirst.instructions.toList()
        equal("long override inserted at 2", "99", (outFirst[2] as WideLiteralInstruction).wideLiteral.toString())
        equal("long restore inserted after move-result at 5", "1", (outFirst[5] as WideLiteralInstruction).wideLiteral.toString())

        val mIsoSecond = clinitMethod(4, sharedInsns)
        accepts("long isolated second omits restore when no later reader") {
            mIsoSecond.rewriteLongFlagDefault("sapi_rewrite", 4, mIsoSecond.instructions.toList(), target = 99L, isolating = true)
        }
        val outSecond = mIsoSecond.instructions.toList()
        equal("long second override inserted at 5", "99", (outSecond[5] as WideLiteralInstruction).wideLiteral.toString())
        equal("long second has no trailing restore", "RETURN_VOID", outSecond[8].opcodeName())

        // High-half (v2) read alone triggers sharing guard
        val highReadInsns = listOf(
            constStr(0, "l_hi"),
            constWide16(1, 5),
            invokeLong(0, 1),
            ImmutableInstruction11x(Opcode.RETURN, 2),
        )
        val mHigh = clinitMethod(4, highReadInsns)
        rejects("long high-half forward read rejected without isolating", "isolating") {
            mHigh.rewriteLongFlagDefault("l_hi", 0, mHigh.instructions.toList(), target = 7L, isolating = false)
        }
    }

    // Stale isolating, control flow, wrong factory
    run {
        val mPriv = clinitMethod(4, listOf(constStr(0, "l_priv"), constWide32(1, 100000), invokeLong(0, 1), returnVoid()))
        rejects("long stale isolating rejected", "drop it from isolating") {
            mPriv.rewriteLongFlagDefault("l_priv", 0, mPriv.instructions.toList(), target = 200000L, isolating = true)
        }

        val mCfg = clinitMethod(4, listOf(constStr(0, "l_cfg"), constWide16(1, 1), ImmutableInstruction10t(Opcode.GOTO, 1), invokeLong(0, 1), returnVoid()))
        rejects("long rejects control flow", "control flow") {
            mCfg.rewriteLongFlagDefault("l_cfg", 0, mCfg.instructions.toList(), target = 2L, isolating = false)
        }

        val mWrong = clinitMethod(3, listOf(constStr(0, "not_long"), const4(1, 0), invoke2(BOOL_A, 0, 1), returnVoid()))
        rejects("long rejects boolean factory", "no longer a long flag") {
            mWrong.rewriteLongFlagDefault("not_long", 0, mWrong.instructions.toList(), target = 1L, isolating = false)
        }
    }
}

private fun stringRewriterTests() {
    // Private rewrite "" -> "en,tr" + escaping check
    run {
        val m = clinitMethod(3, listOf(constStr(0, "locales"), constStr(1, ""), invoke2(STR_E, 0, 1), moveResultObj(0), returnVoid()))
        accepts("string private rewrite '' -> 'en,tr'") {
            m.rewriteStringFlagDefault("locales", 0, m.instructions.toList(), target = "en,tr", isolating = false)
        }
        val out = m.instructions.toList()
        equal("string value replaced", "en,tr", out[1].stringOrNull().toString())
        equal("string invoke kept", "true", out[2].callsMethod(STR_E_DESC).toString())

        // Escaping special characters round-trips cleanly through Morphe's smali assembler
        val tricky = "tr,en\n\"quoted\"\\slash\t\r\u0001"
        val mEsc = clinitMethod(3, listOf(constStr(0, "esc"), constStr(1, ""), invoke2(STR_E, 0, 1), returnVoid()))
        accepts("string escaping special chars assembles cleanly") {
            mEsc.rewriteStringFlagDefault("esc", 0, mEsc.instructions.toList(), target = tricky, isolating = false)
        }
        equal("string round-trip matches verbatim", tricky, mEsc.instructions.toList()[1].stringOrNull().toString())
        equal("escapeSmaliString escapes control and quotes", """tr,en\n\"quoted\"\\slash\t\r\u0001""", escapeSmaliString(tricky))
    }

    // No-op rejection
    run {
        val m = clinitMethod(3, listOf(constStr(0, "s_same"), constStr(1, "en"), invoke2(STR_E, 0, 1), returnVoid()))
        rejects("string no-op rejected", "already defaults to \"en\"") {
            m.rewriteStringFlagDefault("s_same", 0, m.instructions.toList(), target = "en", isolating = false)
        }
    }

    // Shared string register (like Lipl;->k / Lipl;->l sharing v3 = "") processed in descending order
    run {
        val sharedInsns = listOf(
            constStr(0, "sapi_proof_ver"),
            constStr(3, ""),
            invoke2(STR_E, 0, 3),
            moveResultObj(0),
            constStr(0, "sapi_rew_ver"),
            invoke2(STR_E, 0, 3),
            moveResultObj(0),
            returnVoid(),
        )
        val mRej = clinitMethod(4, sharedInsns)
        rejects("string forward shared rejected without isolating", "isolating") {
            mRej.rewriteStringFlagDefault("sapi_proof_ver", 0, mRej.instructions.toList(), target = "1", isolating = false)
        }
        rejects("string inherited shared rejected without isolating", "isolating") {
            mRej.rewriteStringFlagDefault("sapi_rew_ver", 4, mRej.instructions.toList(), target = "2", isolating = false)
        }

        // Simulate descending rewriting of both siblings in the same method using the pre-patch body snapshot
        // (matching forceTypedFlags)
        val mBoth = clinitMethod(4, sharedInsns)
        accepts("string descending isolated rewrite of both siblings") {
            val snapshot = mBoth.instructions.toList()
            mBoth.rewriteStringFlagDefault("sapi_rew_ver", 4, snapshot, target = "2", isolating = true)
            mBoth.rewriteStringFlagDefault("sapi_proof_ver", 0, snapshot, target = "1", isolating = true)
        }
        val out = mBoth.instructions.toList()
        equal("first flag override is '1'", "1", out[2].stringOrNull().toString())
        equal("first flag restore is ''", "", out[5].stringOrNull().toString())
        equal("second flag override is '2'", "2", out[7].stringOrNull().toString())
        equal("second flag has no trailing restore", "RETURN_VOID", out[10].opcodeName())
    }

    // Stale isolating, nameRegister == stringRegister, control flow, wrong factory
    run {
        val mPriv = clinitMethod(3, listOf(constStr(0, "s_priv"), constStr(1, ""), invoke2(STR_E, 0, 1), returnVoid()))
        rejects("string stale isolating rejected", "drop it from isolating") {
            mPriv.rewriteStringFlagDefault("s_priv", 0, mPriv.instructions.toList(), target = "x", isolating = true)
        }

        val mSameReg = clinitMethod(2, listOf(constStr(0, "self_reg"), invoke2(STR_E, 0, 0), returnVoid()))
        rejects("string sharing nameRegister and stringRegister rejected", "shares v0") {
            mSameReg.rewriteStringFlagDefault("self_reg", 0, mSameReg.instructions.toList(), target = "x", isolating = false)
        }

        val mCfg = clinitMethod(3, listOf(constStr(0, "s_cfg"), constStr(1, ""), ImmutableInstruction10t(Opcode.GOTO, 1), invoke2(STR_E, 0, 1), returnVoid()))
        rejects("string rejects control flow", "control flow") {
            mCfg.rewriteStringFlagDefault("s_cfg", 0, mCfg.instructions.toList(), target = "x", isolating = false)
        }

        val mWrong = clinitMethod(3, listOf(constStr(0, "not_str"), const4(1, 0), invoke2(BOOL_A, 0, 1), returnVoid()))
        rejects("string rejects boolean factory", "no longer a string flag") {
            mWrong.rewriteStringFlagDefault("not_str", 0, mWrong.instructions.toList(), target = "x", isolating = false)
        }
    }
}
