package dev.jz6.flexboard.patches.features.emojikitchen

import app.morphe.patcher.Fingerprint
import app.morphe.patcher.extensions.InstructionExtensions.addInstructions
import app.morphe.patcher.extensions.InstructionExtensions.addInstructionsWithLabels
import app.morphe.patcher.extensions.InstructionExtensions.instructions
import app.morphe.patcher.patch.BytecodePatchContext
import app.morphe.patcher.patch.bytecodePatch
import app.morphe.patcher.util.proxy.mutableTypes.MutableMethod
import app.morphe.patcher.util.smali.ExternalLabel
import com.android.tools.smali.dexlib2.AccessFlags
import dev.jz6.flexboard.patches.shared.Constants.COMPATIBILITY_GBOARD
import dev.jz6.flexboard.patches.shared.PACKED_INVOKE_REGISTER_LIMIT
import dev.jz6.flexboard.patches.shared.assertNotReadBeforeWritten
import dev.jz6.flexboard.patches.shared.assertRegisterCount
import dev.jz6.flexboard.patches.shared.basePatch
import dev.jz6.flexboard.patches.shared.callsMethod
import dev.jz6.flexboard.patches.shared.checkFieldExists
import dev.jz6.flexboard.patches.shared.checkMethodExists
import dev.jz6.flexboard.patches.shared.forceFlagsOn
import dev.jz6.flexboard.patches.shared.forceStringFlags
import dev.jz6.flexboard.patches.shared.indexOfSoleCall
import dev.jz6.flexboard.patches.shared.invokeRegisterAt
import dev.jz6.flexboard.patches.shared.invokeRegisterCount
import dev.jz6.flexboard.patches.shared.lockPhenotypeFlags

private const val BROWSE_KEYBOARD =
    "Lcom/google/android/apps/inputmethod/libs/search/emojikitchenbrowse/EmojiKitchenBrowseKeyboard;"
private const val IMMUTABLE_SET = "Lwim;"
private const val ACTIVATION_SOURCE = "Loax;"
private const val EMOJI_PICKER_OPTIONS_BUILDER = "Lnxm;"
private const val SET_SUPPORTED_EMOJIS = "$EMOJI_PICKER_OPTIONS_BUILDER->b($IMMUTABLE_SET)V"
private const val FINISH_EMOJI_PICKER_OPTIONS = "$EMOJI_PICKER_OPTIONS_BUILDER->c()V"
private const val ABSTRACT_COLLECTION = "Ljava/util/AbstractCollection;"
private const val COLLECTION_IS_EMPTY = "$ABSTRACT_COLLECTION->isEmpty()Z"

private const val BROWSE_DISPLAY_REGISTERS = 30
private const val BROWSE_SCRATCH_REGISTER = 5
private const val SKIP_EMPTY_FILTER_LABEL = "flexboard_skip_empty_emoji_filter"

private const val BROWSE_ENTRY_GATE_CLASS = "Lniy;"
private const val CONTENT_FETCHER_INTERFACE = "Lnkj;"
private const val BROWSE_ENTRY_OPTIONS = "Lnmw;"
private const val FLUENT_FUTURE = "Loin;"
private const val SUPPLIER_INTERFACE = "Lwbb;"
private const val CONTENT_FETCHER_IS_READY = "$CONTENT_FETCHER_INTERFACE->i()$FLUENT_FUTURE"
private const val BROWSE_ENTRY_SUPPLIER_FIELD = "$BROWSE_ENTRY_OPTIONS->b:$SUPPLIER_INTERFACE"
private const val SUPPLIER_GET = "$SUPPLIER_INTERFACE->get()Ljava/lang/Object;"
private const val FLUENT_FUTURE_IMMEDIATE = "$FLUENT_FUTURE->k(Ljava/lang/Object;)$FLUENT_FUTURE"
private const val BROWSE_ENTRY_GATE_REGISTERS = 4

private fun emojiKitchenBrowseDisplayFingerprint() = Fingerprint(
    definingClass = BROWSE_KEYBOARD,
    name = "D",
    parameters = listOf(IMMUTABLE_SET, "Ljava/lang/String;", ACTIVATION_SOURCE),
    returnType = "V",
)

private fun browseEntryPointGateFingerprint() = Fingerprint(
    definingClass = BROWSE_ENTRY_GATE_CLASS,
    name = "g",
    accessFlags = listOf(AccessFlags.PUBLIC, AccessFlags.STATIC),
    parameters = listOf(CONTENT_FETCHER_INTERFACE, BROWSE_ENTRY_OPTIONS),
    returnType = FLUENT_FUTURE,
)

/**
 * Enables Emoji Kitchen Browse entry point v2, Emoji <-> Emoji Kitchen Browse transitions,
 * unrestricted Browse/server language filtering, and preserves the full Tenor-backed emoji
 * picker bar when Gboard's MDD `emoji_kitchen_mdd_data_file_group` (`emoji_kitchen.db`) is absent
 * on resigned builds.
 *
 * ## Verified DEX behaviour (`18.6.3`)
 * - `enable_emoji_kitchen_browse` no longer exists; `IEmojiKitchenBrowseExtension` (`Ljap;`) is
 *   registered by `Lixy;->getModuleDef` with `Ljba;->a` (`supported_languages_for_emoji_kitchen_browse`,
 *   stock `""`, which matches all languages in `Lqas;`/`Lqat;`).
 * - `Ljba;->b` (`supported_languages_for_emoji_kitchen_search_in_browse`, stock `"en"`) and
 *   `Liuh;->r` (`supported_languages_for_emoji_kitchen_server_search_engine`, stock `"-"`) are
 *   parsed by `Lqvc;` (`FlagRestrictionManager`), where `"*"` allows all languages and `""`
 *   throws `IllegalStateException`.
 * - `Loaq;->f` (`enable_emoji_kitchen_browse_entry_point_v2`), `Liuh;->p`
 *   (`enable_transition_between_emoji_and_emoji_kitchen_browse`), and `Liuh;->s`
 *   (`enable_fallback_for_emoji_kitchen_search_server_error`) all share hoisted `0x0` default
 *   registers in their `<clinit>`s and therefore require `isolating`. `Liuh;->r` shares hoisted
 *   `"-"` and also requires `isolating`.
 * - Without `emoji_kitchen_mdd_data_file_group` (`Lnlv;->b`), `Lnkp;` falls back to `Lnkt;`
 *   (`TenorContentFetcher`). `Lnkt;->i()` returns `false`, which causes `Lniy;->g(Lnkj;Lnmw;)Loin;`
 *   (read by `Lmnx;->accept`, `Lnnq;->h`, and `Lnnz;->b`) to hide the Browse entry button
 *   (`Lnoe;->a`) in the Emoji Kitchen carousel in favour of the settings gear (`Lnoi;->a`).
 *   Bypassing `Lnkj;->i()` in `Lniy;->g` while preserving `Lnmw;->b` (`Litm;->b(ctx)`) exposes
 *   Browse without weakening `Lnkt;->i()` for SQLite-only search paths (`Liue;`, `Liub;`).
 * - `Lnkt;->d(query)` fetches live Emoji Kitchen stickers over HTTP, while `Lnkt;->f()` fails and
 *   feeds an empty `Lwim;` to `EmojiKitchenBrowseKeyboard;->D(...)`, which would pass
 *   `Optional.of(emptySet)` into `Lnxm;->b(Lwim;)V` and hide every emoji in the Browse picker
 *   bar. Skipping `Lnxm;->b` when the set is empty keeps `Lnxm;->h` as `Optional.empty()` so the
 *   full emoji bar remains selectable.
 * - Free-text Emoji Kitchen search (`Liue;`/`Liub;`) and Hat 2B (SCAM index `Liuw;`, AICore
 *   Embedding Gemma `Lfkg;`, Gemma ranker `Ljbp;`) remain gated on server-delivered MDD / AICore
 *   assets and degrade cleanly without crashing.
 */
@Suppress("unused")
val emojiKitchenBrowsePatch = bytecodePatch(
    name = "Emoji Kitchen Browse",
    description = "Enables Emoji Kitchen Browse entry point v2, transitions from the Emoji tab, " +
        "all-language Browse access, exposes the Browse entry button in the Emoji Kitchen " +
        "carousel, and preserves the Tenor-backed emoji picker bar on resigned builds without " +
        "downloaded MDD emoji_kitchen.db assets. Free-text Emoji Kitchen search and on-device " +
        "SCAM/Gemma ranking still require server-delivered MDD or AICore assets. Off by default.",
    default = false,
) {
    compatibleWith(COMPATIBILITY_GBOARD)

    dependsOn(basePatch)

    execute {
        forceFlagsOn(
            "enable_emoji_kitchen_browse_entry_point_v2",
            "enable_transition_between_emoji_and_emoji_kitchen_browse",
            "enable_fallback_for_emoji_kitchen_search_server_error",
            isolating = setOf(
                "enable_emoji_kitchen_browse_entry_point_v2",
                "enable_transition_between_emoji_and_emoji_kitchen_browse",
                "enable_fallback_for_emoji_kitchen_search_server_error",
            ),
        )

        forceStringFlags(
            mapOf(
                "supported_languages_for_emoji_kitchen_search_in_browse" to "*",
                "supported_languages_for_emoji_kitchen_server_search_engine" to "*",
            ),
            isolating = setOf(
                "supported_languages_for_emoji_kitchen_server_search_engine",
            ),
        )

        lockPhenotypeFlags(
            "supported_languages_for_emoji_kitchen_browse",
        )

        browseEntryPointGateFingerprint().method.allowBrowseEntryPointWithoutSqlite(this)
        emojiKitchenBrowseDisplayFingerprint().method.skipEmptySupportedEmojiFilter(this)
    }
}

private fun MutableMethod.allowBrowseEntryPointWithoutSqlite(context: BytecodePatchContext) {
    context.checkFieldExists(BROWSE_ENTRY_SUPPLIER_FIELD, "Emoji Kitchen Browse entry gate")
    context.checkMethodExists(CONTENT_FETCHER_IS_READY, "Emoji Kitchen Browse entry gate")
    context.checkMethodExists(SUPPLIER_GET, "Emoji Kitchen Browse entry gate")
    context.checkMethodExists(FLUENT_FUTURE_IMMEDIATE, "Emoji Kitchen Browse entry gate")

    for (publicType in listOf(BROWSE_ENTRY_OPTIONS, SUPPLIER_INTERFACE, FLUENT_FUTURE)) {
        val def = context.classDefByOrNull(publicType)
            ?: error("$publicType is not in the APK")
        check(AccessFlags.PUBLIC.isSet(def.accessFlags)) {
            "$publicType is no longer public"
        }
    }

    check(AccessFlags.STATIC.isSet(accessFlags)) {
        "$BROWSE_ENTRY_GATE_CLASS->g is no longer static"
    }
    assertRegisterCount(BROWSE_ENTRY_GATE_REGISTERS, "$BROWSE_ENTRY_GATE_CLASS->g")
    val impl = implementation ?: error("$BROWSE_ENTRY_GATE_CLASS->g has no implementation")
    check(impl.tryBlocks.isEmpty()) {
        "$BROWSE_ENTRY_GATE_CLASS->g now has try blocks; cannot insert early return"
    }
    val body = instructions.toList()
    check(body.isNotEmpty() && body[0].callsMethod(CONTENT_FETCHER_IS_READY)) {
        "$BROWSE_ENTRY_GATE_CLASS->g no longer opens with $CONTENT_FETCHER_IS_READY"
    }

    addInstructions(
        0,
        """
            iget-object v0, p1, $BROWSE_ENTRY_SUPPLIER_FIELD
            invoke-interface { v0 }, $SUPPLIER_GET
            move-result-object v0
            check-cast v0, Ljava/lang/Boolean;
            invoke-static { v0 }, $FLUENT_FUTURE_IMMEDIATE
            move-result-object v0
            return-object v0
        """.trimIndent(),
    )
}

private fun MutableMethod.skipEmptySupportedEmojiFilter(context: BytecodePatchContext) {
    context.checkMethodExists(SET_SUPPORTED_EMOJIS, "EmojiKitchenBrowseKeyboard emoji picker filter")
    context.checkMethodExists(FINISH_EMOJI_PICKER_OPTIONS, "EmojiKitchenBrowseKeyboard emoji picker builder")

    val builderClass = context.classDefByOrNull(EMOJI_PICKER_OPTIONS_BUILDER)
        ?: error("$EMOJI_PICKER_OPTIONS_BUILDER is not in the APK")
    check(AccessFlags.PUBLIC.isSet(builderClass.accessFlags)) {
        "$EMOJI_PICKER_OPTIONS_BUILDER is no longer public"
    }
    var cur: String? = IMMUTABLE_SET
    var reachesAbstractCollection = false
    while (cur != null) {
        if (cur == ABSTRACT_COLLECTION) {
            reachesAbstractCollection = true
            break
        }
        cur = context.classDefByOrNull(cur)?.superclass
    }
    check(reachesAbstractCollection) {
        "$IMMUTABLE_SET no longer inherits from $ABSTRACT_COLLECTION"
    }

    assertRegisterCount(BROWSE_DISPLAY_REGISTERS, "$BROWSE_KEYBOARD->D")
    val body = instructions.toList()
    val callIndex = body.indexOfSoleCall(SET_SUPPORTED_EMOJIS, "$BROWSE_KEYBOARD->D")
    check(callIndex + 1 < body.size && body[callIndex + 1].callsMethod(FINISH_EMOJI_PICKER_OPTIONS)) {
        "$BROWSE_KEYBOARD->D no longer calls $FINISH_EMOJI_PICKER_OPTIONS immediately after $SET_SUPPORTED_EMOJIS"
    }

    val callInsn = body[callIndex]
    check(callInsn.invokeRegisterCount() == 2) {
        "$SET_SUPPORTED_EMOJIS call at $callIndex has ${callInsn.invokeRegisterCount()} registers, expected 2"
    }
    val setRegister = callInsn.invokeRegisterAt(1)
    check(setRegister < PACKED_INVOKE_REGISTER_LIMIT) {
        "Supported-emoji register v$setRegister exceeds 35c nibble limit"
    }
    check(setRegister != BROWSE_SCRATCH_REGISTER) {
        "Supported-emoji register v$setRegister collides with scratch v$BROWSE_SCRATCH_REGISTER"
    }
    assertNotReadBeforeWritten(
        body,
        callIndex,
        listOf(BROWSE_SCRATCH_REGISTER),
        "$BROWSE_KEYBOARD->D",
    )

    addInstructionsWithLabels(
        callIndex,
        """
            invoke-virtual { v$setRegister }, $COLLECTION_IS_EMPTY
            move-result v$BROWSE_SCRATCH_REGISTER
            if-nez v$BROWSE_SCRATCH_REGISTER, :$SKIP_EMPTY_FILTER_LABEL
        """.trimIndent(),
        ExternalLabel(SKIP_EMPTY_FILTER_LABEL, body[callIndex + 1]),
    )
}
